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
	grant, err := g.auth.credentialFor(ctx, "arm")
	if err != nil {
		fail(http.StatusUnauthorized, "Cannot obtain arm access. Check your Admiral sign-in.")
		return
	}
	// Revocation can take a network round trip. Sign-out also drains issued
	// grants, and release is idempotent.
	defer func() { go grant.release() }()
	defer context.AfterFunc(grant.account, cancel)()
	defer time.AfterFunc(time.Until(grant.ExpiresAt), cancel).Stop()
	dial := g.gemDial
	if dial == nil {
		dial = g.openGEM
	}
	// A new request with a fixed destination leaves browser cookies, auth,
	// redirects and arbitrary headers outside the trusted device stream.
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://gem/api/gem", bytes.NewReader(payload))
	if err != nil || ctx.Err() != nil {
		fail(http.StatusGatewayTimeout, "GEM request expired.")
		return
	}
	req.Header.Set("Origin", "http://gem")
	req.Header.Set("Content-Type", "application/json")
	transport := &http.Transport{
		DialContext: func(context.Context, string, string) (net.Conn, error) {
			conn, err := dial(ctx, grant.Token)
			if err != nil {
				return nil, err
			}
			if conn.route()["authenticated"] != true {
				conn.Close()
				return nil, errors.New("GEM device identity could not be verified")
			}
			return conn, nil
		},
		DisableKeepAlives: true, DisableCompression: true, MaxResponseHeaderBytes: gemResponseHeaderLimit,
	}
	resp, err := transport.RoundTrip(req)
	if err != nil {
		if ctx.Err() != nil {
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
	w.WriteHeader(resp.StatusCode)
	w.Write(result)
}
