package main

// Foxglove uses a separate reliable EdgeWire stream, with a service-scoped
// credential obtained from the same in-memory Admiral account as teleoperation.
import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/AdmrlOS/edgewire"
)

type foxgloveProxy struct {
	g       *gateway
	server  *http.Server
	listen  net.Listener
	ctx     context.Context
	cancel  context.CancelFunc
	slots   chan struct{}
	dial    func(context.Context, string) (link, error)
	mu      sync.Mutex
	active  int
	route   map[string]any
	message string
}

var foxgloveLayoutID = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

func (g *gateway) startFoxglove(address string) error {
	if g.cfg.foxLayout != "" && !foxgloveLayoutID.MatchString(g.cfg.foxLayout) {
		return errors.New("Use a saved Foxglove layout ID, not a URL or layout file")
	}
	host, _, err := net.SplitHostPort(address)
	if err != nil || net.ParseIP(host) == nil || !net.ParseIP(host).IsLoopback() {
		return errors.New("Foxglove must listen on an explicit loopback IP")
	}
	listener, err := net.Listen("tcp", address)
	if errors.Is(err, syscall.EADDRINUSE) {
		listener, err = net.Listen("tcp", net.JoinHostPort(host, "0"))
	}
	if err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(context.Background())
	f := &foxgloveProxy{g: g, listen: listener, ctx: ctx, cancel: cancel, slots: make(chan struct{}, 4)}
	f.dial = f.open
	f.server = &http.Server{Handler: http.HandlerFunc(f.serve), ReadHeaderTimeout: 5 * time.Second, MaxHeaderBytes: 8192}
	g.fox = f
	go f.server.Serve(listener)
	return nil
}

// Both launch links use the reserved listener, including its replacement port.
// Foxglove accepts saved layout IDs; it does not import JSON from a deep link.
func (f *foxgloveProxy) launchURL(desktop bool) string {
	target := url.URL{Scheme: "https", Host: "app.foxglove.dev", Path: "/~/view"}
	if desktop {
		target = url.URL{Scheme: "foxglove", Host: "open"}
	}
	query := url.Values{"ds": {"foxglove-websocket"}, "ds.url": {"ws://" + f.listen.Addr().String()}}
	if f.g.cfg.foxLayout != "" {
		query.Set("layoutId", f.g.cfg.foxLayout)
	}
	target.RawQuery = query.Encode()
	return target.String()
}

// Open once per launcher, after approval. Reconnecting services never opens
// additional windows, and stopping a pending launcher must not open an app.
func (f *foxgloveProxy) openAfterSignIn(ctx context.Context, open func(string) error) error {
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()
	for {
		if ctx.Err() != nil || f.ctx.Err() != nil {
			return nil
		}
		if f.g.auth.status().State == "signed_in" {
			return open(f.launchURL(true))
		}
		select {
		case <-ctx.Done():
			return nil
		case <-f.ctx.Done():
			return nil
		case <-ticker.C:
		}
	}
}

func (f *foxgloveProxy) close() {
	f.cancel() // Also closes upgraded connections, which Server.Close does not own.
	f.server.Close()
}

func (f *foxgloveProxy) open(ctx context.Context, credential string) (link, error) {
	sdk := edgewire.NewClient(edgewire.ClientOptions{})
	conn, err := edgewire.Open(ctx, edgewire.Options{Client: sdk, OrgID: f.g.cfg.org,
		DeviceID: f.g.cfg.device, Service: "foxglove", Credential: credential,
		APIURL: f.g.cfg.api, Priority: edgewire.Low, PoolIdle: -1, Reliability: edgewire.Reliable})
	if err != nil {
		sdk.Close()
		return nil, err
	}
	if !conn.Identity().Verified {
		conn.Close()
		sdk.Close()
		return nil, errors.New("Foxglove device identity could not be verified")
	}
	return &nativeLink{Conn: conn, client: sdk}, nil
}

func (f *foxgloveProxy) status() map[string]any {
	signedIn := f.g.auth.status().State == "signed_in"
	f.mu.Lock()
	defer f.mu.Unlock()
	message := "Ready. Connect Foxglove to this address."
	if f.message != "" {
		message = f.message
	}
	if !signedIn {
		message = "Sign in with Admiral in the arm page to connect both services."
	}
	value := map[string]any{"available": true, "url": "ws://" + f.listen.Addr().String(),
		"device_id": f.g.cfg.device, "service": "foxglove", "connections": f.active,
		"authenticated": f.active > 0 && signedIn, "message": message,
		"desktop_url": f.launchURL(true), "web_url": f.launchURL(false), "layout_id": f.g.cfg.foxLayout}
	if f.active > 0 {
		for _, key := range []string{"path", "device_fingerprint", "transport_rtt_ms"} {
			value[key] = f.route[key]
		}
	}
	return value
}

func (f *foxgloveProxy) serve(w http.ResponseWriter, r *http.Request) {
	// A loopback bind alone does not prevent a hostile browser origin or DNS
	// rebinding. Only the actual listener host and Foxglove clients may upgrade.
	host, port, err := net.SplitHostPort(r.Host)
	_, ownPort, _ := net.SplitHostPort(f.listen.Addr().String())
	if err != nil || port != ownPort || (host != "localhost" && (net.ParseIP(host) == nil || !net.ParseIP(host).IsLoopback())) {
		http.Error(w, "Loopback host required", http.StatusForbidden)
		return
	}
	origin := r.Header.Get("Origin")
	if origin != "" && origin != "file://" && origin != "https://app.foxglove.dev" && origin != f.g.cfg.origin {
		http.Error(w, "Foxglove origin required", http.StatusForbidden)
		return
	}
	hasToken := func(header, wanted string) bool {
		for _, token := range strings.Split(header, ",") {
			if strings.EqualFold(strings.TrimSpace(token), wanted) {
				return true
			}
		}
		return false
	}
	protocol := r.Header.Get("Sec-WebSocket-Protocol")
	if r.Method != "GET" || r.URL.Path != "/" || r.URL.RawQuery != "" ||
		!strings.EqualFold(r.Header.Get("Upgrade"), "websocket") ||
		!hasToken(r.Header.Get("Connection"), "upgrade") ||
		(!hasToken(protocol, "foxglove.websocket.v1") && !hasToken(protocol, "foxglove.sdk.v1")) {
		http.Error(w, "Foxglove WebSocket connection required", http.StatusBadRequest)
		return
	}
	select {
	case f.slots <- struct{}{}:
		defer func() { <-f.slots }()
	default:
		http.Error(w, "Foxglove viewer limit reached", http.StatusServiceUnavailable)
		return
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	stopService := context.AfterFunc(f.ctx, cancel)
	defer stopService()
	opening := time.AfterFunc(30*time.Second, cancel)
	defer opening.Stop()
	credential, err := f.g.auth.credentialFor(ctx, "foxglove")
	if err != nil {
		http.Error(w, "Sign in with Admiral in the arm page to enable Foxglove.", http.StatusUnauthorized)
		return
	}
	defer credential.release()
	expiry := time.AfterFunc(time.Until(credential.ExpiresAt), cancel)
	defer expiry.Stop()
	accountEnded := context.AfterFunc(credential.account, cancel)
	defer accountEnded()
	conn, err := f.dial(ctx, credential.Token)
	opening.Stop()
	if err != nil {
		message := connectionFailure(err)
		log.Printf("EdgeWire Foxglove connection: %s", message)
		f.mu.Lock()
		f.message = message
		f.mu.Unlock()
		http.Error(w, message, http.StatusBadGateway)
		return
	}
	route := conn.route()
	if route["authenticated"] != true {
		conn.Close()
		http.Error(w, "Foxglove device identity could not be verified.", http.StatusBadGateway)
		return
	}
	f.mu.Lock()
	f.active++
	f.route, f.message = route, "Foxglove connected through Admiral EdgeWire."
	f.mu.Unlock()
	closeConn := sync.OnceFunc(func() {
		conn.Close()
		f.mu.Lock()
		f.active--
		if f.active == 0 {
			f.message = "Ready. Reconnect Foxglove to resume observations."
		}
		f.mu.Unlock()
	})
	defer closeConn()
	ended := context.AfterFunc(ctx, closeConn)
	defer ended()
	transport := &http.Transport{DisableKeepAlives: true, ResponseHeaderTimeout: 10 * time.Second,
		DialContext: func(context.Context, string, string) (net.Conn, error) { return conn, nil }}
	defer transport.CloseIdleConnections()
	proxy := &httputil.ReverseProxy{Transport: transport,
		Director: func(request *http.Request) {
			request.URL = &url.URL{Scheme: "http", Host: "foxglove-device", Path: "/"}
			request.Host = "foxglove-device"
			request.Header.Del("Authorization")
			request.Header.Del("Cookie")
			request.Header.Del("Proxy-Authorization")
		}, ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			http.Error(w, "Foxglove connection ended. Reconnect to obtain a fresh EdgeWire session.", http.StatusBadGateway)
		}}
	proxy.ServeHTTP(w, r.WithContext(ctx))
}

func (g *gateway) foxgloveStatus(w http.ResponseWriter, r *http.Request) {
	origin, _ := url.Parse(g.cfg.origin)
	if r.Method != "GET" || r.Host != origin.Host || (r.Header.Get("Origin") != "" && r.Header.Get("Origin") != g.cfg.origin) {
		http.Error(w, "Same-origin GET required", http.StatusForbidden)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	if g.fox == nil {
		json.NewEncoder(w).Encode(map[string]any{"available": false, "message": "Integrated Foxglove is available in the local client with Admiral sign-in."})
		return
	}
	json.NewEncoder(w).Encode(g.fox.status())
}
