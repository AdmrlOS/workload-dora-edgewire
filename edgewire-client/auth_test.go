package main

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type authFixture struct {
	mu             sync.Mutex
	server         *httptest.Server
	approved       bool
	refusal        string
	polls          int
	exchangeStatus int
	documentStatus int
	documentID     string
	tokenTTL       time.Duration
	services       []string
	issued         int
	revoked        int
	logouts        int
	intervals      []time.Duration
	poll           chan struct{}
}

func fixtureAuth(t *testing.T) (*localAuth, *authFixture) {
	t.Helper()
	f := &authFixture{poll: make(chan struct{}, 16)}
	f.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		respond := func(data any) { json.NewEncoder(w).Encode(map[string]any{"success": true, "data": data}) }
		switch {
		case r.URL.Path == "/v1/cli/auth/device":
			respond(map[string]any{"device_code": "private-device-code", "user_code": "TEST-CODE", "verification_uri_complete": "https://app.admrl.co/cli/activate?code=TEST-CODE", "expires_in": 600, "interval": 2})
		case r.URL.Path == "/v1/cli/auth/token":
			var body map[string]string
			json.NewDecoder(r.Body).Decode(&body)
			if body["device_code"] != "private-device-code" {
				t.Error("wrong device code")
			}
			f.polls++
			if f.refusal != "" || !f.approved {
				code := f.refusal
				if code == "" {
					code = "authorization_pending"
				}
				w.WriteHeader(400)
				json.NewEncoder(w).Encode(map[string]any{"success": false, "data": map[string]string{"error": code}})
				return
			}
			respond(map[string]any{"access_token": "account-secret-never-browser", "expires_at": time.Now().Add(time.Hour)})
		case r.URL.Path == "/v1/devices/device/document":
			if f.documentStatus != 0 {
				w.WriteHeader(f.documentStatus)
				return
			}
			if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer account-secret-never-browser" || r.Header.Get("X-Organization-ID") != "org" {
				t.Error("incorrect metadata authentication")
			}
			id := f.documentID
			if id == "" {
				id = "device"
			}
			respond(map[string]any{"metadata": map[string]string{"id": id, "name": "Demo Orin"}})
		case r.URL.Path == "/v1/edgewire/token":
			if r.Header.Get("Authorization") != "Bearer account-secret-never-browser" || r.Header.Get("X-Organization-ID") != "org" {
				t.Error("incorrect exchange authentication")
			}
			var scope struct {
				Devices, Targets []string
				TTL              int `json:"ttl_seconds"`
			}
			json.NewDecoder(r.Body).Decode(&scope)
			if len(scope.Devices) != 1 || scope.Devices[0] != "device" || len(scope.Targets) != 1 || (scope.Targets[0] != "arm-realtime" && scope.Targets[0] != "foxglove") || scope.TTL != 1200 {
				t.Errorf("incorrect scoped exchange: %+v", scope)
			}
			if f.exchangeStatus != 0 {
				w.WriteHeader(f.exchangeStatus)
				json.NewEncoder(w).Encode(map[string]any{"success": false, "msg": "account-secret-never-browser"})
				return
			}
			f.services = append(f.services, scope.Targets[0])
			f.issued++
			ttl := f.tokenTTL
			if ttl == 0 {
				ttl = 20 * time.Minute
			}
			respond(map[string]any{"token": "admrl_ew_secret-never-browser", "id": strings.Repeat("x", f.issued), "expires_at": time.Now().Add(ttl)})
		case strings.HasPrefix(r.URL.Path, "/v1/edgewire/token/") && r.Method == "DELETE":
			if r.Header.Get("Authorization") != "Bearer account-secret-never-browser" || r.Header.Get("X-Organization-ID") != "org" {
				t.Error("incorrect revoke authentication")
			}
			f.revoked++
			respond(nil)
		case r.URL.Path == "/v1/cli/auth/logout":
			f.logouts++
			respond(nil)
		default:
			t.Errorf("unexpected API route %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(f.server.Close)
	a, err := newLocalAuth(config{api: f.server.URL, org: "org", device: "device", service: "arm-realtime"})
	if err != nil {
		t.Fatal(err)
	}
	a.wait = func(ctx context.Context, d time.Duration) error {
		f.mu.Lock()
		f.intervals = append(f.intervals, d)
		f.mu.Unlock()
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-f.poll:
			return nil
		}
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		a.signOut(ctx)
	})
	return a, f
}
func signedIn(t *testing.T, a *localAuth, f *authFixture) {
	t.Helper()
	f.mu.Lock()
	f.approved = true
	f.mu.Unlock()
	if _, err := a.start(); err != nil {
		t.Fatal(err)
	}
	f.poll <- struct{}{}
	awaitAuth(t, func() bool { return a.status().State == "signed_in" })
}
func awaitAuth(t *testing.T, fn func() bool) {
	t.Helper()
	until := time.Now().Add(2 * time.Second)
	for time.Now().Before(until) {
		if fn() {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("auth state did not converge")
}

func TestBuiltInSignInScopedTokenAndSignOut(t *testing.T) {
	a, f := fixtureAuth(t)
	status, err := a.start()
	if err != nil || status.State != "pending" || status.UserCode != "TEST-CODE" {
		t.Fatal(status, err)
	}
	raw, _ := json.Marshal(status)
	if strings.Contains(string(raw), "private-device-code") {
		t.Fatal("private approval credential reached the browser")
	}
	f.poll <- struct{}{}
	awaitAuth(t, func() bool { f.mu.Lock(); defer f.mu.Unlock(); return f.polls == 1 })
	if a.status().State != "pending" {
		t.Fatal("approval must remain pending")
	}
	f.mu.Lock()
	f.approved = true
	f.mu.Unlock()
	f.poll <- struct{}{}
	awaitAuth(t, func() bool { return a.status().State == "signed_in" })
	first, err := a.credential(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if a.status().DeviceName != "Demo Orin" || a.status().DeviceID != "device" {
		t.Fatal("Admiral device metadata missing")
	}
	second, err := a.credential(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	first.release()
	first.release()
	a.signOut(context.Background())
	if second.account.Err() == nil || a.status().State != "signed_out" {
		t.Fatal("sign out did not cancel native sessions")
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.issued != 2 || f.revoked != 2 || f.logouts != 1 {
		t.Fatal(f.issued, f.revoked, f.logouts)
	}
	raw, _ = json.Marshal(a.status())
	if strings.Contains(string(raw), "secret") {
		t.Fatal("secret in status")
	}
}
func TestSignInSlowDownDenialAndCancellation(t *testing.T) {
	a, f := fixtureAuth(t)
	if _, err := a.start(); err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	f.refusal = "slow_down"
	f.mu.Unlock()
	f.poll <- struct{}{}
	awaitAuth(t, func() bool { f.mu.Lock(); defer f.mu.Unlock(); return len(f.intervals) >= 2 })
	f.mu.Lock()
	if f.intervals[0] != 2*time.Second || f.intervals[1] != 7*time.Second {
		t.Fatal(f.intervals)
	}
	f.refusal = "access_denied"
	f.mu.Unlock()
	f.poll <- struct{}{}
	awaitAuth(t, func() bool { return a.status().State == "signed_out" })
	if !strings.Contains(a.status().Message, "declined") {
		t.Fatal(a.status())
	}
	f.mu.Lock()
	f.refusal = ""
	f.mu.Unlock()
	if _, err := a.start(); err != nil {
		t.Fatal(err)
	}
	a.signOut(context.Background())
	f.mu.Lock()
	f.approved = true
	f.mu.Unlock()
	f.poll <- struct{}{}
	time.Sleep(10 * time.Millisecond)
	if a.status().State != "signed_out" {
		t.Fatal("cancelled sign-in came back")
	}
}
func TestAuthEndpointsAreLoopbackSameOriginAndExposeNoTokens(t *testing.T) {
	a, f := fixtureAuth(t)
	signedIn(t, a, f)
	g := gateway{cfg: config{dev: true, origin: "http://127.0.0.1:18110", wtURL: "https://127.0.0.1:18111/wt"}, auth: a}
	request := func(method, path, host, origin string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, path, nil)
		r.Host = host
		r.Header.Set("Origin", origin)
		w := httptest.NewRecorder()
		g.handler().ServeHTTP(w, r)
		return w
	}
	for _, path := range []string{"/auth/start", "/auth/logout"} {
		if w := request("POST", path, "127.0.0.1:18110", "https://evil.example"); w.Code != 403 {
			t.Fatal(w.Code)
		}
		if w := request("GET", path, "127.0.0.1:18110", ""); w.Code != 405 {
			t.Fatal(w.Code)
		}
	}
	if w := request("GET", "/auth/status", "evil.example", ""); w.Code != 403 {
		t.Fatal("rebound host accepted")
	}
	w := request("GET", "/auth/status", "127.0.0.1:18110", "")
	if w.Code != 200 || strings.Contains(w.Body.String(), "secret") {
		t.Fatal(w.Code, w.Body.String())
	}
	g.cfg.dev = false
	if w := request("GET", "/auth/status", "127.0.0.1:18110", ""); w.Code != 404 {
		t.Fatal("local auth exposed in hosted mode")
	}
}
func TestManagedSessionKeepsCredentialsOutOfPageAndRevokesOnDialFailure(t *testing.T) {
	for _, fail := range []bool{false, true} {
		t.Run(map[bool]string{false: "ticket", true: "dial-failure"}[fail], func(t *testing.T) {
			a, f := fixtureAuth(t)
			signedIn(t, a, f)
			g := gateway{cfg: config{dev: true, origin: "http://127.0.0.1:18110", wtURL: "https://127.0.0.1:18111/wt"}, auth: a, tickets: map[string]*ticket{}, slots: make(chan struct{}, 8)}
			g.dial = func(ctx context.Context, token string) (link, error) {
				if token != "admrl_ew_secret-never-browser" {
					t.Fatal("missing server-side token")
				}
				if fail {
					return nil, errors.New("secret details not for page")
				}
				x, y := net.Pipe()
				t.Cleanup(func() { x.Close(); y.Close() })
				return &localLink{x}, nil
			}
			r := httptest.NewRequest("POST", "/session", strings.NewReader(`{"credential":""}`))
			r.Header.Set("Origin", g.cfg.origin)
			w := httptest.NewRecorder()
			g.setup(w, r)
			if strings.Contains(w.Body.String(), "secret") {
				t.Fatal("credential leaked to browser")
			}
			if fail {
				if w.Code != 502 || len(g.slots) != 0 {
					t.Fatal(w.Code, len(g.slots))
				}
				f.mu.Lock()
				if f.revoked != 1 {
					t.Fatal(f.revoked)
				}
				f.mu.Unlock()
				return
			}
			if w.Code != 200 {
				t.Fatal(w.Code, w.Body.String())
			}
			for id, ticket := range g.tickets {
				a.signOut(context.Background())
				if ticket.ctx.Err() == nil {
					t.Fatal("logout left ticket authorized")
				}
				ticket.cancel()
				ticket.conn.Close()
				ticket.credentialCleanup()
				delete(g.tickets, id)
				<-g.slots
			}
		})
	}
}
func TestExpiredOrRevokedLoginRequiresSignIn(t *testing.T) {
	a, f := fixtureAuth(t)
	signedIn(t, a, f)
	f.mu.Lock()
	f.exchangeStatus = 401
	f.mu.Unlock()
	if _, err := a.credential(context.Background()); !errors.Is(err, errSignIn) {
		t.Fatal(err)
	}
	if a.status().State != "signed_out" {
		t.Fatal("revoked account stayed signed in")
	}
	if _, err := a.credential(context.Background()); !errors.Is(err, errSignIn) {
		t.Fatal(err)
	}
}
func TestAuthRejectsInsecureAPIAndDoesNotFollowRedirects(t *testing.T) {
	if _, err := newLocalAuth(config{api: "http://api.example"}); err == nil {
		t.Fatal("plaintext remote API accepted")
	}
	destination := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { t.Error("authorization followed redirect") }))
	defer destination.Close()
	source := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, destination.URL, 302) }))
	defer source.Close()
	a, err := newLocalAuth(config{api: source.URL})
	if err != nil {
		t.Fatal(err)
	}
	if err := a.call(context.Background(), "POST", "/v1/edgewire/token", "secret", nil, nil); err == nil {
		t.Fatal("redirect accepted")
	}
}

func TestOptionalDeviceNameCannotBlockOrMislabelSession(t *testing.T) {
	for _, test := range []struct {
		name   string
		status int
		id     string
	}{{"denied", 403, ""}, {"wrong device", 0, "other-device"}} {
		t.Run(test.name, func(t *testing.T) {
			a, f := fixtureAuth(t)
			f.documentStatus = test.status
			f.documentID = test.id
			signedIn(t, a, f)
			c, err := a.credential(context.Background())
			if err != nil {
				t.Fatal(err)
			}
			defer c.release()
			if a.status().DeviceName != "" {
				t.Fatal("Untrusted metadata labelled the connection")
			}
		})
	}
}

func TestCLIGrantsAndBrowserFallback(t *testing.T) {
	auth, fixture := fixtureAuth(t)
	dir := t.TempDir()
	cli := filepath.Join(dir, "admrl")
	logfile := filepath.Join(dir, "calls")
	expired := filepath.Join(dir, "expired")
	t.Setenv("TEST_CLI_CALLS", logfile)
	t.Setenv("TEST_CLI_EXPIRED", expired)
	const script = `#!/bin/sh
echo "$*" >> "$TEST_CLI_CALLS"
if [ -f "$TEST_CLI_EXPIRED" ]; then
	echo 'not signed in: run admrl login' >&2
	exit 1
fi
case "$1 $2 $3" in
  "get device device") echo '{"metadata":{"id":"device","name":"Orin Nano"}}' ;;
  "edgewire token revoke") ;;
  "edgewire token --device")
    echo "EdgeWire token id-$6 (expires soon). It is shown once." >&2
    echo "admrl_ew_$6" ;;
  *) exit 2 ;;
esac
`
	if err := os.WriteFile(cli, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	if auth.useCLI(filepath.Join(dir, "missing")) || auth.status().State != "signed_out" {
		t.Fatal("missing CLI should allow dashboard sign-in")
	}
	if !auth.useCLI(cli) || auth.status().DeviceName != "Orin Nano" || auth.status().State != "signed_in" {
		t.Fatal("expected reused CLI sign-in with the verified device name")
	}
	for _, service := range []string{"arm-realtime", "foxglove"} {
		c, err := auth.credentialFor(context.Background(), service)
		if err != nil || c.ID != "id-"+service || c.Token != "admrl_ew_"+service {
			t.Fatalf("missing scoped CLI credential for %s", service)
		}
	}
	auth.signOut(context.Background())
	out, err := os.ReadFile(logfile)
	if err != nil {
		t.Fatal(err)
	}
	for _, service := range []string{"arm-realtime", "foxglove"} {
		for _, want := range []string{"--device device --target " + service + " --ttl 20m", "revoke id-" + service} {
			if !strings.Contains(string(out), want+" --api "+auth.cfg.api+" --org org --no-login") {
				t.Errorf("missing scoped CLI operation %q", want)
			}
		}
	}
	if strings.Contains(string(out), "logout") || fixture.logouts != 0 || len(auth.issued) != 0 {
		t.Fatal("shutdown must release only this client's scoped grants")
	}
	if !auth.useCLI(cli) {
		t.Fatal("CLI sign-in should still be available after gateway shutdown")
	}
	if err := os.WriteFile(expired, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := auth.credential(context.Background()); !errors.Is(err, errSignIn) || auth.status().State != "signed_out" {
		t.Fatal("expired CLI session should allow dashboard sign-in")
	}
	signedIn(t, auth, fixture)
	if _, err := auth.credential(context.Background()); err != nil {
		t.Fatal("could not use dashboard sign-in following CLI expiry", err)
	}
}
