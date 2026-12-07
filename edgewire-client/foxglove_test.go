package main

import (
	"bufio"
	"context"
	"crypto/sha1"
	"encoding/base64"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"github.com/AdmrlOS/edgewire"
)

type verifiedFoxgloveLink struct{ net.Conn }

func (l verifiedFoxgloveLink) route() map[string]any {
	return map[string]any{"authenticated": true, "path": "direct", "device_fingerprint": "verified-device"}
}

func foxgloveFixture(t *testing.T) (*gateway, *authFixture) {
	t.Helper()
	a, fixture := fixtureAuth(t)
	g := &gateway{cfg: config{dev: true, origin: "http://127.0.0.1:18110", device: "device"}, auth: a}
	if err := g.startFoxglove("127.0.0.1:0"); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(g.fox.close)
	return g, fixture
}

func foxgloveRequest(t *testing.T, address, host, origin string) (net.Conn, *http.Response, *bufio.Reader) {
	t.Helper()
	c, err := net.DialTimeout("tcp", address, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	c.SetDeadline(time.Now().Add(3 * time.Second))
	request, _ := http.NewRequest("GET", "http://"+address+"/", nil)
	request.Host = host
	request.Header.Set("Authorization", "Bearer should-not-reach-device")
	request.Header.Set("Cookie", "should-not-reach-device=true")
	request.Header.Set("Upgrade", "websocket")
	request.Header.Set("Connection", "Upgrade")
	request.Header.Set("Sec-WebSocket-Version", "13")
	request.Header.Set("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ==")
	request.Header.Set("Sec-WebSocket-Protocol", "foxglove.websocket.v1")
	if origin != "" {
		request.Header.Set("Origin", origin)
	}
	if err = request.Write(c); err != nil {
		t.Fatal(err)
	}
	reader := bufio.NewReader(c)
	response, err := http.ReadResponse(reader, request)
	if err != nil {
		t.Fatal(err)
	}
	return c, response, reader
}

func TestFoxgloveSharesApprovalButScopesTokensAndClosesOnSignOut(t *testing.T) {
	g, fixture := foxgloveFixture(t)
	signedIn(t, g.auth, fixture)
	arm, err := g.auth.credential(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	arm.release()
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
			t.Error("Credentials must not be sent to the Foxglove workload")
		}
		c, b, err := w.(http.Hijacker).Hijack()
		if err != nil {
			return
		}
		defer c.Close()
		accept := sha1.Sum([]byte(r.Header.Get("Sec-WebSocket-Key") + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
		b.WriteString("HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Protocol: foxglove.websocket.v1\r\nSec-WebSocket-Accept: " + base64.StdEncoding.EncodeToString(accept[:]) + "\r\n\r\n")
		b.Write([]byte{0x82, 3, 'A', 'R', 'M'})
		b.Flush()
		io.Copy(c, b)
	}))
	defer backend.Close()
	g.fox.dial = func(ctx context.Context, token string) (link, error) {
		if token != "admrl_ew_secret-never-browser" {
			t.Error("Missing native EdgeWire credential")
		}
		conn, err := (&net.Dialer{}).DialContext(ctx, "tcp", strings.TrimPrefix(backend.URL, "http://"))
		return verifiedFoxgloveLink{conn}, err
	}
	address := g.fox.listen.Addr().String()
	c, response, reader := foxgloveRequest(t, address, address, "https://app.foxglove.dev")
	if response.StatusCode != 101 {
		t.Fatal(response.Status)
	}
	frame := make([]byte, 5)
	if _, err := io.ReadFull(reader, frame); err != nil || string(frame[2:]) != "ARM" {
		t.Fatal(frame, err)
	}
	if _, err := c.Write([]byte("operator-client")); err != nil {
		t.Fatal(err)
	}
	echo := make([]byte, len("operator-client"))
	if _, err := io.ReadFull(reader, echo); err != nil || string(echo) != "operator-client" {
		t.Fatal(string(echo), err)
	}
	if g.fox.status()["authenticated"] != true {
		t.Fatal("Separate Foxglove connection was not verified")
	}
	fixture.mu.Lock()
	if strings.Join(fixture.services, ",") != "arm-realtime,foxglove" || fixture.polls != 1 {
		t.Error("One approval must provide two independently scoped tokens", fixture.services, fixture.polls)
	}
	fixture.mu.Unlock()
	g.auth.signOut(context.Background())
	c.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := reader.ReadByte(); err == nil {
		t.Fatal("Sign-out left the Foxglove socket open")
	}
	awaitAuth(t, func() bool { return g.fox.status()["authenticated"] == false })
}

func TestFoxgloveRejectsOtherOriginsHostsAndSignedOutAccess(t *testing.T) {
	g, fixture := foxgloveFixture(t)
	address := g.fox.listen.Addr().String()
	for _, test := range []struct {
		host, origin string
		status       int
	}{
		{address, "https://unrelated.example", 403},
		{"attacker.example:18765", "https://app.foxglove.dev", 403},
		{address, "null", 403},
		{address, "file://", 401},
		{address, "", 401},
	} {
		_, response, _ := foxgloveRequest(t, address, test.host, test.origin)
		if response.StatusCode != test.status {
			t.Error(test, response.Status)
		}
		body, _ := io.ReadAll(response.Body)
		response.Body.Close()
		if strings.Contains(string(body), "secret") {
			t.Fatal("Credential in response")
		}
	}
	fixture.mu.Lock()
	defer fixture.mu.Unlock()
	if fixture.issued != 0 {
		t.Fatal("Rejected browser access issued a token")
	}
}

func TestFoxgloveReportsPathPolicyWithoutLeakingCredentials(t *testing.T) {
	g, fixture := foxgloveFixture(t)
	signedIn(t, g.auth, fixture)
	g.fox.dial = func(context.Context, string) (link, error) {
		return nil, &edgewire.Error{Kind: "no_path", RelayNotEntitled: true, Reason: "admrl_ew_secret"}
	}
	address := g.fox.listen.Addr().String()
	_, response, _ := foxgloveRequest(t, address, address, "https://app.foxglove.dev")
	defer response.Body.Close()
	body, _ := io.ReadAll(response.Body)
	message, _ := g.fox.status()["message"].(string)
	if response.StatusCode != http.StatusBadGateway || !strings.Contains(string(body), "does not permit relay") || !strings.Contains(message, "[no_path]") || strings.Contains(string(body)+message, "admrl_ew_") || g.fox.status()["authenticated"] != false {
		t.Fatalf("unsafe or misleading Foxglove failure: status=%d body=%q message=%q", response.StatusCode, body, message)
	}
}

func TestFoxglovePortSelectionAndShutdown(t *testing.T) {
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer occupied.Close()
	a, _ := fixtureAuth(t)
	g := &gateway{cfg: config{dev: true}, auth: a}
	if err := g.startFoxglove(occupied.Addr().String()); err != nil {
		t.Fatal(err)
	}
	if g.fox.listen.Addr().String() == occupied.Addr().String() {
		t.Fatal("Occupied port was reused")
	}
	address := g.fox.listen.Addr().String()
	g.fox.close()
	if conn, err := net.DialTimeout("tcp", address, time.Second); err == nil {
		conn.Close()
		t.Fatal("Listener survived client shutdown")
	}
	if err := g.startFoxglove("0.0.0.0:18765"); err == nil {
		g.fox.close()
		t.Fatal("Public Foxglove listener accepted")
	}
}

func TestFoxgloveTokenExpiryClosesUpgradedSocket(t *testing.T) {
	g, fixture := foxgloveFixture(t)
	signedIn(t, g.auth, fixture)
	fixture.mu.Lock()
	fixture.tokenTTL = 1500 * time.Millisecond
	fixture.mu.Unlock()
	g.fox.dial = func(ctx context.Context, _ string) (link, error) {
		client, backend := net.Pipe()
		go func() {
			defer backend.Close()
			r := bufio.NewReader(backend)
			if _, err := http.ReadRequest(r); err != nil {
				return
			}
			io.WriteString(backend, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
			io.Copy(io.Discard, r)
		}()
		return verifiedFoxgloveLink{client}, nil
	}
	address := g.fox.listen.Addr().String()
	c, response, reader := foxgloveRequest(t, address, address, "file://")
	if response.StatusCode != 101 {
		t.Fatal(response.Status)
	}
	c.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, err := reader.ReadByte(); err == nil {
		t.Fatal("Expired Foxglove token left its socket open")
	} else if timeout, ok := err.(net.Error); ok && timeout.Timeout() {
		t.Fatal("Socket did not close at token expiry")
	}
	awaitAuth(t, func() bool { return g.fox.status()["connections"] == 0 })
	if g.auth.status().State != "signed_in" {
		t.Fatal("Service expiry ended the shared account login")
	}
	if _, err := g.auth.credentialFor(context.Background(), "unrelated-service"); err == nil {
		t.Fatal("Arbitrary service scope was accepted")
	}
}

func TestFoxgloveLaunchUsesSelectedPortAndSavedLayout(t *testing.T) {
	g, _ := foxgloveFixture(t)
	g.cfg.foxLayout = "lay_demo-layout_123"
	for _, desktop := range []bool{true, false} {
		u, err := url.Parse(g.fox.launchURL(desktop))
		if err != nil {
			t.Fatal(err)
		}
		if desktop && (u.Scheme != "foxglove" || u.Host != "open") {
			t.Fatal(u)
		}
		if !desktop && (u.Scheme != "https" || u.Host != "app.foxglove.dev" || u.Path != "/~/view") {
			t.Fatal(u)
		}
		query := u.Query()
		if query.Get("ds") != "foxglove-websocket" || query.Get("ds.url") != "ws://"+g.fox.listen.Addr().String() || query.Get("layoutId") != g.cfg.foxLayout || len(query) != 3 {
			t.Fatal("Launch must include only the selected service address and layout", u)
		}
	}
	g.cfg.foxLayout = ""
	u, _ := url.Parse(g.fox.launchURL(true))
	if u.Query().Has("layoutId") {
		t.Fatal("An unconfigured customer must not inherit another account's layout")
	}
	g.cfg.foxLayout = "https://unrelated.example/layout.json"
	if err := g.startFoxglove("127.0.0.1:0"); err == nil {
		t.Fatal("Layout URL accepted as an ID")
	}
}

func TestFoxgloveOpensOnceAfterApproval(t *testing.T) {
	g, fixture := foxgloveFixture(t)
	g.cfg.foxLayout = "lay_arm"
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	opened := make(chan string, 2)
	done := make(chan error, 1)
	go func() {
		done <- g.fox.openAfterSignIn(ctx, func(address string) error { opened <- address; return nil })
	}()
	select {
	case <-opened:
		t.Fatal("Foxglove opened before approval")
	case <-time.After(30 * time.Millisecond):
	}
	signedIn(t, g.auth, fixture)
	select {
	case address := <-opened:
		if address != g.fox.launchURL(true) {
			t.Fatal(address)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Foxglove did not open after approval")
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if len(opened) != 0 {
		t.Fatal("Repeated window opening")
	}
}

func TestFoxglovePendingLaunchStopsWithClient(t *testing.T) {
	g, _ := foxgloveFixture(t)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	err := g.fox.openAfterSignIn(ctx, func(string) error { t.Fatal("Stopped launcher opened Foxglove"); return nil })
	if err != nil {
		t.Fatal(err)
	}
}
