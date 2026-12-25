package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func cameraRequest() *http.Request {
	r := httptest.NewRequest(http.MethodGet, gemOrigin+sceneCameraPath, nil)
	r.Header.Set("Sec-Fetch-Site", "same-origin")
	r.Header.Set("Authorization", "Bearer browser-secret")
	r.Header.Set("Cookie", "browser-secret=true")
	return r
}

func cameraDevice(t *testing.T, g *gateway, path string, status int, contentType, body string) {
	t.Helper()
	g.gemDial = func(ctx context.Context, token string) (link, error) {
		if token != "admrl_ew_test-secret" {
			t.Error("Missing arm-scoped grant")
		}
		client, server := net.Pipe()
		go func() {
			defer server.Close()
			server.SetDeadline(time.Now().Add(2 * time.Second))
			r, err := http.ReadRequest(bufio.NewReader(server))
			if err != nil || r.Method != http.MethodGet || r.Host != "gem" || r.RequestURI != path ||
				r.Header.Get("Origin") != "http://gem" || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
				t.Error("Unsafe camera request", err)
				return
			}
			fmt.Fprintf(server, "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nSet-Cookie: device-secret\r\nLocation: /redirect\r\n\r\n", status, http.StatusText(status), contentType)
			io.WriteString(server, body)
		}()
		return verifiedFoxgloveLink{client}, nil
	}
}

func TestCameraForwardsStreamIndependentlyOfGEM(t *testing.T) {
	g := gemGateway(t)
	g.gemBusy.Store(true)
	const kind = "multipart/x-mixed-replace; boundary=frame"
	const frame = "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\n\xff\xd8\xff\xd9\r\n"
	cameraDevice(t, g, sceneCameraPath, 200, kind, frame+frame)
	resp := gemCall(g, cameraRequest())
	if resp.Code != 200 || !resp.Flushed || resp.Body.String() != frame+frame || resp.Header().Get("Content-Type") != kind ||
		resp.Header().Get("Set-Cookie") != "" || resp.Header().Get("Location") != "" || resp.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("Unexpected camera response", resp)
	}
	if !g.gemBusy.Load() || g.sceneViewers.Load() != 0 {
		t.Fatal("Camera leaked its viewer slot or touched the GEM lock")
	}
	awaitAuth(t, func() bool {
		_, err := os.Stat(g.auth.cli + ".released")
		return err == nil
	})
}

func TestCameraRoutesWristWithIndependentViewerLimit(t *testing.T) {
	g := gemGateway(t)
	g.sceneViewers.Store(2)
	cameraDevice(t, g, wristCameraPath, 200, "multipart/x-mixed-replace; boundary=frame", "--frame\r\n")
	r := cameraRequest()
	r.URL.Path = wristCameraPath
	if resp := gemCall(g, r); resp.Code != 200 || !resp.Flushed || resp.Body.String() != "--frame\r\n" {
		t.Fatal("Wrist stream not forwarded", resp)
	}
	if g.sceneViewers.Load() != 2 || g.wristViewers.Load() != 0 {
		t.Fatal("Wrist stream used the wrong viewer slot")
	}
	g.wristViewers.Store(2)
	if gemCall(g, r).Code != 429 {
		t.Error("Wrist viewer limit ignored")
	}
}

func TestCameraRejectsUnsafeRequests(t *testing.T) {
	g := gemGateway(t)
	g.gemDial = func(context.Context, string) (link, error) {
		t.Error("Unexpected device connection")
		return nil, errors.New("secret")
	}
	for _, tc := range []struct {
		status int
		edit   func(*http.Request)
	}{
		{403, func(r *http.Request) { r.Host = "other.example" }},
		{403, func(r *http.Request) { r.Header.Set("Origin", "https://other.example") }},
		{403, func(r *http.Request) { r.Header.Set("Sec-Fetch-Site", "cross-site") }},
		{403, func(r *http.Request) { r.Header.Del("Sec-Fetch-Site") }},
		{400, func(r *http.Request) { r.Method = http.MethodPost }},
		{400, func(r *http.Request) { r.URL.RawQuery = "source=other" }},
	} {
		for _, path := range []string{sceneCameraPath, wristCameraPath} {
			r := cameraRequest()
			r.URL.Path = path
			tc.edit(r)
			if resp := gemCall(g, r); resp.Code != tc.status {
				t.Errorf("%s: expected %d, got %d", path, tc.status, resp.Code)
			}
		}
	}
	g.sceneViewers.Store(2)
	if gemCall(g, cameraRequest()).Code != 429 {
		t.Error("Viewer limit ignored")
	}
	g.sceneViewers.Store(0)
	g.auth.signOut(context.Background())
	if gemCall(g, cameraRequest()).Code != 401 {
		t.Error("Allowed signed-out viewer")
	}
}

func TestCameraPreservesAvailabilityAndRejectsBadStreams(t *testing.T) {
	for _, tc := range []struct {
		status int
		kind   string
		want   int
	}{
		{404, "text/plain", 404},
		{503, "text/plain", 503},
		{302, "text/plain", 502},
		{200, "text/html", 502},
		{200, "multipart/x-mixed-replace; boundary=bad", 502},
	} {
		g := gemGateway(t)
		cameraDevice(t, g, sceneCameraPath, tc.status, tc.kind, "device-secret")
		r := cameraRequest()
		r.Header.Del("Sec-Fetch-Site")
		r.Header.Set("Origin", gemOrigin)
		resp := gemCall(g, r)
		if resp.Code != tc.want || resp.Header().Get("Location") != "" || strings.Contains(resp.Body.String(), "secret") {
			t.Error("Unexpected camera error response", resp)
		}
	}
}

func TestCameraSignOutInterruptsStalledFeed(t *testing.T) {
	g := gemGateway(t)
	streaming := make(chan struct{})
	g.gemDial = func(ctx context.Context, token string) (link, error) {
		client, server := net.Pipe()
		go func() {
			defer server.Close()
			server.SetDeadline(time.Now().Add(3 * time.Second))
			if _, err := http.ReadRequest(bufio.NewReader(server)); err != nil {
				return
			}
			io.WriteString(server, "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n")
			io.WriteString(server, "--frame\r\n")
			close(streaming)
			<-ctx.Done()
		}()
		return verifiedFoxgloveLink{client}, nil
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		gemCall(g, cameraRequest())
	}()
	select {
	case <-streaming:
	case <-time.After(2 * time.Second):
		t.Fatal("Camera did not connect")
	}
	g.auth.signOut(context.Background())
	select {
	case <-done:
		if g.sceneViewers.Load() != 0 {
			t.Fatal("Sign-out leaked the camera slot")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Camera still open after sign-out")
	}
}

type cameraSink struct {
	*httptest.ResponseRecorder
	frames chan string
}

func (w cameraSink) Write(buf []byte) (int, error) {
	w.frames <- string(buf)
	return len(buf), nil
}

func TestCameraViewersShareOneAuthenticatedFeed(t *testing.T) {
	for _, finish := range []string{"last viewer", "sign out"} {
		t.Run(finish, func(t *testing.T) {
			g := gemGateway(t)
			released := g.auth.cli + ".released"
			var dials atomic.Int32
			client, server := net.Pipe()
			defer server.Close()
			closed := make(chan struct{})
			g.gemDial = func(ctx context.Context, token string) (link, error) {
				if dials.Add(1) != 1 || token != "admrl_ew_test-secret" {
					return nil, errors.New("unexpected camera dial")
				}
				context.AfterFunc(ctx, func() { close(closed) })
				return verifiedFoxgloveLink{client}, nil
			}
			open := func() (chan string, context.CancelFunc, chan struct{}) {
				ctx, cancel := context.WithCancel(context.Background())
				t.Cleanup(cancel)
				w := cameraSink{httptest.NewRecorder(), make(chan string, 8)}
				done := make(chan struct{})
				go func() { defer close(done); g.camera(w, cameraRequest().WithContext(ctx)) }()
				return w.frames, cancel, done
			}
			frame := func(name string) string {
				return fmt.Sprintf("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 5\r\n\r\n\xff\xd8%s\xff\xd9\r\n", name)
			}
			expect := func(frames chan string, name string) {
				t.Helper()
				select {
				case got := <-frames:
					if got != frame(name) {
						t.Fatalf("stale or partial frame: %q", got)
					}
				case <-time.After(2 * time.Second):
					t.Fatal("frame not delivered")
				}
			}
			wait := func(done chan struct{}) {
				t.Helper()
				select {
				case <-done:
				case <-time.After(2 * time.Second):
					t.Fatal("camera stream did not close")
				}
			}
			first, cancelFirst, firstDone := open()
			server.SetDeadline(time.Now().Add(4 * time.Second))
			if _, err := http.ReadRequest(bufio.NewReader(server)); err != nil {
				t.Fatal(err)
			}
			io.WriteString(server, "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n"+frame("A"))
			expect(first, "A")
			second, cancelSecond, secondDone := open()
			awaitAuth(t, func() bool {
				g.cameraMu.Lock()
				defer g.cameraMu.Unlock()
				f := g.cameras[sceneCameraPath]
				return f != nil && len(f.viewers) == 2
			})
			if gemCall(g, cameraRequest()).Code != 429 {
				t.Fatal("third viewer accepted")
			}
			io.WriteString(server, frame("B"))
			expect(first, "B")
			expect(second, "B")
			if finish == "last viewer" {
				cancelFirst()
				wait(firstDone)
				io.WriteString(server, frame("C"))
				expect(second, "C")
				cancelSecond()
			} else {
				g.auth.signOut(context.Background())
			}
			wait(firstDone)
			wait(secondDone)
			wait(closed)
			if dials.Load() != 1 || g.sceneViewers.Load() != 0 {
				t.Fatal("unexpected upstream or viewer count")
			}
			awaitAuth(t, func() bool {
				data, err := os.ReadFile(released)
				return err == nil && string(data) == "released\n"
			})
		})
	}
}

func TestCameraFrameBounds(t *testing.T) {
	const prefix = "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
	for _, part := range []string{"-1", "0", "2097153", "1" + strings.Repeat("0", 300), "9\r\n\r\nshort", "4\r\n\r\n1234xx"} {
		frame, err := readCameraFrame(bufio.NewReaderSize(strings.NewReader(prefix+part+"\r\n\r\n"), 256))
		if err == nil || frame.data != nil {
			t.Fatal("accepted malformed or partial frame", part)
		}
	}
}

func TestCameraOnlyDeliversNewestUnexpiredFrame(t *testing.T) {
	g := &gateway{}
	now := time.Now()
	frames := make(chan cameraFrame, 1)
	feed := &cameraRelay{ctx: context.Background(), viewers: map[chan cameraFrame]time.Time{frames: now.Add(-time.Second)}}
	expires := now.Add(time.Minute)
	g.publishCameraFrame(feed, cameraFrame{data: []byte("old"), received: now.Add(-cameraFrameLifetime)}, expires)
	g.publishCameraFrame(feed, cameraFrame{data: []byte("expired grant"), received: now}, now.Add(-time.Second))
	if len(frames) != 0 {
		t.Fatal("queued an expired image")
	}
	for _, data := range []string{"first", "second", "latest"} {
		g.publishCameraFrame(feed, cameraFrame{data: []byte(data), received: now}, expires)
	}
	if len(frames) != 1 || string((<-frames).data) != "latest" {
		t.Fatal("slow viewer retained old images")
	}
}
