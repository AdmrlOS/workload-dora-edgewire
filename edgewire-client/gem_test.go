package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const gemOrigin = "http://127.0.0.1:18110"

func gemGateway(t *testing.T) *gateway {
	t.Helper()
	cfg := config{dev: true, origin: gemOrigin, device: "device", org: "org", service: "arm-realtime", api: "https://example.invalid"}
	auth, err := newLocalAuth(cfg)
	if err != nil {
		t.Fatal(err)
	}
	// A local CLI fixture refuses any grant not scoped to this device's arm.
	cli := filepath.Join(t.TempDir(), "admrl")
	const script = `#!/bin/sh
case "$*" in
  "get device device "*) echo '{"metadata":{"id":"device","name":"Test Orin"}}' ;;
  "edgewire token --device device --target arm --ttl 20m "*)
    echo "EdgeWire token test-id" >&2
    echo "admrl_ew_test-secret" ;;
  "edgewire token revoke test-id "*) echo released >> "$0.released" ;;
  *) exit 1 ;;
esac
`
	if err := os.WriteFile(cli, []byte(script), 0700); err != nil || !auth.useCLI(cli) {
		t.Fatal("Could not start test CLI", err)
	}
	t.Cleanup(func() { auth.signOut(context.Background()) })
	return &gateway{cfg: cfg, auth: auth}
}

func gemRequest(body string) *http.Request {
	req := httptest.NewRequest(http.MethodPost, gemOrigin+"/api/gem", strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json; charset=utf-8")
	req.Header.Set("Origin", gemOrigin)
	req.Header.Set("Authorization", "Bearer operator-secret")
	req.Header.Set("Cookie", "operator-secret=true")
	req.Header.Set("X-Forwarded-Host", "operator-secret")
	return req
}

func gemCall(g *gateway, req *http.Request) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	g.handler().ServeHTTP(w, req)
	return w
}

func gemBackend(t *testing.T, g *gateway, handler http.HandlerFunc) {
	t.Helper()
	s := httptest.NewServer(handler)
	t.Cleanup(s.Close)
	g.gemDial = func(ctx context.Context, token string) (link, error) {
		if token != "admrl_ew_test-secret" {
			t.Error("Missing arm-scoped grant")
		}
		conn, err := (&net.Dialer{}).DialContext(ctx, "tcp", s.Listener.Addr().String())
		return verifiedFoxgloveLink{conn}, err
	}
}

func TestGEMForwardsOnlyJSONAndRevokesCLIGrant(t *testing.T) {
	g := gemGateway(t)
	const body = `{"images":{"wrist":"frame1","head":"frame2"}}`
	gemBackend(t, g, func(w http.ResponseWriter, r *http.Request) {
		payload, err := io.ReadAll(r.Body)
		if err != nil || string(payload) != body || r.Method != "POST" || r.Host != "gem" || r.RequestURI != "/api/gem" || r.Header.Get("Origin") != "http://gem" || r.Header.Get("Content-Type") != "application/json" {
			t.Error("Wrong GEM device request")
		}
		headers, _ := json.Marshal(r.Header)
		if strings.Contains(string(headers), "secret") {
			t.Error("Credential reached workload")
		}
		w.Header().Set("Set-Cookie", "device-secret=true")
		w.WriteHeader(http.StatusAccepted)
		io.WriteString(w, `{"ok":true}`)
	})
	resp := gemCall(g, gemRequest(body))
	if resp.Code != http.StatusAccepted || resp.Body.String() != `{"ok":true}` || resp.Header().Get("Set-Cookie") != "" || resp.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("Unexpected GEM response", resp)
	}
	awaitAuth(t, func() bool {
		_, err := os.Stat(g.auth.cli + ".released")
		return err == nil
	})
}

func TestGEMRequiresSameOriginAndBoundedJSON(t *testing.T) {
	g := gemGateway(t)
	g.gemDial = func(context.Context, string) (link, error) {
		t.Error("Unexpected device connection")
		return nil, errors.New("secret")
	}
	for _, tc := range []struct {
		status int
		edit   func(*http.Request)
	}{
		{403, func(r *http.Request) { r.Host = "unrelated.example" }},
		{403, func(r *http.Request) { r.Header.Del("Origin") }},
		{403, func(r *http.Request) { r.Header.Set("Origin", "https://unrelated.example") }},
		{400, func(r *http.Request) { r.Method = http.MethodGet }},
		{400, func(r *http.Request) { r.URL.RawQuery = "service=other" }},
		{415, func(r *http.Request) { r.Header.Set("Content-Type", "text/plain") }},
		{400, func(r *http.Request) { r.Body = io.NopCloser(strings.NewReader("invalid")) }},
		{413, func(r *http.Request) {
			r.Body = io.NopCloser(strings.NewReader(strings.Repeat(" ", gemRequestLimit) + "{}"))
		}},
	} {
		req := gemRequest("{}")
		tc.edit(req)
		if resp := gemCall(g, req); resp.Code != tc.status || !json.Valid(resp.Body.Bytes()) {
			t.Errorf("Wanted %d, received %v", tc.status, resp)
		}
	}
	g.auth.signOut(context.Background())
	if resp := gemCall(g, gemRequest("{}")); resp.Code != http.StatusUnauthorized {
		t.Fatal("Signed-out request allowed", resp)
	}
}

func TestGEMRejectsUnverifiedLinkRedirectsAndBadResponses(t *testing.T) {
	g := gemGateway(t)
	g.gemDial = func(context.Context, string) (link, error) {
		c, peer := net.Pipe()
		peer.Close()
		return &localLink{c}, nil
	}
	if resp := gemCall(g, gemRequest("{}")); resp.Code != http.StatusBadGateway {
		t.Fatal("Unverified link accepted")
	}
	for _, tc := range []struct {
		status int
		body   string
	}{
		{302, "{}"}, {200, "secret"}, {200, "{}" + strings.Repeat(" ", gemResponseLimit)},
	} {
		gemBackend(t, g, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Location", "/elsewhere")
			w.WriteHeader(tc.status)
			io.WriteString(w, tc.body)
		})
		resp := gemCall(g, gemRequest("{}"))
		if resp.Code != http.StatusBadGateway || resp.Header().Get("Location") != "" || strings.Contains(resp.Body.String(), "secret") {
			t.Fatal("Unsafe device response", resp)
		}
	}
}

func TestGEMSignOutCancelsOutstandingInference(t *testing.T) {
	g := gemGateway(t)
	started := make(chan struct{})
	g.gemDial = func(ctx context.Context, _ string) (link, error) {
		close(started)
		<-ctx.Done()
		return nil, ctx.Err()
	}
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() { done <- gemCall(g, gemRequest("{}")) }()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("Request did not start")
	}
	if gemCall(g, gemRequest("{}")).Code != http.StatusTooManyRequests {
		t.Fatal("Second request must not queue")
	}
	g.auth.signOut(context.Background())
	select {
	case resp := <-done:
		if resp.Code != http.StatusGatewayTimeout {
			t.Fatal(resp.Code)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Sign-out did not cancel GEM request")
	}
}
