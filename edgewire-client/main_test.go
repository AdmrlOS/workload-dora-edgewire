package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/AdmrlOS/edgewire"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/webtransport-go"
)

func TestConnectionFailurePreservesDiagnosisWithoutLeakingSecrets(t *testing.T) {
	const secret = "admrl_ew_secret-do-not-log"
	for _, tc := range []struct {
		err  error
		want string
	}{
		{&edgewire.Error{Kind: "no_path", Reason: secret, Err: errors.New(secret)}, "[no_path]"},
		{&edgewire.Error{Kind: "no_path", RelayNotEntitled: true}, "does not permit relay"},
		{fmt.Errorf("%s: %w", secret, &edgewire.Error{Kind: "auth_failed"}), "[auth_failed]"},
		{&edgewire.Error{Kind: "device_unreachable", Code: 504, Op: secret}, "[device_unreachable, code 504]"},
		{&edgewire.Error{Kind: secret, Reason: secret}, "verified device connection"},
		{errors.New(secret), "verified device connection"},
		{context.DeadlineExceeded, "timed out"},
	} {
		message := connectionFailure(tc.err)
		if !strings.Contains(message, tc.want) || strings.Contains(message, secret) {
			t.Fatalf("unsafe or unhelpful message: %q", message)
		}
	}
}

func TestServiceRefusalDuringRestartIsRetryable(t *testing.T) {
	g := &gateway{cfg: config{origin: "http://127.0.0.1:18110", service: "arm-realtime"}, slots: make(chan struct{}, 1)}
	for _, tc := range []struct {
		code, status int
		want         string
	}{
		{http.StatusConflict, http.StatusServiceUnavailable, "workload health and recent restarts"},
		{http.StatusNotFound, http.StatusUnprocessableEntity, "not configured on the workload"},
	} {
		g.dial = func(context.Context, string) (link, error) {
			return nil, &edgewire.Error{Kind: "service_not_configured", Code: tc.code, Reason: "admrl_ew_secret"}
		}
		r := httptest.NewRequest("POST", "/session", strings.NewReader(`{"credential":"admrl_ew_test"}`))
		r.Header.Set("Origin", g.cfg.origin)
		w := httptest.NewRecorder()
		g.setup(w, r)
		body := w.Body.String()
		if w.Code != tc.status || !strings.Contains(body, tc.want) || !strings.Contains(body, fmt.Sprintf("[service_not_configured, code %d]", tc.code)) ||
			strings.Contains(body, "admrl_ew_") || len(g.slots) != 0 {
			t.Fatalf("upstream %d: status=%d slots=%d body=%q", tc.code, w.Code, len(g.slots), body)
		}
	}
}

func TestFailedArmConnectionReportsPathPolicyAndReleasesSlot(t *testing.T) {
	g := &gateway{cfg: config{origin: "http://127.0.0.1:18110"}, slots: make(chan struct{}, 1)}
	g.dial = func(context.Context, string) (link, error) {
		return nil, &edgewire.Error{Kind: "no_path", RelayNotEntitled: true, Reason: "admrl_ew_secret"}
	}
	r := httptest.NewRequest("POST", "/session", strings.NewReader(`{"credential":"admrl_ew_test"}`))
	r.Header.Set("Origin", g.cfg.origin)
	w := httptest.NewRecorder()
	g.setup(w, r)
	if w.Code != http.StatusBadGateway || !strings.Contains(w.Body.String(), "does not permit relay") || strings.Contains(w.Body.String(), "admrl_ew_") || len(g.slots) != 0 {
		t.Fatalf("failed connection left an unusable or unsafe response: status=%d slots=%d body=%q", w.Code, len(g.slots), w.Body.String())
	}
}

func TestGatewayDatagramsAndSingleUseTicket(t *testing.T) {
	udp, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer udp.Close()
	go func() {
		b := make([]byte, 2000)
		for {
			n, a, e := udp.ReadFrom(b)
			if e != nil {
				return
			}
			udp.WriteTo(b[:n], a)
		}
	}()
	certificate, _, err := devCertificate()
	if err != nil {
		t.Fatal(err)
	}
	// Both preferred ports are already owned by another process. The chosen
	// replacement URLs must work for session setup and actual QUIC datagrams.
	occupiedHTTP, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer occupiedHTTP.Close()
	c := config{dev: true, httpListen: occupiedHTTP.Addr().String(), listen: udp.LocalAddr().String(), devUDP: udp.LocalAddr().String(), deadline: 20 * time.Millisecond}
	httpListener, listener, err := bindListeners(&c)
	if err != nil {
		t.Fatal(err)
	}
	defer httpListener.Close()
	defer listener.Close()
	if c.httpListen == occupiedHTTP.Addr().String() || c.listen == udp.LocalAddr().String() {
		t.Fatal("occupied port was reused")
	}
	g := &gateway{cfg: c, tickets: map[string]*ticket{}, slots: make(chan struct{}, 8)}
	g.dial = g.open
	g.wt = &webtransport.Server{H3: &http3.Server{TLSConfig: http3.ConfigureTLSConfig(&tls.Config{Certificates: []tls.Certificate{certificate}})}, CheckOrigin: func(r *http.Request) bool { return r.Header.Get("Origin") == c.origin }}
	g.wt.H3.Handler = g.handler()
	go g.wt.Serve(listener)
	defer g.wt.Close()
	server := &http.Server{Handler: g.handler()}
	go server.Serve(httpListener)
	defer server.Close()
	post := func(origin string) *httptest.ResponseRecorder {
		req, err := http.NewRequest("POST", c.origin+"/session", strings.NewReader(`{"credential":""}`))
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Origin", origin)
		client := &http.Client{Timeout: 5 * time.Second}
		response, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer response.Body.Close()
		w := httptest.NewRecorder()
		w.WriteHeader(response.StatusCode)
		if _, err := io.Copy(w, response.Body); err != nil {
			t.Fatal(err)
		}
		return w
	}
	if got := post("https://unrelated.example").Code; got != 403 {
		t.Fatalf("cross-origin setup: %d", got)
	}
	w := post(c.origin)
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	var setup struct {
		URL string `json:"url"`
	}
	json.Unmarshal(w.Body.Bytes(), &setup)
	roots := x509.NewCertPool()
	cert, err := x509.ParseCertificate(certificate.Certificate[0])
	if err != nil {
		t.Fatal(err)
	}
	roots.AddCert(cert)
	dialer := &webtransport.Transport{TLSClientConfig: &tls.Config{RootCAs: roots}}
	defer dialer.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	headers := http.Header{"Origin": []string{c.origin}}
	_, session, err := dialer.Dial(ctx, setup.URL, headers)
	if err != nil {
		t.Fatal(err)
	}
	payload := bytes.Repeat([]byte("a"), maxPacket)
	if err = session.SendDatagram(payload); err != nil {
		t.Fatal(err)
	}
	reply, err := session.ReceiveDatagram(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(payload, reply) {
		t.Fatal("datagram boundaries/payload changed")
	}
	response, _, err := dialer.Dial(ctx, setup.URL, headers)
	if err == nil || response == nil || response.StatusCode != 401 {
		t.Fatalf("ticket reuse accepted: %v", err)
	}
	if response != nil {
		io.Copy(io.Discard, response.Body)
		response.Body.Close()
	}
	session.CloseWithError(0, "")
	until := time.Now().Add(time.Second)
	for len(g.slots) > 0 && time.Now().Before(until) {
		time.Sleep(time.Millisecond)
	}
	if len(g.slots) != 0 {
		t.Fatal("session did not release native connection slot")
	}
}

func TestLatestQueueDoesNotAccumulate(t *testing.T) {
	q := make(chan queued, 1)
	replace(q, queued{data: []byte("old")})
	if !replace(q, queued{data: []byte("latest")}) {
		t.Fatal("expected replacement")
	}
	if string((<-q).data) != "latest" || len(q) != 0 {
		t.Fatal("stale message retained")
	}
}

func TestDevelopmentCredentialNeverAppliesOutsideLoopbackMode(t *testing.T) {
	for _, dev := range []bool{false, true} {
		t.Run(map[bool]string{false: "production", true: "development"}[dev], func(t *testing.T) {
			g := &gateway{cfg: config{dev: dev, devCredential: "admrl_ew_test_scoped", origin: "http://localhost:18110", wtURL: "https://localhost:18111/wt"}, tickets: map[string]*ticket{}, slots: make(chan struct{}, 8)}
			called := false
			g.dial = func(ctx context.Context, credential string) (link, error) {
				called = true
				if credential != "admrl_ew_test_scoped" {
					t.Fatal("wrong server-side credential")
				}
				a, b := net.Pipe()
				t.Cleanup(func() { a.Close(); b.Close() })
				return &localLink{a}, nil
			}
			req := httptest.NewRequest("POST", "/session", strings.NewReader(`{"credential":""}`))
			req.Header.Set("Origin", g.cfg.origin)
			response := httptest.NewRecorder()
			g.setup(response, req)
			if !dev {
				if response.Code != 401 || called {
					t.Fatal("development credential escaped into production")
				}
			} else {
				if response.Code != 200 || !called {
					t.Fatal("development credential was not used")
				}
				for key, ticket := range g.tickets {
					ticket.cancel()
					ticket.conn.Close()
					delete(g.tickets, key)
					<-g.slots
				}
			}
		})
	}
}

func TestEmbeddedFrontendWorksWithoutAnAssetDirectory(t *testing.T) {
	g := &gateway{cfg: config{wtURL: "https://127.0.0.1:18111/wt"}}
	for _, path := range []string{"/", "/app.js", "/teleop.js", "/datagram-transport.js", "/arm-gl.js", "/gem.bin", "/gem-credits.txt", "/cameras.js", "/style.css", "/foxglove.html", "/foxglove-layout.json", "/dora-logo.svg", "/dora-logo.svg"} {
		response := httptest.NewRecorder()
		g.handler().ServeHTTP(response, httptest.NewRequest("GET", path, nil))
		if response.Code != 200 || response.Body.Len() == 0 {
			t.Fatalf("embedded %s: %d", path, response.Code)
		}
		if response.Header().Get("Content-Type") == "" {
			t.Fatalf("missing MIME type: %s", path)
		}
	}
	for _, path := range []string{"/main.go", "/assets/", "/go.mod", "/unlisted-file"} {
		response := httptest.NewRecorder()
		g.handler().ServeHTTP(response, httptest.NewRequest("GET", path, nil))
		if response.Code != 404 {
			t.Fatalf("unexpected asset exposure %s: %d", path, response.Code)
		}
	}
}
