package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/webtransport-go"
)

// Opt-in test against the actual Dora graph. It uses the explicitly labelled
// local UDP leg; it does not pretend this is native EdgeWire or a browser test.
func TestDoraLoopOverWebTransport(t *testing.T) {
	address := os.Getenv("DORA_TEST_UDP")
	credential := os.Getenv("DORA_TEST_EDGEWIRE_TOKEN")
	if address == "" && credential == "" {
		t.Skip("Set DORA_TEST_UDP for a local Dora test, or DORA_TEST_EDGEWIRE_TOKEN plus DEVICE and ADMRL_ORG for the remote simulated arm")
	}
	cert, _, err := devCertificate()
	if err != nil {
		t.Fatal(err)
	}
	listener, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	c := config{dev: true, origin: "http://localhost:18110", wtURL: "https://" + listener.LocalAddr().String() + "/wt", devUDP: address, deadline: 20 * time.Millisecond}
	if credential != "" {
		c.devUDP = ""
		c.device, c.org, c.service, c.api = os.Getenv("DEVICE"), os.Getenv("ADMRL_ORG"), "arm-realtime", "https://api.admrl.co"
		if api := os.Getenv("ADMRL_API"); api != "" {
			c.api = api
		}
		if c.device == "" || c.org == "" {
			t.Fatal("DEVICE and ADMRL_ORG are required")
		}
	}
	g := &gateway{cfg: c, tickets: map[string]*ticket{}, slots: make(chan struct{}, 8)}
	g.dial = g.open
	g.wt = &webtransport.Server{H3: &http3.Server{TLSConfig: http3.ConfigureTLSConfig(&tls.Config{Certificates: []tls.Certificate{cert}})}, CheckOrigin: func(r *http.Request) bool { return r.Header.Get("Origin") == c.origin }}
	g.wt.H3.Handler = g.handler()
	go g.wt.Serve(listener)
	defer g.wt.Close()
	body, _ := json.Marshal(map[string]string{"credential": credential})
	req := httptest.NewRequest("POST", "/session", strings.NewReader(string(body)))
	req.Header.Set("Origin", c.origin)
	w := httptest.NewRecorder()
	g.setup(w, req)
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	var grant struct {
		URL string `json:"url"`
	}
	json.Unmarshal(w.Body.Bytes(), &grant)
	roots := x509.NewCertPool()
	parsed, _ := x509.ParseCertificate(cert.Certificate[0])
	roots.AddCert(parsed)
	client := &webtransport.Transport{TLSClientConfig: &tls.Config{RootCAs: roots}}
	defer client.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	_, s, err := client.Dial(ctx, grant.URL, http.Header{"Origin": []string{c.origin}})
	if err != nil {
		t.Fatal(err)
	}
	defer s.CloseWithError(0, "")
	packet := 0
	session, token := "", ""
	lastSessionSequence := -1.0
	confirmedSimulator := false
	clientID := strings.Repeat("a", 32)
	send := func(v map[string]any) {
		packet++
		v["_client"] = clientID
		v["_packet"] = packet
		v["session_id"] = session
		b, _ := json.Marshal(v)
		if e := s.SendDatagram(b); e != nil {
			t.Fatal(e)
		}
	}
	fragments := map[int]map[int][]byte{}
	var route map[string]any
	var latestFeedback, scene map[string]any
	var home []any
	read := func(wait time.Duration) map[string]any {
		sub, done := context.WithTimeout(ctx, wait)
		defer done()
		for {
			p, e := s.ReceiveDatagram(sub)
			if e != nil {
				return nil
			}
			var v map[string]any
			if json.Unmarshal(p, &v) != nil {
				continue
			}
			if v["type"] == "fragment" {
				id, part, total := int(v["id"].(float64)), int(v["part"].(float64)), int(v["total"].(float64))
				if fragments[id] == nil {
					fragments[id] = map[int][]byte{}
				}
				fragments[id][part], _ = base64.StdEncoding.DecodeString(v["data"].(string))
				if len(fragments[id]) != total {
					continue
				}
				var all []byte
				for i := 0; i < total; i++ {
					all = append(all, fragments[id][i]...)
				}
				delete(fragments, id)
				if json.Unmarshal(all, &v) != nil {
					continue
				}
			}
			if v["type"] == "state" {
				state := v["state"].(map[string]any)
				arm := state["arm"].(map[string]any)
				if state["runtime"] != "dora" || arm["simulated"] != true {
					t.Fatal("Expected a Dora simulator")
				}
				scene = arm["scene"].(map[string]any)
				home = arm["home"].([]any)
				confirmedSimulator = true
			}
			if v["type"] == "feedback" {
				latestFeedback, _ = v["feedback"].(map[string]any)
			}
			if v["type"] == "route" {
				route = v
			}
			if v["type"] == "claimed" || v["type"] == "released" {
				if serial, ok := v["session_sequence"].(float64); ok && serial > lastSessionSequence {
					lastSessionSequence = serial
				}
			}
			if v["type"] == "state" || v["type"] == "session" {
				serial, present := v["session_sequence"].(float64)
				if !present || serial >= lastSessionSequence {
					session = v["session_id"].(string)
					token = v["freshness_token"].(string)
					lastSessionSequence = serial
				}
			}
			return v
		}
	}
	send(map[string]any{"type": "hello"})
	until := time.Now().Add(2 * time.Second)
	for !confirmedSimulator && time.Now().Before(until) {
		read(100 * time.Millisecond)
	}
	if !confirmedSimulator || session == "" {
		t.Fatal("no Dora simulator state")
	}
	send(map[string]any{"type": "claim"})
	claimed := false
	until = time.Now().Add(time.Second)
	for !claimed && time.Now().Before(until) {
		v := read(100 * time.Millisecond)
		claimed = v != nil && v["type"] == "claimed"
	}
	if !claimed {
		t.Fatal("no operator lease")
	}
	positions := append([]any(nil), home...)
	target := home[0].(float64) + .08
	positions[0] = target
	starts := map[int]time.Time{}
	var samples []float64
	feedbackCount := 0
	appliedPosition := false
	begin := time.Now()
	next := begin
	sequence := 0
	for time.Since(begin) < 5*time.Second {
		if !time.Now().Before(next) {
			sequence++
			starts[sequence] = time.Now()
			send(map[string]any{"type": "target", "sequence": sequence, "positions": positions, "enabled": true, "freshness_token": token})
			next = next.Add(20 * time.Millisecond)
		}
		v := read(time.Millisecond)
		if v == nil {
			continue
		}
		if v["type"] == "error" {
			t.Fatal(v["message"])
		}
		if v["type"] != "feedback" {
			continue
		}
		feedbackCount++
		feedback := v["feedback"].(map[string]any)
		if feedback["session_id"] != session {
			continue
		}
		seq := int(feedback["applied_sequence"].(float64))
		if start, ok := starts[seq]; ok {
			samples = append(samples, float64(time.Since(start))/float64(time.Millisecond))
			delete(starts, seq)
		}
		if feedback["positions"].([]any)[0].(float64) > target-.01 {
			appliedPosition = true
		}
	}
	sampleCommands := sequence
	// Opt-in full manipulation test over actual browser-compatible QUIC
	// datagrams and the Dora UDP bridge, rather than the HTTP viewer.
	if os.Getenv("DORA_PICK_PLACE") == "1" {
		phase := func(point []float64, gap float64) {
			limit, nextSend := time.Now().Add(8*time.Second), time.Now()
			for time.Now().Before(limit) {
				if !time.Now().Before(nextSend) && latestFeedback != nil {
					values := append([]any(nil), latestFeedback["positions"].([]any)...)
					values[len(values)-1] = gap
					sequence++
					v := map[string]any{"type": "target", "sequence": sequence, "positions": values, "enabled": true,
						"freshness_token": token, "cartesian": point != nil, "tool_pitch": 3.0}
					if point != nil {
						v["tool_target"] = point
					}
					send(v)
					nextSend = time.Now().Add(20 * time.Millisecond)
				}
				v := read(5 * time.Millisecond)
				if v == nil {
					continue
				}
				if v["type"] == "error" {
					t.Fatal(v["message"])
				}
				if v["type"] != "feedback" {
					continue
				}
				q := latestFeedback["positions"].([]any)
				gapError := q[len(q)-1].(float64) - gap
				distance := 0.0
				if point != nil {
					for i, value := range latestFeedback["tool"].([]any) {
						d := value.(float64) - point[i]
						distance += d * d
					}
				}
				if gapError*gapError < 0.0015*0.0015 && distance < 0.012*0.012 {
					return
				}
			}
			t.Fatal("QUIC pick-and-place target timed out", point, latestFeedback)
		}
		approach := scene["approach_height"].(float64)
		lift := scene["lift_height"].(float64)
		drop := scene["drop_zone"].([]any)
		phase(nil, .06)
		ball := latestFeedback["ball"].(map[string]any)["p"].([]any)
		x, y := ball[0].(float64), ball[1].(float64)
		phase([]float64{x, y, approach}, .06)
		phase([]float64{x, y, .026}, .06)
		phase(nil, .035)
		if latestFeedback["ball"].(map[string]any)["held"] != true {
			t.Fatal("ball not grasped over QUIC")
		}
		phase([]float64{x, y, lift}, .035)
		phase([]float64{drop[0].(float64), drop[1].(float64), lift}, .035)
		phase(nil, .06)
		limit := time.Now().Add(time.Second)
		for latestFeedback["ball"].(map[string]any)["placed"] != true && time.Now().Before(limit) {
			read(10 * time.Millisecond)
		}
		if latestFeedback["ball"].(map[string]any)["placed"] != true {
			t.Fatal("ball not placed over QUIC", latestFeedback)
		}
		// Leave the customer demo ready for another pickup after validation.
		phase([]float64{x, y, approach}, .06)
		sequence++
		send(map[string]any{"type": "target", "sequence": sequence, "positions": latestFeedback["positions"], "enabled": false, "reset_scene": true, "freshness_token": token})
		limit = time.Now().Add(time.Second)
		for latestFeedback["ball"].(map[string]any)["reset"] != float64(sequence) && time.Now().Before(limit) {
			read(10 * time.Millisecond)
		}
		if latestFeedback["ball"].(map[string]any)["reset"] != float64(sequence) {
			t.Fatal("scene reset was not acknowledged")
		}
		t.Log("QUIC pick-and-place: grasp, lift, transport, release and placement passed")
	}

	sequence++
	send(map[string]any{"type": "target", "sequence": sequence, "positions": positions, "enabled": false, "stop": true, "freshness_token": token})
	stopped := false
	until = time.Now().Add(time.Second)
	for !stopped && time.Now().Before(until) {
		v := read(20 * time.Millisecond)
		if v != nil && v["type"] == "feedback" {
			stopped = v["feedback"].(map[string]any)["stop_latched"] == true
		}
	}
	if !stopped {
		t.Fatal("software stop did not latch")
	}
	// Reset and release so the development viewer remains usable after the test.
	sequence++
	send(map[string]any{"type": "target", "sequence": sequence, "positions": positions, "enabled": false, "reset_stop": true, "freshness_token": token})
	for i := 0; i < 20; i++ {
		read(5 * time.Millisecond)
	}
	send(map[string]any{"type": "release"})
	if len(samples) < 200 || !appliedPosition {
		t.Fatalf("insufficient applied feedback: %d samples, moved=%v", len(samples), appliedPosition)
	}
	sort.Float64s(samples)
	report := map[string]any{"scope": "Local Go WebTransport client -> gateway -> UDP -> actual Dora graph; no EdgeWire/WAN/browser measurement",
		"commands": sampleCommands, "total_commands": sequence - 2, "pick_place": os.Getenv("DORA_PICK_PLACE") == "1", "matched": len(samples), "median_ms": samples[len(samples)/2], "p95_ms": samples[int(float64(len(samples))*.95)],
		"feedback_hz": float64(feedbackCount) / 5, "measured_motion": appliedPosition, "stop_latched": stopped}
	if credential != "" {
		if route == nil || route["authenticated"] != true {
			t.Fatal("native route identity was not verified")
		}
		report["route"] = route
		report["scope"] = "Go WebTransport client -> local gateway -> authenticated native EdgeWire -> Dora simulated arm; browser rendering excluded"
	}
	data, _ := json.MarshalIndent(report, "", "  ")
	fmt.Println(string(data))
	if path := os.Getenv("DORA_TEST_REPORT"); path != "" {
		if e := os.WriteFile(path, append(data, '\n'), 0644); e != nil {
			t.Fatal(e)
		}
	}
}
