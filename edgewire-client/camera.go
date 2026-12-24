package main

import (
	"context"
	"mime"
	"net/http"
	"net/url"
	"time"
)

const (
	sceneCameraPath = "/camera/scene.mjpg"
	wristCameraPath = "/camera/wrist.mjpg"
)

func (g *gateway) camera(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Cross-Origin-Resource-Policy", "same-origin")
	// Browsers normally omit Origin for a same-origin image or fetch GET.
	origin, err := url.Parse(g.cfg.origin)
	source, site := r.Header.Get("Origin"), r.Header.Get("Sec-Fetch-Site")
	if err != nil || r.Host != origin.Host || (source != "" && source != g.cfg.origin) ||
		(site != "" && site != "same-origin") || (site == "" && source == "") {
		http.Error(w, "Same-origin request required.", http.StatusForbidden)
		return
	}
	path := r.URL.EscapedPath()
	if r.Method != http.MethodGet || (path != sceneCameraPath && path != wristCameraPath) ||
		r.URL.RawQuery != "" || r.URL.ForceQuery || r.ContentLength != 0 {
		http.Error(w, "Camera GET required.", http.StatusBadRequest)
		return
	}
	if g.auth == nil {
		http.Error(w, "Use the local client with Admiral sign-in.", http.StatusUnauthorized)
		return
	}
	// Bound each feed independently so two wrists cannot displace a scene
	// viewer. Don't use the GEM request lock or a realtime control slot.
	viewers := &g.sceneViewers
	if path == wristCameraPath {
		viewers = &g.wristViewers
	}
	active := viewers.Add(1)
	defer viewers.Add(-1)
	if active > 2 {
		http.Error(w, "Camera viewer limit reached.", http.StatusTooManyRequests)
		return
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	timeout := time.AfterFunc(20*time.Second, cancel)
	defer timeout.Stop()
	grant, err := g.auth.credentialFor(ctx, "arm")
	if err != nil {
		http.Error(w, "Cannot obtain camera access. Check your Admiral sign-in.", http.StatusUnauthorized)
		return
	}
	defer func() { go grant.release() }()
	defer context.AfterFunc(grant.account, cancel)()
	defer time.AfterFunc(time.Until(grant.ExpiresAt), cancel).Stop()

	// Neither browser headers nor device cookies and errors cross the proxy.
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://gem"+path, nil)
	if err != nil || ctx.Err() != nil {
		http.Error(w, "Camera request expired.", http.StatusGatewayTimeout)
		return
	}
	req.Header.Set("Origin", "http://gem")
	resp, err := g.armRoundTrip(req, grant.Token)
	if err != nil {
		http.Error(w, connectionFailure(err), http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusNotFound, http.StatusServiceUnavailable:
		http.Error(w, http.StatusText(resp.StatusCode), resp.StatusCode)
		return
	}
	kind, params, err := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if resp.StatusCode != http.StatusOK || err != nil || kind != "multipart/x-mixed-replace" ||
		params["boundary"] != "frame" || resp.Header.Get("Content-Encoding") != "" {
		http.Error(w, "Invalid camera stream.", http.StatusBadGateway)
		return
	}

	// Forward immediately with fixed memory. Drop a stalled feed or slow
	// browser instead of accumulating a queue of old frames.
	w.Header().Set("Content-Type", "multipart/x-mixed-replace; boundary=frame")
	rc := http.NewResponseController(w)
	buf := make([]byte, 32<<10)
	for ctx.Err() == nil {
		timeout.Reset(5 * time.Second)
		n, readErr := resp.Body.Read(buf)
		if n > 0 && ctx.Err() == nil {
			rc.SetWriteDeadline(time.Now().Add(2 * time.Second))
			if _, err := w.Write(buf[:n]); err != nil || rc.Flush() != nil {
				return
			}
		}
		if readErr != nil {
			return
		}
	}
}
