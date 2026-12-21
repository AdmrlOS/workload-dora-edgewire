package main

// Local-client sign-in uses Admiral's existing device approval and token
// exchange APIs. No CLI credential store is read and no credential is persisted.
import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"
)

var errSignIn = errors.New("Sign in with Admiral to connect to the robot.")

type authAPIError struct {
	status int
	code   string
}

func (e *authAPIError) Error() string {
	return fmt.Sprintf("Admiral request failed (HTTP %d).", e.status)
}

type authStatus struct {
	State           string    `json:"state"`
	Message         string    `json:"message"`
	UserCode        string    `json:"user_code,omitempty"`
	VerificationURL string    `json:"verification_url,omitempty"`
	ExpiresAt       time.Time `json:"expires_at,omitempty"`
	DeviceID        string    `json:"device_id,omitempty"`
	DeviceName      string    `json:"device_name,omitempty"`
}
type accountLogin struct {
	AccessToken string    `json:"access_token"`
	ExpiresAt   time.Time `json:"expires_at"`
}
type deviceApproval struct {
	DeviceCode      string `json:"device_code"`
	UserCode        string `json:"user_code"`
	VerificationURL string `json:"verification_uri"`
	CompleteURL     string `json:"verification_uri_complete"`
	ExpiresIn       int    `json:"expires_in"`
	Interval        int    `json:"interval"`
}
type authCredential struct {
	Token     string    `json:"token"`
	ID        string    `json:"id"`
	ExpiresAt time.Time `json:"expires_at"`
	account   context.Context
	release   func()
}
type localAuth struct {
	cfg           config
	http          *http.Client
	mu            sync.Mutex
	state         authStatus
	login         accountLogin
	cli           string
	generation    uint64
	pollCancel    context.CancelFunc
	account       context.Context
	accountCancel context.CancelFunc
	issued        map[string]*authCredential
	wait          func(context.Context, time.Duration) error
}

func newLocalAuth(c config) (*localAuth, error) {
	u, err := url.Parse(c.api)
	if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return nil, errors.New("Invalid Admiral API address.")
	}
	ip := net.ParseIP(u.Hostname())
	if u.Scheme != "https" && !(u.Scheme == "http" && ip != nil && ip.IsLoopback()) {
		return nil, errors.New("Admiral sign-in requires HTTPS.")
	}
	return &localAuth{cfg: c, http: &http.Client{Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
		state: authStatus{State: "signed_out", Message: "Sign in with Admiral. The app handles connection tokens for you."}, issued: make(map[string]*authCredential), wait: waitAuth}, nil
}

// Delegate credential access to the operator's CLI. The gateway receives only
// short-lived grants for the allowed services on the configured device.
func (a *localAuth) cliCommand(ctx context.Context, cli string, args ...string) *exec.Cmd {
	args = append(args, "--api", a.cfg.api, "--org", a.cfg.org, "--no-login")
	return exec.CommandContext(ctx, cli, args...)
}

func (a *localAuth) useCLI(cli string) bool {
	if cli == "" {
		return false
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := a.cliCommand(ctx, cli, "get", "device", a.cfg.device, "-o", "json").Output()
	var doc struct{ Metadata struct{ ID, Name string } }
	if err != nil || json.Unmarshal(out, &doc) != nil || doc.Metadata.ID != a.cfg.device {
		return false
	}
	a.cli = cli
	a.account, a.accountCancel = context.WithCancel(context.Background())
	a.state = authStatus{State: "signed_in", Message: "Connected with your Admiral CLI sign-in.", DeviceID: doc.Metadata.ID, DeviceName: doc.Metadata.Name}
	return true
}

func (a *localAuth) cliCredential(ctx context.Context, cli, service string, c *authCredential) error {
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	cmd := a.cliCommand(ctx, cli, "edgewire", "token", "--device", a.cfg.device, "--target", service, "--ttl", "20m")
	var status bytes.Buffer
	cmd.Stderr = &status
	c.ExpiresAt = time.Now().Add(20 * time.Minute)
	out, err := cmd.Output()
	if err != nil {
		// Only the user-facing sign-in hint is inspected. CLI diagnostics can
		// contain sensitive information and must never reach the browser.
		message := strings.ToLower(status.String())
		if strings.Contains(message, "admrl login") || strings.Contains(message, "not signed in") {
			return errSignIn
		}
		return errors.New("The Admiral CLI could not get an EdgeWire connection token.")
	}
	c.Token = strings.TrimSpace(string(out))
	// The CLI emits the credential on stdout and its revocation ID on stderr.
	for _, line := range strings.Split(status.String(), "\n") {
		fields := strings.Fields(line)
		if len(fields) >= 3 && fields[0] == "EdgeWire" && fields[1] == "token" {
			c.ID = fields[2]
			break
		}
	}
	return nil
}

func waitAuth(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
func (a *localAuth) call(ctx context.Context, method, path, bearer string, input, output any) error {
	var body io.Reader
	if input != nil {
		b, err := json.Marshal(input)
		if err != nil {
			return err
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(a.cfg.api, "/")+path, body)
	if err != nil {
		return errors.New("Cannot prepare Admiral request.")
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "admiral-arm-demo/0.6.6")
	if bearer != "" {
		req.Header.Set("Authorization", "Bearer "+bearer)
	}
	if strings.HasPrefix(path, "/v1/edgewire/") || strings.HasPrefix(path, "/v1/devices/") {
		req.Header.Set("X-Organization-ID", a.cfg.org)
	}
	response, err := a.http.Do(req)
	if err != nil {
		return errors.New("Cannot reach Admiral. Check your connection and try again.")
	}
	defer response.Body.Close()
	var envelope struct {
		Success   bool            `json:"success"`
		ErrorCode string          `json:"error_code"`
		Data      json.RawMessage `json:"data"`
	}
	if err = json.NewDecoder(io.LimitReader(response.Body, 65536)).Decode(&envelope); err != nil {
		return errors.New("Admiral returned an invalid response.")
	}
	if response.StatusCode < 200 || response.StatusCode >= 300 || !envelope.Success {
		code := envelope.ErrorCode
		if code == "" {
			var detail struct {
				Code  string `json:"error_code"`
				Error string `json:"error"`
			}
			json.Unmarshal(envelope.Data, &detail)
			code = detail.Code
			if code == "" {
				code = detail.Error
			}
		}
		return &authAPIError{response.StatusCode, code}
	}
	if output != nil && json.Unmarshal(envelope.Data, output) != nil {
		return errors.New("Admiral returned an invalid response.")
	}
	return nil
}
func (a *localAuth) status() authStatus {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.state.State == "signed_in" && a.cli == "" && !time.Now().Before(a.login.ExpiresAt) {
		return authStatus{State: "signed_out", Message: "Your Admiral sign-in expired. Sign in again."}
	}
	return a.state
}
func (a *localAuth) start() (authStatus, error) {
	a.mu.Lock()
	if (a.state.State == "signed_in" && (a.cli != "" || time.Now().Add(30*time.Second).Before(a.login.ExpiresAt))) || a.state.State == "pending" || a.state.State == "starting" {
		s := a.state
		a.mu.Unlock()
		return s, nil
	}
	if a.pollCancel != nil {
		a.pollCancel()
	}
	a.generation++
	generation := a.generation
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	a.pollCancel = cancel
	a.state = authStatus{State: "starting", Message: "Preparing your Admiral sign-in…"}
	a.mu.Unlock()
	host, _ := os.Hostname()
	var approval deviceApproval
	err := a.call(ctx, "POST", "/v1/cli/auth/device", "", map[string]string{"client_name": "Admiral arm demo", "client_host": host, "client_version": "0.6.6"}, &approval)
	link := approval.CompleteURL
	if link == "" {
		link = approval.VerificationURL
	}
	u, urlErr := url.Parse(link)
	if err == nil && (approval.DeviceCode == "" || approval.UserCode == "" || approval.ExpiresIn <= 0 || urlErr != nil || u.Scheme != "https" || u.Host == "" || u.User != nil) {
		err = errors.New("Admiral returned invalid sign-in details.")
	}
	a.mu.Lock()
	if a.generation != generation {
		a.mu.Unlock()
		cancel()
		return a.status(), context.Canceled
	}
	if err != nil {
		cancel()
		a.state = authStatus{State: "signed_out", Message: err.Error()}
		s := a.state
		a.mu.Unlock()
		return s, err
	}
	expiry := time.Now().Add(min(time.Duration(approval.ExpiresIn)*time.Second, 10*time.Minute))
	a.state = authStatus{State: "pending", Message: "Approve this sign-in in Admiral. Check that the codes match.", UserCode: approval.UserCode, VerificationURL: link, ExpiresAt: expiry}
	s := a.state
	a.mu.Unlock()
	go a.poll(ctx, cancel, generation, approval, expiry)
	return s, nil
}
func (a *localAuth) poll(ctx context.Context, cancel context.CancelFunc, generation uint64, approval deviceApproval, expiry time.Time) {
	defer cancel()
	interval := time.Duration(approval.Interval) * time.Second
	if interval < time.Second {
		interval = 5 * time.Second
	}
	fail := func(message string) {
		a.mu.Lock()
		defer a.mu.Unlock()
		if a.generation == generation {
			a.state = authStatus{State: "signed_out", Message: message}
		}
	}
	for time.Now().Before(expiry) {
		if a.wait(ctx, interval) != nil {
			if errors.Is(ctx.Err(), context.DeadlineExceeded) {
				fail("The sign-in code expired. Try again.")
			}
			return
		}
		var login accountLogin
		err := a.call(ctx, "POST", "/v1/cli/auth/token", "", map[string]string{"device_code": approval.DeviceCode}, &login)
		if err == nil {
			if login.AccessToken == "" || len(login.AccessToken) > 8192 || !time.Now().Add(30*time.Second).Before(login.ExpiresAt) {
				fail("Admiral returned an expired sign-in. Try again.")
				return
			}
			a.mu.Lock()
			if a.generation != generation || ctx.Err() != nil {
				a.mu.Unlock()
				cleanup, done := context.WithTimeout(context.Background(), 5*time.Second)
				a.call(cleanup, "POST", "/v1/cli/auth/logout", login.AccessToken, nil, nil)
				done()
				return
			}
			if a.accountCancel != nil {
				a.accountCancel()
			}
			a.account, a.accountCancel = context.WithCancel(context.Background())
			a.login = login
			a.state = authStatus{State: "signed_in", Message: "Signed in to Admiral. Connection tokens are handled by this app.", ExpiresAt: login.ExpiresAt}
			a.mu.Unlock()
			return
		}
		var refusal *authAPIError
		if !errors.As(err, &refusal) {
			if ctx.Err() != nil {
				if errors.Is(ctx.Err(), context.DeadlineExceeded) {
					fail("The sign-in code expired. Try again.")
				}
				return
			}
			continue
		}
		switch refusal.code {
		case "authorization_pending":
			continue
		case "slow_down":
			interval += 5 * time.Second
			continue
		case "access_denied":
			fail("Sign-in was declined. You can try again.")
			return
		case "expired_token":
			fail("The sign-in code expired. Try again.")
			return
		default:
			fail("Admiral could not complete sign-in. Try again.")
			return
		}
	}
	fail("The sign-in code expired. Try again.")
}
func (a *localAuth) credential(ctx context.Context) (*authCredential, error) {
	return a.credentialFor(ctx, a.cfg.service)
}
func (a *localAuth) credentialFor(ctx context.Context, service string) (*authCredential, error) {
	if service != a.cfg.service && service != "foxglove" && service != "arm" {
		return nil, errors.New("Unsupported demo service")
	}
	a.mu.Lock()
	login, account, generation, cli := a.login, a.account, a.generation, a.cli
	a.mu.Unlock()
	if account == nil || account.Err() != nil || (cli == "" && (login.AccessToken == "" || !time.Now().Add(30*time.Second).Before(login.ExpiresAt))) {
		return nil, errSignIn
	}
	// Optional display metadata comes from Admiral, never from workload packets.
	// A denied or unavailable document must not block the EdgeWire connection.
	a.mu.Lock()
	needName := a.state.DeviceName == ""
	a.mu.Unlock()
	if cli == "" && needName {
		lookup, cancel := context.WithTimeout(ctx, 2*time.Second)
		var document struct{ Metadata struct{ ID, Name string } }
		err := a.call(lookup, "GET", "/v1/devices/"+url.PathEscape(a.cfg.device)+"/document", login.AccessToken, nil, &document)
		cancel()
		if err == nil && document.Metadata.ID == a.cfg.device {
			a.mu.Lock()
			if a.generation == generation && a.login.AccessToken == login.AccessToken {
				a.state.DeviceID = a.cfg.device
				a.state.DeviceName = strings.TrimSpace(document.Metadata.Name)
				if len(a.state.DeviceName) > 120 {
					a.state.DeviceName = a.state.DeviceName[:120]
				}
			}
			a.mu.Unlock()
		}
	}
	var c authCredential
	var err error
	if cli != "" {
		err = a.cliCredential(ctx, cli, service, &c)
	} else {
		err = a.call(ctx, "POST", "/v1/edgewire/token", login.AccessToken, map[string]any{"devices": []string{a.cfg.device}, "targets": []string{service}, "ttl_seconds": 1200}, &c)
	}
	if err != nil {
		var refusal *authAPIError
		if errors.Is(err, errSignIn) || (errors.As(err, &refusal) && refusal.status == 401) {
			a.mu.Lock()
			if a.generation == generation {
				a.generation++
				a.cli = ""
				a.login = accountLogin{}
				a.state = authStatus{State: "signed_out", Message: "Your Admiral sign-in ended. Sign in again."}
				if a.accountCancel != nil {
					a.accountCancel()
				}
			}
			a.mu.Unlock()
			return nil, errSignIn
		}
		return nil, err
	}
	if c.ID == "" {
		return nil, errors.New("Admiral returned an invalid connection token.")
	}
	c.account = account
	c.release = sync.OnceFunc(func() {
		cleanup, done := context.WithTimeout(context.Background(), 5*time.Second)
		defer done()
		if cli != "" {
			a.cliCommand(cleanup, cli, "edgewire", "token", "revoke", c.ID).Run()
		} else {
			a.call(cleanup, "DELETE", "/v1/edgewire/token/"+url.PathEscape(c.ID), login.AccessToken, nil, nil)
		}
		a.mu.Lock()
		delete(a.issued, c.ID)
		a.mu.Unlock()
	})
	if !strings.HasPrefix(c.Token, "admrl_ew_") || len(c.Token) > 4096 || !time.Now().Add(time.Second).Before(c.ExpiresAt) {
		c.release()
		return nil, errors.New("Admiral returned an invalid connection token.")
	}
	a.mu.Lock()
	if a.generation != generation || a.login.AccessToken != login.AccessToken {
		a.mu.Unlock()
		c.release()
		return nil, errSignIn
	}
	a.issued[c.ID] = &c
	a.mu.Unlock()
	return &c, nil
}
func (a *localAuth) signOut(ctx context.Context) {
	a.mu.Lock()
	a.generation++
	if a.pollCancel != nil {
		a.pollCancel()
	}
	if a.accountCancel != nil {
		a.accountCancel()
	}
	login := a.login
	a.cli = ""
	a.login = accountLogin{}
	credentials := make([]*authCredential, 0, len(a.issued))
	for _, c := range a.issued {
		credentials = append(credentials, c)
	}
	a.state = authStatus{State: "signed_out", Message: "Signed out. Sign in with Admiral to connect again."}
	a.mu.Unlock()
	var wg sync.WaitGroup
	for _, c := range credentials {
		wg.Add(1)
		go func() { defer wg.Done(); c.release() }()
	}
	if login.AccessToken != "" {
		a.call(ctx, "POST", "/v1/cli/auth/logout", login.AccessToken, nil, nil)
	}
	wg.Wait()
}
func (g *gateway) authHandler(w http.ResponseWriter, r *http.Request) {
	if g.auth == nil || !g.cfg.dev {
		http.NotFound(w, r)
		return
	}
	origin, _ := url.Parse(g.cfg.origin)
	if r.Host != origin.Host {
		http.Error(w, "Same host required", 403)
		return
	}
	if r.URL.Path == "/auth/status" && r.Method == "GET" {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(g.auth.status())
		return
	}
	if r.Method != "POST" {
		http.Error(w, "POST required", 405)
		return
	}
	if r.Header.Get("Origin") != g.cfg.origin {
		http.Error(w, "Same origin required", 403)
		return
	}
	switch r.URL.Path {
	case "/auth/start":
		s, err := g.auth.start()
		if err != nil {
			http.Error(w, s.Message, 502)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(s)
	case "/auth/logout":
		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()
		g.auth.signOut(ctx)
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(g.auth.status())
	default:
		http.NotFound(w, r)
	}
}
