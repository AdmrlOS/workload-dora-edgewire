// Browser datagrams -> public EdgeWire SDK -> the workload's arm-realtime UDP service.
package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/AdmrlOS/edgewire"
	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/webtransport-go"
)

const maxPacket = 1000

type link interface {
	net.Conn
	route() map[string]any
}
type nativeLink struct {
	*edgewire.Conn
	client                            *edgewire.Client
	sessionID, pathPair               string
	sessionGeneration, pathGeneration uint64
}

func (l *nativeLink) Close() error { err := l.Conn.Close(); l.client.Close(); return err }
func (l *nativeLink) route() map[string]any {
	s, id := l.Stats(), l.Identity()
	// Publish change counters rather than session IDs or ICE candidate addresses.
	// Only the WebTransport route ticker calls this method for an arm connection.
	if id.Verified {
		if id.SID != l.sessionID {
			l.sessionID = id.SID
			l.sessionGeneration++
		}
		pair := s.Path.Kind.String() + "|" + s.Path.Local + "|" + s.Path.Remote
		if pair != l.pathPair {
			l.pathPair = pair
			l.pathGeneration++
		}
	}
	return map[string]any{"authenticated": id.Verified, "path": s.Path.Kind.String(),
		"transport_rtt_ms": float64(s.RTT) / float64(time.Millisecond), "device_fingerprint": id.Device.SHA256,
		"edgewire_session": l.sessionGeneration, "edgewire_path": l.pathGeneration,
		"edgewire_expired_unsent": s.DeadlineExpiredUnsent, "edgewire_unconfirmed": s.DeadlineUnconfirmed,
		"edgewire_dropped": s.DatagramsDropped}
}

type localLink struct{ net.Conn }

func (l *localLink) route() map[string]any {
	return map[string]any{"authenticated": false, "path": "Local UDP development fixture — no EdgeWire"}
}

type config struct {
	origin, wtURL, listen, httpListen, cert, key, www, org, device, service, api, devUDP string
	devCredential, foxListen, foxLayout                                                  string
	dev                                                                                  bool
	deadline                                                                             time.Duration
	certificate                                                                          tls.Certificate
	pin                                                                                  string
}
type ticket struct {
	conn              link
	ctx               context.Context
	cancel            context.CancelFunc
	expires           time.Time
	credentialCleanup func()
}
type gateway struct {
	cfg     config
	wt      *webtransport.Server
	mu      sync.Mutex
	tickets map[string]*ticket
	slots   chan struct{}
	dial    func(context.Context, string) (link, error)
	auth    *localAuth
	fox     *foxgloveProxy
	gemDial func(context.Context, string) (link, error)
	gemBusy atomic.Bool

	cameraMu     sync.Mutex
	cameras      map[string]*cameraRelay
	sceneViewers atomic.Int32
	wristViewers atomic.Int32
	motorSession atomic.Pointer[gemSession]
}

// Report only stable SDK error fields. Wrapped errors and reasons may contain
// remote response data, addresses or credentials and must never reach the UI.
func connectionFailure(err error) string {
	var detail *edgewire.Error
	if errors.As(err, &detail) {
		messages := map[string]string{
			"no_path":                 "No EdgeWire network path to the device. Check the network's UDP access and Admiral's signalling/relay configuration.",
			"auth_failed":             "EdgeWire could not verify the session or device. Check that the issuer trust file matches the Admiral backend.",
			"not_authenticated":       "Admiral rejected the connection token. Sign out and sign in again.",
			"not_authorised":          "This Admiral account cannot open the requested device service.",
			"not_entitled":            "EdgeWire is not enabled for this Admiral organisation.",
			"account_locked":          "Admiral has restricted this account. Check the organisation's account status.",
			"device_not_found":        "The device was not found in this Admiral organisation.",
			"device_unreachable":      "The Admiral device is offline or did not answer the session request.",
			"device_unsupported":      "The device software does not support this EdgeWire session.",
			"service_not_configured":  "The requested EdgeWire service is not configured on the workload.",
			"service_denied":          "The device denied access to the requested EdgeWire service.",
			"reliability_unsupported": "The workload service does not support the requested EdgeWire delivery mode.",
			"busy":                    "The device is busy. Close unused sessions and try again.",
			"limit_exceeded":          "The EdgeWire session limit was reached. Close unused sessions and try again.",
			"grant_expired":           "The EdgeWire session grant expired. Reconnect to request a fresh session.",
			"revoked":                 "Admiral revoked this EdgeWire session. Check device access before reconnecting.",
			"timeout":                 "The EdgeWire connection timed out. Check the device and network, then reconnect.",
			"unavailable":             "The Admiral connection service is unavailable. Check the backend and network, then reconnect.",
			"internal":                "EdgeWire could not complete the connection. Check the Admiral backend and device logs.",
		}
		if message, ok := messages[detail.Kind]; ok {
			// A missing service is rejected before the device is contacted (404).
			// A device can refuse a configured service during a workload restart (409).
			if detail.Kind == "service_not_configured" && detail.Code == http.StatusConflict {
				message = "The device could not open the EdgeWire service. Check workload health and recent restarts in Admiral."
			}
			if detail.Kind == "no_path" && detail.RelayNotEntitled {
				message = "No direct EdgeWire network path to the device, and this session does not permit relay. Check the organisation's relay entitlement and network configuration."
			}
			if detail.Code > 0 && detail.Code <= 999 {
				return fmt.Sprintf("%s [%s, code %d]", message, detail.Kind, detail.Code)
			}
			return fmt.Sprintf("%s [%s]", message, detail.Kind)
		}
	}
	if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) {
		return "EdgeWire connection timed out or was cancelled. Reconnect to try again."
	}
	return "EdgeWire could not establish a verified device connection. Check the device and network, then reconnect."
}

func (g *gateway) open(ctx context.Context, credential string) (link, error) {
	if g.cfg.devUDP != "" {
		conn, err := (&net.Dialer{}).DialContext(ctx, "udp", g.cfg.devUDP)
		if err != nil {
			return nil, err
		}
		return &localLink{conn}, nil
	}
	sdk := edgewire.NewClient(edgewire.ClientOptions{})
	conn, err := edgewire.Open(ctx, edgewire.Options{
		Client: sdk, OrgID: g.cfg.org, DeviceID: g.cfg.device, Service: g.cfg.service, Credential: credential,
		APIURL: g.cfg.api, Priority: edgewire.High, PoolIdle: -1,
		Reliability: edgewire.Deadline(g.cfg.deadline, edgewire.WithDeadlineTransport(edgewire.DeadlineDatagram)),
	})
	if err != nil {
		sdk.Close()
		return nil, err
	}
	if !conn.Identity().Verified || conn.MaxMessageSize() < maxPacket {
		conn.Close()
		sdk.Close()
		return nil, errors.New("device identity or datagram capacity unavailable")
	}
	return &nativeLink{Conn: conn, client: sdk}, nil
}

func (g *gateway) setup(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "POST required", 405)
		return
	}
	if r.Header.Get("Origin") != g.cfg.origin {
		http.Error(w, "Same origin required", 403)
		return
	}
	var body struct {
		Credential string `json:"credential"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8192)).Decode(&body); err != nil {
		http.Error(w, "Invalid request", 400)
		return
	}
	if g.cfg.dev && body.Credential == "" {
		body.Credential = g.cfg.devCredential
	}
	managed := g.cfg.dev && body.Credential == "" && g.auth != nil
	if !managed && g.cfg.devUDP == "" && (!strings.HasPrefix(body.Credential, "admrl_ew_") || len(body.Credential) > 4096) {
		http.Error(w, "Provide a scoped Admiral EdgeWire token", 401)
		return
	}
	select {
	case g.slots <- struct{}{}:
	default:
		http.Error(w, "Demo session limit reached", 503)
		return
	}
	// A slot remains occupied from authentication through ticket expiry or session close.
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Minute)
	opening := time.AfterFunc(15*time.Second, cancel)
	aborted := context.AfterFunc(r.Context(), cancel)
	credentialCleanup := func() {}
	if managed {
		credential, err := g.auth.credential(ctx)
		if err != nil {
			opening.Stop()
			aborted()
			cancel()
			<-g.slots
			status := http.StatusBadGateway
			if errors.Is(err, errSignIn) {
				status = http.StatusUnauthorized
			}
			var refusal *authAPIError
			if errors.As(err, &refusal) && refusal.status == http.StatusForbidden {
				status = http.StatusForbidden
			}
			http.Error(w, err.Error(), status)
			return
		}
		body.Credential = credential.Token
		expiry := time.AfterFunc(time.Until(credential.ExpiresAt), cancel)
		accountEnded := context.AfterFunc(credential.account, cancel)
		credentialCleanup = sync.OnceFunc(func() { expiry.Stop(); accountEnded(); credential.release() })
	}
	conn, err := g.dial(ctx, body.Credential)
	opening.Stop()
	aborted()
	if err != nil || ctx.Err() != nil {
		if conn != nil {
			conn.Close()
		}
		cancel()
		credentialCleanup()
		<-g.slots
		if err == nil {
			err = ctx.Err()
		}
		message := connectionFailure(err)
		log.Printf("EdgeWire UDP service %q: %s", g.cfg.service, message)
		status := http.StatusBadGateway
		var detail *edgewire.Error
		switch {
		case errors.Is(err, edgewire.ErrNotAuthenticated):
			status = http.StatusUnauthorized
		case errors.Is(err, edgewire.ErrNotAuthorised), errors.Is(err, edgewire.ErrNotEntitled),
			errors.Is(err, edgewire.ErrAccountLocked), errors.Is(err, edgewire.ErrAuthFailed),
			errors.Is(err, edgewire.ErrRevoked), errors.Is(err, edgewire.ErrServiceDenied):
			status = http.StatusForbidden
		case errors.As(err, &detail) && detail.Code == http.StatusConflict &&
			(errors.Is(err, edgewire.ErrServiceNotFound) || errors.Is(err, edgewire.ErrInternal)):
			status = http.StatusServiceUnavailable
		case errors.Is(err, edgewire.ErrInvalidArgument), errors.Is(err, edgewire.ErrDeviceNotFound),
			errors.Is(err, edgewire.ErrServiceNotFound), errors.Is(err, edgewire.ErrDeviceUnsupported),
			errors.Is(err, edgewire.ErrReliabilityUnsupported):
			status = http.StatusUnprocessableEntity
		}
		http.Error(w, message, status)
		return
	}
	var nonce [32]byte
	if _, err = rand.Read(nonce[:]); err != nil {
		conn.Close()
		cancel()
		credentialCleanup()
		<-g.slots
		http.Error(w, "Session unavailable", 500)
		return
	}
	token := hex.EncodeToString(nonce[:])
	t := &ticket{conn: conn, ctx: ctx, cancel: cancel, expires: time.Now().Add(15 * time.Second), credentialCleanup: credentialCleanup}
	g.mu.Lock()
	g.tickets[token] = t
	g.mu.Unlock()
	time.AfterFunc(15*time.Second, func() {
		g.mu.Lock()
		pending, ok := g.tickets[token]
		if ok {
			delete(g.tickets, token)
		}
		g.mu.Unlock()
		if ok {
			pending.cancel()
			pending.conn.Close()
			if pending.credentialCleanup != nil {
				pending.credentialCleanup()
			}
			<-g.slots
		}
	})
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]any{"url": g.cfg.wtURL + "?ticket=" + token, "max_datagram_size": maxPacket})
}

func (g *gateway) upgrade(w http.ResponseWriter, r *http.Request) {
	if r.Header.Get("Origin") != g.cfg.origin {
		http.Error(w, "Same origin required", 403)
		return
	}
	token := r.URL.Query().Get("ticket")
	g.mu.Lock()
	t, ok := g.tickets[token]
	if ok {
		delete(g.tickets, token)
	}
	g.mu.Unlock()
	if !ok {
		http.Error(w, "Session ticket expired or already used", 401)
		return
	}
	defer func() {
		t.cancel()
		t.conn.Close()
		if t.credentialCleanup != nil {
			t.credentialCleanup()
		}
		<-g.slots
	}()
	if time.Now().After(t.expires) || t.ctx.Err() != nil {
		http.Error(w, "Session ticket expired", 401)
		return
	}
	s, err := g.wt.Upgrade(w, r)
	if err != nil {
		return
	}
	defer s.CloseWithError(0, "Session ended; device watchdog holds motion")
	g.pump(t, s)
}

type queued struct {
	data []byte
	at   time.Time
}

// At most one unsent browser message: congestion cannot create a command backlog.
func replace(q chan queued, p queued) bool {
	select {
	case q <- p:
		return false
	default:
	}
	select {
	case <-q:
	default:
	}
	select {
	case q <- p:
	default:
	}
	return true
}

func (g *gateway) pump(t *ticket, s *webtransport.Session) {
	ctx, cancel := context.WithCancel(t.ctx)
	defer cancel()
	var wg sync.WaitGroup
	fail := func() { cancel(); t.conn.Close() }
	defer func() { fail(); wg.Wait() }()
	var dropped, tx, rx atomic.Uint64
	var lastRx atomic.Int64
	var forwardNS atomic.Int64
	q := make(chan queued, 1)
	// Do not use streams for commands or telemetry. Both legs preserve message boundaries.
	wg.Add(1)
	go func() {
		defer wg.Done()
		defer fail()
		window, count := time.Now(), 0
		for {
			p, err := s.ReceiveDatagram(ctx)
			if err != nil {
				return
			}
			if time.Since(window) >= time.Second {
				window, count = time.Now(), 0
			}
			count++
			if count > 500 || len(p) == 0 || len(p) > maxPacket {
				dropped.Add(1)
				continue
			}
			if replace(q, queued{append([]byte(nil), p...), time.Now()}) {
				dropped.Add(1)
			}
		}
	}()
	wg.Add(1)
	go func() {
		defer wg.Done()
		defer fail()
		for {
			select {
			case <-ctx.Done():
				return
			case p := <-q:
				if time.Since(p.at) > g.cfg.deadline {
					dropped.Add(1)
					continue
				}
				t.conn.SetWriteDeadline(time.Now().Add(g.cfg.deadline))
				if _, err := t.conn.Write(p.data); err != nil {
					// A write can race the loss of a native flow. Let the SDK's
					// reader finish recovery or report a terminal failure.
					var networkError net.Error
					if errors.Is(err, edgewire.ErrClosed) || (errors.As(err, &networkError) && networkError.Timeout()) {
						dropped.Add(1)
						continue
					}
					return
				}
				tx.Add(1)
				forwardNS.Store(int64(time.Since(p.at)))
			}
		}
	}()
	wg.Add(1)
	go func() {
		defer wg.Done()
		defer fail()
		buf := make([]byte, maxPacket+1)
		for {
			n, err := t.conn.Read(buf)
			if err != nil {
				return
			}
			if n == 0 || n > maxPacket {
				dropped.Add(1)
				continue
			}
			// Route evidence is gateway-owned. A workload packet cannot impersonate it.
			var envelope struct {
				Type string `json:"type"`
			}
			if json.Unmarshal(buf[:n], &envelope) == nil && envelope.Type == "route" {
				dropped.Add(1)
				continue
			}
			lastRx.Store(time.Now().UnixNano())
			rx.Add(1)
			if err = s.SendDatagram(buf[:n]); err != nil {
				dropped.Add(1)
			}
		}
	}()
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-s.Context().Done():
			return
		case <-ticker.C:
			route := t.conn.route()
			route["type"] = "route"
			route["mode"] = "webtransport-edgewire"
			route["device_id"] = g.cfg.device
			route["service"] = g.cfg.service
			route["forward_running"] = lastRx.Load() != 0 && time.Since(time.Unix(0, lastRx.Load())) < time.Second
			route["transport_rtt_age_ms"] = float64(time.Since(time.Unix(0, lastRx.Load()))) / float64(time.Millisecond)
			route["gateway_forward_ms"] = float64(forwardNS.Load()) / float64(time.Millisecond)
			route["gateway_dropped"] = dropped.Load()
			route["gateway_tx"] = tx.Load()
			route["gateway_rx"] = rx.Load()
			route["message"] = "Browser QUIC datagrams → gateway → device over EdgeWire. SDK RTT covers gateway ↔ device."
			if g.cfg.devUDP != "" {
				route["mode"] = "development-udp"
				route["message"] = "Development test: WebTransport → local UDP. No native EdgeWire connection."
			}
			data, _ := json.Marshal(route)
			if err := s.SendDatagram(data); err != nil {
				dropped.Add(1)
			}
		}
	}
}

func (g *gateway) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/session", g.setup)
	mux.HandleFunc("/api/gem", g.gem)
	mux.HandleFunc(sceneCameraPath, g.camera)
	mux.HandleFunc(wristCameraPath, g.camera)
	mux.HandleFunc("/api/plan", g.planSkill)
	mux.HandleFunc("/wt", g.upgrade)
	mux.HandleFunc("/viewer/foxglove", g.foxgloveStatus)
	for _, path := range []string{"/auth/status", "/auth/start", "/auth/logout"} {
		mux.HandleFunc(path, g.authHandler)
	}
	mux.HandleFunc("/viewer/transport", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		authMode := "token"
		if g.auth != nil {
			authMode = "local"
		} else if g.cfg.devCredential != "" {
			authMode = "configured"
		}
		json.NewEncoder(w).Encode(map[string]any{"mode": "webtransport", "url": g.cfg.wtURL, "certificate_hash": g.cfg.pin,
			"staging":   strings.TrimRight(g.cfg.api, "/") == "https://api-stg.admrl.co",
			"auth_mode": authMode, "development_udp": g.cfg.devUDP != "", "device_id": g.cfg.device, "service": g.cfg.service, "max_datagram_size": maxPacket})
	})
	// Explicit assets only: never serve certificates, source, credentials or directories.
	for path, name := range map[string]string{"/": "index.html", "/app.js": "app.js", "/recording.js": "recording.js", "/auth-ui.js": "auth-ui.js", "/datagram-transport.js": "datagram-transport.js",
		"/dora-logo.svg":        "dora-logo.svg",
		"/admiral-logo-ink.svg": "admiral-logo-ink.svg", "/admiral-icon.svg": "admiral-icon.svg", "/Archivo.woff2": "Archivo.woff2", "/IBMPlexMono-Regular.woff2": "IBMPlexMono-Regular.woff2", "/paper-tile.webp": "paper-tile.webp",
		"/fulfilment.js": "fulfilment.js", "/gem-policy.js": "gem-policy.js", "/teleop.js": "teleop.js", "/arm-motors.js": "arm-motors.js", "/arm-encoders.js": "arm-encoders.js", "/gem-handoff.js": "gem-handoff.js", "/cameras.js": "cameras.js", "/arm-gl.js": "arm-gl.js", "/gem.bin": "gem.bin", "/gem-credits.txt": "gem-credits.txt", "/style.css": "style.css", "/foxglove.html": "foxglove.html", "/foxglove-client.js": "foxglove-client.js"} {
		mux.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != path {
				http.NotFound(w, r)
				return
			}
			g.asset(w, r, name)
		})
	}
	mux.HandleFunc("/foxglove-layout.json", func(w http.ResponseWriter, r *http.Request) {
		g.asset(w, r, "foxglove-layout.json")
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		endpoint, _ := url.Parse(g.cfg.wtURL)
		w.Header().Set("Content-Security-Policy", "default-src 'self'; img-src 'self' http://127.0.0.1:* http://localhost:*; media-src 'self' blob:; connect-src 'self' "+endpoint.Scheme+"://"+endpoint.Host+"; object-src 'none'; frame-ancestors 'none'")
		mux.ServeHTTP(w, r)
	})
}

func devCertificate() (tls.Certificate, string, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		return tls.Certificate{}, "", err
	}
	now := time.Now()
	template := &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: "localhost"},
		NotBefore: now.Add(-time.Minute), NotAfter: now.Add(24 * time.Hour), DNSNames: []string{"localhost"},
		IPAddresses: []net.IP{net.ParseIP("127.0.0.1"), net.ParseIP("::1")},
		KeyUsage:    x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	raw, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	cert, err := tls.X509KeyPair(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: raw}))
	hash := sha256.Sum256(der)
	return cert, hex.EncodeToString(hash[:]), err
}

func main() {
	var c config
	var admrlCLI string
	flag.StringVar(&admrlCLI, "admrl", "", "Reuse the signed-in Admiral CLI at this path in local mode")
	var devTokenStdin, openPage, openFoxglove, manualToken bool
	flag.BoolVar(&openFoxglove, "open-foxglove", false, "Open Foxglove Desktop with the selected connection and saved layout after Admiral sign-in")
	flag.StringVar(&c.foxLayout, "foxglove-layout-id", os.Getenv("FOXGLOVE_LAYOUT_ID"), "Saved Foxglove layout ID accessible to the operator")
	flag.StringVar(&c.foxListen, "foxglove-listen", "127.0.0.1:18765", "Preferred loopback Foxglove listener; local sign-in mode only; selects a free port if busy; empty disables")
	flag.BoolVar(&manualToken, "manual-token", false, "Use a pasted scoped token instead of built-in sign-in in local mode")
	flag.BoolVar(&openPage, "open-browser", false, "Open the demo page once the server is listening")
	flag.BoolVar(&c.dev, "local", false, "Run the gateway and bundled UI on this computer with pinned loopback TLS")
	flag.BoolVar(&devTokenStdin, "dev-token-stdin", false, "Read a scoped token from stdin for loopback development; browser can submit an empty token")
	flag.BoolVar(&c.dev, "dev", false, "Loopback HTTP page and a pinned ephemeral WebTransport certificate")
	flag.StringVar(&c.listen, "listen", "127.0.0.1:18111", "WebTransport UDP listener; local mode selects a free port if busy; production also listens here on TCP/TLS")
	flag.StringVar(&c.httpListen, "dev-http", "127.0.0.1:18110", "Preferred loopback HTTP listener in local mode; selects a free port if busy")
	flag.StringVar(&c.origin, "origin", "http://127.0.0.1:18110", "Exact HTTPS page origin in production; derived from the listener in local mode")
	flag.StringVar(&c.wtURL, "transport-url", "https://127.0.0.1:18111/wt", "Public WebTransport URL in production; derived from the listener in local mode")
	flag.StringVar(&c.cert, "cert", "", "Trusted TLS certificate PEM file")
	flag.StringVar(&c.key, "key", "", "TLS private key PEM file")
	flag.StringVar(&c.www, "www", "", "Optional frontend directory override; default serves the embedded UI")
	flag.StringVar(&c.org, "org", os.Getenv("ADMRL_ORG"), "Admiral organisation ID")
	flag.StringVar(&c.device, "device", os.Getenv("DEVICE"), "Allowed device ID")
	flag.StringVar(&c.service, "service", "arm-realtime", "Allowed EdgeWire UDP service")
	flag.StringVar(&c.api, "api", "https://api.admrl.co", "Admiral API URL")
	flag.StringVar(&c.devUDP, "dev-udp", "", "Explicit loopback UDP fixture; skips EdgeWire, development only")
	flag.DurationVar(&c.deadline, "deadline", 20*time.Millisecond, "Native EdgeWire Deadline budget; not an end-to-end latency promise")
	flag.Parse()
	if c.deadline <= 0 || c.deadline > time.Second {
		log.Fatal("deadline must be >0 and <=1s")
	}
	loopback := func(addr string) bool {
		host, _, err := net.SplitHostPort(addr)
		ip := net.ParseIP(host)
		return err == nil && ip != nil && ip.IsLoopback()
	}
	if c.dev {
		if !loopback(c.listen) || !loopback(c.httpListen) {
			log.Fatal("Development listeners must use explicit loopback IPs")
		}
		c.certificate, c.pin = mustDevCertificate()
	} else {
		origin, err := url.Parse(c.origin)
		if err != nil || origin.Scheme != "https" || origin.Host == "" || origin.Path != "" {
			log.Fatal("Production requires an exact HTTPS origin")
		}
		c.certificate, err = tls.LoadX509KeyPair(c.cert, c.key)
		if err != nil {
			log.Fatal(err)
		}
	}
	if devTokenStdin {
		if !c.dev {
			log.Fatal("dev-token-stdin requires loopback development mode")
		}
		raw, err := io.ReadAll(io.LimitReader(os.Stdin, 4097))
		if err != nil || len(raw) > 4096 {
			log.Fatal("Cannot read development token")
		}
		c.devCredential = strings.TrimSpace(string(raw))
		if !strings.HasPrefix(c.devCredential, "admrl_ew_") {
			log.Fatal("Expected a scoped EdgeWire token on stdin")
		}
	}
	if c.devUDP != "" && (!c.dev || !loopback(c.devUDP)) {
		log.Fatal("UDP fixture requires development mode and an explicit loopback address")
	}
	if c.devUDP == "" && (c.org == "" || c.device == "") {
		log.Fatal("Set the Admiral organisation and device IDs")
	}
	endpoint, err := url.Parse(c.wtURL)
	if err != nil || endpoint.Scheme != "https" || endpoint.Host == "" || endpoint.Path != "/wt" || endpoint.RawQuery != "" {
		log.Fatal("transport-url must be https://HOST:PORT/wt")
	}
	// Reserve the sockets and resolve local URLs before constructing handlers
	// or opening the browser, so every connection uses the selected ports.
	tcp, udp, err := bindListeners(&c)
	if err != nil {
		log.Fatal(err)
	}
	defer tcp.Close()
	defer udp.Close()
	g := &gateway{cfg: c, tickets: make(map[string]*ticket), slots: make(chan struct{}, 8)}
	if c.dev && c.devUDP == "" && c.devCredential == "" && !manualToken {
		g.auth, err = newLocalAuth(c)
		if err != nil {
			log.Fatal(err)
		}
		if g.auth.useCLI(admrlCLI) {
			fmt.Println("Using your existing Admiral CLI sign-in.")
		}
	}
	if g.auth != nil && c.foxListen != "" {
		if err := g.startFoxglove(c.foxListen); err != nil {
			log.Fatal(err)
		}
		defer g.fox.close()
	}
	g.dial = g.open
	tlsConfig := &tls.Config{Certificates: []tls.Certificate{c.certificate}, MinVersion: tls.VersionTLS13}
	g.wt = &webtransport.Server{H3: &http3.Server{Addr: c.listen, TLSConfig: http3.ConfigureTLSConfig(tlsConfig.Clone()),
		QUICConfig: &quic.Config{EnableDatagrams: true, MaxIdleTimeout: 10 * time.Second, KeepAlivePeriod: 2 * time.Second}},
		CheckOrigin: func(r *http.Request) bool { return r.Header.Get("Origin") == c.origin }}
	handler := g.handler()
	g.wt.H3.Handler = handler
	server := &http.Server{Addr: c.listen, Handler: handler, TLSConfig: tlsConfig, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192}
	if c.dev {
		server.Addr = c.httpListen
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	errs := make(chan error, 2)
	go func() {
		if c.dev {
			errs <- server.Serve(tcp)
		} else {
			errs <- server.ServeTLS(tcp, "", "")
		}
	}()
	go func() { errs <- g.wt.Serve(udp) }()
	fmt.Printf("Browser demo: %s\nWebTransport: %s\n", c.origin, c.wtURL)
	if g.fox != nil {
		fmt.Printf("Foxglove: ws://%s (same Admiral sign-in)\n", g.fox.listen.Addr())
	}
	if openFoxglove && g.fox != nil {
		fmt.Println("Foxglove Desktop will open after Admiral sign-in.")
		go func() {
			if err := g.fox.openAfterSignIn(ctx, openBrowser); err != nil && ctx.Err() == nil {
				log.Print("Could not open Foxglove Desktop. Use Open Foxglove in the observability guide.")
			}
		}()
	}
	if c.devUDP != "" {
		fmt.Println("DEVELOPMENT UDP FIXTURE — EdgeWire is not connected")
	}
	if openPage {
		if err := openBrowser(c.origin); err != nil {
			log.Printf("Open %s in your browser", c.origin)
		}
	}
	select {
	case <-ctx.Done():
	case err := <-errs:
		if !errors.Is(err, http.ErrServerClosed) && err != nil {
			log.Print(err)
		}
	}
	server.Close()
	if g.auth != nil {
		cleanup, done := context.WithTimeout(context.Background(), 5*time.Second)
		g.auth.signOut(cleanup)
		done()
	}
	g.wt.Close()
	g.mu.Lock()
	for _, t := range g.tickets {
		t.cancel()
		t.conn.Close()
		if t.credentialCleanup != nil {
			t.credentialCleanup()
		}
	}
	g.tickets = map[string]*ticket{}
	g.mu.Unlock()
}
func mustDevCertificate() (tls.Certificate, string) {
	c, p, e := devCertificate()
	if e != nil {
		log.Fatal(e)
	}
	return c, p
}

// Used only by the optional user-facing launcher. Tests leave -open-browser off.
func openBrowser(address string) error {
	var command *exec.Cmd
	switch runtime.GOOS {
	case "darwin":
		// Chrome supports the certificate-pinned WebTransport connection on loopback.
		if strings.HasPrefix(address, "http://") {
			if err := exec.Command("open", "-a", "Google Chrome", address).Run(); err == nil {
				return nil
			}
		}
		command = exec.Command("open", address)
	case "windows":
		command = exec.Command("rundll32", "url.dll,FileProtocolHandler", address)
	default:
		command = exec.Command("xdg-open", address)
	}
	return command.Run()
}
