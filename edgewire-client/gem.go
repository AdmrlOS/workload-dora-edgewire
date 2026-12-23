package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net"
	"net/http"
	"net/url"
	"time"

	"github.com/AdmrlOS/edgewire"
)

const (
	gemRequestLimit        = 1 << 20
	gemResponseHeaderLimit = 32 << 10
	gemResponseLimit       = 1 << 20
	motorIdleTimeout       = 60 * time.Second
)

// The image pair goes over a dedicated reliable stream, leaving the deadline
// datagrams free for operator commands and driver feedback.
func (g *gateway) openGEM(ctx context.Context, token string) (link, error) {
	sdk := edgewire.NewClient(edgewire.ClientOptions{})
	conn, err := edgewire.Open(ctx, edgewire.Options{
		Client: sdk, OrgID: g.cfg.org, DeviceID: g.cfg.device, APIURL: g.cfg.api,
		Service: "arm", Credential: token, Reliability: edgewire.Reliable, Priority: edgewire.Low, PoolIdle: -1,
	})
	if err != nil {
		sdk.Close()
		return nil, err
	}
	return &nativeLink{Conn: conn, client: sdk}, nil
}

func (g *gateway) gem(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	fail := func(status int, message string) {
		w.WriteHeader(status)
		json.NewEncoder(w).Encode(map[string]string{"error": message})
	}
	origin, err := url.Parse(g.cfg.origin)
	if err != nil || r.Host != origin.Host || r.Header.Get("Origin") != g.cfg.origin {
		fail(http.StatusForbidden, "Same-origin request required.")
		return
	}
	if r.Method != http.MethodPost || r.URL.EscapedPath() != "/api/gem" || r.URL.RawQuery != "" || r.URL.ForceQuery {
		fail(http.StatusBadRequest, "POST /api/gem required.")
		return
	}
	if g.auth == nil {
		fail(http.StatusUnauthorized, "Use the local client with Admiral sign-in.")
		return
	}
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || mediaType != "application/json" || r.Header.Get("Content-Encoding") != "" {
		fail(http.StatusUnsupportedMediaType, "An uncompressed JSON request is required.")
		return
	}
	if !g.gemBusy.CompareAndSwap(false, true) {
		fail(http.StatusTooManyRequests, "Another GEM request is in progress.")
		return
	}
	defer g.gemBusy.Store(false)
	payload, err := io.ReadAll(http.MaxBytesReader(w, r.Body, gemRequestLimit))
	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		fail(http.StatusRequestEntityTooLarge, "GEM request exceeds 1 MiB.")
		return
	}
	if err != nil || !json.Valid(payload) {
		fail(http.StatusBadRequest, "Invalid GEM request.")
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), 60*time.Second)
	defer cancel()
	// Unlock and connect warm the same HTTP connection used by subsequent
	// motor commands. Opening a fresh EdgeWire link takes longer than the
	// device's feedback deadline. Neither a command nor its timestamp is changed.
	var op struct{ Op string }
	warm := json.Unmarshal(payload, &op) == nil && op.Op == "arm"
	session, err := g.gemAccess(ctx, warm)
	if err != nil {
		fail(http.StatusUnauthorized, "Cannot obtain arm access. Check your Admiral sign-in.")
		return
	}
	reuse := false
	defer func() {
		if reuse && ctx.Err() == nil {
			session.idle = time.AfterFunc(motorIdleTimeout, session.end)
		} else {
			session.end()
		}
	}()
	defer context.AfterFunc(session.ctx, cancel)()
	// A new request with a fixed destination leaves browser cookies, auth,
	// redirects and arbitrary headers outside the trusted device stream.
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://gem/api/gem", bytes.NewReader(payload))
	if err != nil || ctx.Err() != nil || session.ctx.Err() != nil {
		fail(http.StatusGatewayTimeout, "GEM request expired.")
		return
	}
	req.Header.Set("Origin", "http://gem")
	req.Header.Set("Content-Type", "application/json")
	// bytes.Reader normally enables an automatic resend when a reused
	// socket breaks on write. Never let a motor POST be rewound.
	req.GetBody = nil
	resp, err := session.transport.RoundTrip(req)
	if err != nil {
		if ctx.Err() != nil || session.ctx.Err() != nil {
			fail(http.StatusGatewayTimeout, "GEM request expired.")
		} else {
			fail(http.StatusBadGateway, connectionFailure(err))
		}
		return
	}
	defer resp.Body.Close()
	result, err := io.ReadAll(io.LimitReader(resp.Body, gemResponseLimit+1))
	if err != nil || len(result) > gemResponseLimit || !json.Valid(result) ||
		resp.StatusCode < 200 || (resp.StatusCode >= 300 && resp.StatusCode < 400) || resp.StatusCode >= 600 {
		fail(http.StatusBadGateway, "Invalid GEM device response.")
		return
	}
	reuse = warm && !resp.Close
	w.WriteHeader(resp.StatusCode)
	w.Write(result)
}

type gemSession struct {
	ctx       context.Context
	end       context.CancelFunc
	transport *http.Transport
	idle      *time.Timer // owned by the single gemBusy handler
}

func (g *gateway) gemAccess(ctx context.Context, warm bool) (*gemSession, error) {
	if warm {
		if s := g.motorSession.Load(); s != nil {
			if s.idle != nil && s.idle.Stop() && s.ctx.Err() == nil {
				return s, nil
			}
			s.end()
		}
	}
	grant, err := g.auth.credentialFor(ctx, "arm")
	if err != nil {
		return nil, err
	}
	// Match the sign-in validity check in credentialFor. A browser request's
	// lifetime is shorter than the authenticated device session.
	expires := grant.ExpiresAt
	g.auth.mu.Lock()
	if loginEnd := g.auth.login.ExpiresAt.Add(-30 * time.Second); g.auth.cli == "" && loginEnd.Before(expires) {
		expires = loginEnd
	}
	g.auth.mu.Unlock()
	lifetime, end := context.WithDeadline(grant.account, expires)
	s := &gemSession{ctx: lifetime, end: end, transport: g.armTransport(lifetime, grant.Token, warm)}
	if warm {
		g.motorSession.Store(s)
	}
	context.AfterFunc(lifetime, func() {
		g.motorSession.CompareAndSwap(s, nil)
		s.transport.CloseIdleConnections()
		grant.release() // also drained by sign-out, idempotent
	})
	return s, nil
}

// Cameras use separate connections, outside the GEM request lock.
func (g *gateway) armRoundTrip(req *http.Request, token string) (*http.Response, error) {
	return g.armTransport(req.Context(), token, false).RoundTrip(req)
}

func (g *gateway) armTransport(ctx context.Context, token string, warm bool) *http.Transport {
	dial := g.gemDial
	if dial == nil {
		dial = g.openGEM
	}
	return &http.Transport{
		DialContext: func(context.Context, string, string) (net.Conn, error) {
			conn, err := dial(ctx, token)
			if err != nil {
				return nil, err
			}
			if conn.route()["authenticated"] != true {
				conn.Close()
				return nil, errors.New("GEM device identity could not be verified")
			}
			return conn, nil
		},
		MaxConnsPerHost: 1, DisableKeepAlives: !warm, DisableCompression: true, MaxResponseHeaderBytes: gemResponseHeaderLimit,
	}
}
