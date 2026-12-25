package main

import (
	"bufio"
	"bytes"
	"context"
	"io"
	"mime"
	"net/http"
	"net/url"
	"strconv"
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
	// A relay belongs to one sign-in, independent of the request that first
	// opened it. A new account cannot inherit that account's image stream.
	g.auth.mu.Lock()
	account := g.auth.account
	expires := g.auth.login.ExpiresAt.Add(-30 * time.Second)
	if g.auth.cli != "" {
		expires = time.Time{}
	}
	g.auth.mu.Unlock()
	if account == nil || account.Err() != nil || (!expires.IsZero() && !time.Now().Before(expires)) {
		http.Error(w, "Cannot obtain camera access. Check your Admiral sign-in.", http.StatusUnauthorized)
		return
	}
	g.cameraMu.Lock()
	if g.cameras == nil {
		g.cameras = make(map[string]*cameraRelay)
	}
	feed := g.cameras[path]
	if feed == nil || feed.account != account || feed.ctx.Err() != nil {
		ctx, cancel := context.WithCancel(account)
		feed = &cameraRelay{account: account, ctx: ctx, cancel: cancel, viewers: make(map[chan cameraFrame]time.Time)}
		g.cameras[path] = feed
		go g.serveCamera(path, feed, expires)
	}
	frames := make(chan cameraFrame, 1)
	feed.viewers[frames] = time.Now()
	g.cameraMu.Unlock()
	defer func() {
		g.cameraMu.Lock()
		defer g.cameraMu.Unlock()
		delete(feed.viewers, frames)
		if len(feed.viewers) == 0 {
			feed.cancel()
			if g.cameras[path] == feed {
				delete(g.cameras, path)
			}
		}
	}()

	rc := http.NewResponseController(w)
	started := false
	for {
		select {
		case <-r.Context().Done():
			return
		case <-feed.ctx.Done():
			return
		case frame, ok := <-frames:
			if !ok {
				if !started && feed.status != 0 {
					http.Error(w, feed.message, feed.status)
				}
				return
			}
			if feed.ctx.Err() != nil || r.Context().Err() != nil {
				return
			}
			if !time.Now().Before(frame.deadline) {
				continue
			}
			w.Header().Set("Content-Type", "multipart/x-mixed-replace; boundary=frame")
			started = true
			rc.SetWriteDeadline(frame.deadline)
			if _, err := w.Write(frame.data); err != nil || rc.Flush() != nil {
				return
			}
		}
	}
}

type cameraFrame struct {
	data               []byte
	received, deadline time.Time
}

type cameraRelay struct {
	account, ctx context.Context
	cancel       context.CancelFunc
	viewers      map[chan cameraFrame]time.Time // protected by gateway.cameraMu
	status       int                            // read only after the viewer's channel closes
	message      string
}

func (g *gateway) serveCamera(path string, feed *cameraRelay, expires time.Time) {
	status, message := g.readCamera(path, feed, expires)
	g.cameraMu.Lock()
	defer g.cameraMu.Unlock()
	if g.cameras[path] == feed {
		delete(g.cameras, path)
	}
	feed.status, feed.message = status, message
	for viewer := range feed.viewers {
		close(viewer)
	}
}

func (g *gateway) readCamera(path string, feed *cameraRelay, expires time.Time) (int, string) {
	timeout := time.AfterFunc(20*time.Second, feed.cancel)
	defer timeout.Stop()
	grant, err := g.auth.credentialFor(feed.ctx, "arm")
	if err != nil {
		return http.StatusUnauthorized, "Cannot obtain camera access. Check your Admiral sign-in."
	}
	defer func() { go grant.release() }()
	if grant.account != feed.account || feed.ctx.Err() != nil {
		return http.StatusUnauthorized, "Camera request expired."
	}
	if expires.IsZero() || grant.ExpiresAt.Before(expires) {
		expires = grant.ExpiresAt
	}
	defer time.AfterFunc(time.Until(expires), feed.cancel).Stop()

	// Neither browser headers nor device cookies and errors cross the proxy.
	req, err := http.NewRequestWithContext(feed.ctx, http.MethodGet, "http://gem"+path, nil)
	if err != nil {
		return http.StatusGatewayTimeout, "Camera request expired."
	}
	req.Header.Set("Origin", "http://gem")
	resp, err := g.armRoundTrip(req, grant.Token)
	if err != nil {
		return http.StatusBadGateway, connectionFailure(err)
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusNotFound, http.StatusServiceUnavailable:
		return resp.StatusCode, http.StatusText(resp.StatusCode)
	}
	kind, params, err := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if resp.StatusCode != http.StatusOK || err != nil || kind != "multipart/x-mixed-replace" ||
		params["boundary"] != "frame" || resp.Header.Get("Content-Encoding") != "" {
		return http.StatusBadGateway, "Invalid camera stream."
	}

	reader := bufio.NewReaderSize(resp.Body, 256)
	for feed.ctx.Err() == nil {
		timeout.Reset(5 * time.Second)
		frame, err := readCameraFrame(reader)
		if len(frame.data) > 0 {
			g.publishCameraFrame(feed, frame, expires)
		}
		if err != nil {
			return http.StatusBadGateway, "Camera stream ended."
		}
	}
	return 0, ""
}

const cameraFrameLifetime = 500 * time.Millisecond

func (g *gateway) publishCameraFrame(feed *cameraRelay, frame cameraFrame, expires time.Time) {
	frame.deadline = frame.received.Add(cameraFrameLifetime)
	if expires.Before(frame.deadline) {
		frame.deadline = expires
	}
	g.cameraMu.Lock()
	defer g.cameraMu.Unlock()
	if feed.ctx.Err() != nil || !time.Now().Before(frame.deadline) {
		return
	}
	for viewer, joined := range feed.viewers {
		if joined.After(frame.received) {
			continue
		}
		// Each slot holds only the newest complete image. This is the sole
		// producer, so replacing an unread image never waits for the browser.
		select {
		case <-viewer:
		default:
		}
		viewer <- frame
	}
}

// Match the fixed multipart format emitted by camera_stream.py. Header and
// image limits also apply when a compromised peer omits the end delimiter.
func readCameraFrame(r *bufio.Reader) (cameraFrame, error) {
	const prefix = "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
	const suffix = "\r\n\r\n"
	var frame cameraFrame
	line, err := r.ReadSlice('\n')
	if err != nil || string(line) != "--frame\r\n" {
		return frame, io.ErrUnexpectedEOF
	}
	frame.received = time.Now()
	line, err = r.ReadSlice('\n')
	if err == io.EOF && len(line) == 0 {
		// A terminal boundary alone contains no image.
		frame.data = []byte("--frame\r\n")
		return frame, err
	}
	if err != nil || string(line) != "Content-Type: image/jpeg\r\n" {
		return frame, io.ErrUnexpectedEOF
	}
	line, err = r.ReadSlice('\n')
	if err != nil || !bytes.HasPrefix(line, []byte("Content-Length: ")) || !bytes.HasSuffix(line, []byte("\r\n")) {
		return frame, io.ErrUnexpectedEOF
	}
	size, err := strconv.Atoi(string(line[len("Content-Length: ") : len(line)-2]))
	if err != nil || size < 4 || size > 2<<20 {
		return frame, io.ErrUnexpectedEOF
	}
	line, err = r.ReadSlice('\n')
	if err != nil || string(line) != "\r\n" {
		return frame, io.ErrUnexpectedEOF
	}
	header := prefix + strconv.Itoa(size) + suffix
	data := make([]byte, len(header)+size+2)
	copy(data, header)
	if _, err = io.ReadFull(r, data[len(header):]); err != nil || !bytes.HasSuffix(data, []byte("\r\n")) {
		return frame, io.ErrUnexpectedEOF
	}
	frame.data = data
	return frame, nil
}
