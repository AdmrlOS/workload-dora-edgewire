package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"
)

type plannerTransport func(*http.Request) (*http.Response, error)

func (fn plannerTransport) RoundTrip(req *http.Request) (*http.Response, error) { return fn(req) }

func TestPlanSkill(t *testing.T) {
	const origin = "http://127.0.0.1:18110"
	const task = `{"instruction":" Move the ball to the pad " }`
	const output = `{"type":"model_output","content":[{"type":"text","text":"\"ball_to_pad\""}]}`
	const accept = `{"status":"completed","steps":[{"type":"thought","signature":"secret"},` + output + `]}`
	g := &gateway{cfg: config{dev: true, origin: origin}}
	t.Setenv("GEM_GEMINI_API_KEY", "")
	t.Setenv("GEM_GEMINI_MODEL", "")
	model := "gemini-4-hydrogen"
	run := func(body string, change func(*http.Request), status, upstream int, reply, skill string) {
		t.Helper()
		r := httptest.NewRequest("POST", origin+"/api/plan", strings.NewReader(body))
		r.Header.Set("Origin", origin)
		r.Header.Set("Content-Type", "application/json; charset=UTF-8")
		r.Header.Set("Authorization", "Bearer private-session")
		if change != nil {
			change(r)
		}
		w := httptest.NewRecorder()
		calls := 0
		g.planSkillWith(w, r, plannerTransport(func(req *http.Request) (*http.Response, error) {
			calls++
			wantURL := "https://generativelanguage.googleapis.com/v1beta/interactions"
			if calls != 1 || upstream == 0 || req.Method != "POST" || req.URL.String() != wantURL ||
				req.Header.Get("Api-Revision") != "2026-05-20" || req.Header.Get("Content-Type") != "application/json" ||
				req.Header.Get("x-goog-api-key") != "mock-key" || req.Header.Get("Authorization") != "" {
				t.Fatal("unexpected outbound request")
			}
			data, err := io.ReadAll(req.Body)
			var got map[string]any
			want := map[string]any{
				"model": model, "store": false, "input": "Move the ball to the pad",
				"system_instruction": plannerPrompt,
				"response_format": map[string]any{
					"type": "text", "mime_type": "application/json",
					"schema": map[string]any{"type": "string", "enum": []any{"ball_to_pad", "decline"}},
				},
			}
			if err != nil || json.Unmarshal(data, &got) != nil || !reflect.DeepEqual(got, want) {
				t.Fatalf("invalid text request %s", data)
			}
			return &http.Response{StatusCode: upstream, Header: http.Header{"Location": {"https://example.org/"}}, Body: io.NopCloser(strings.NewReader(reply))}, nil
		}))
		var result map[string]string
		if (calls == 0) != (upstream == 0) || w.Code != status || json.Unmarshal(w.Body.Bytes(), &result) != nil ||
			strings.Contains(w.Body.String(), "mock-key") || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatalf("expected %d, got %d %s with %d requests", status, w.Code, w.Body, calls)
		}
		if status == 200 && (len(result) != 2 || result["skill"] != skill || result["model"] != model) ||
			status != 200 && (len(result) != 1 || result["error"] == "") {
			t.Fatalf("bad response %s", w.Body)
		}
	}
	run(task, nil, 503, 0, "", "")
	t.Setenv("GEM_GEMINI_API_KEY", "mock-key")
	g.cfg.dev = false
	run(task, nil, 403, 0, "", "")
	g.cfg.dev = true
	run(task, func(r *http.Request) { r.Method = "GET" }, 405, 0, "", "")
	run(task, func(r *http.Request) { r.Host = "example.org" }, 403, 0, "", "")
	run(task, func(r *http.Request) { r.Header.Set("Origin", "https://example.org") }, 403, 0, "", "")
	run(task, func(r *http.Request) { r.Header.Del("Content-Type") }, 415, 0, "", "")
	for _, bad := range []string{`{}`, `{"instruction":"   "}`, task + task, `{"instruction":"move","head":"xyz"}`,
		`{"instruction":"move","mode":"hardware"}`, `{"instruction":"move","mode":null}`,
		`{"instruction":"red","mode":"fulfilment","items":["red"]}`,
		`{"instruction":"data:image/jpeg;base64,Foo"}`, `{"instruction":"` + strings.Repeat("x", 513) + `"}`} {
		run(bad, nil, 400, 0, "", "")
	}
	t.Setenv("GEM_GEMINI_MODEL", "gemini-4-hydrogen/../../elsewhere?key=bad")
	run(task, nil, 503, 0, "", "")
	t.Setenv("GEM_GEMINI_MODEL", "")
	run(task, nil, 200, 200, accept, "ball_to_pad")
	t.Setenv("GEM_GEMINI_MODEL", "gemini-3.6-flash")
	model = "gemini-3.6-flash"
	run(task, nil, 200, 200, `{"status":"completed","steps":[`+strings.Replace(output, "ball_to_pad", "decline", 1)+`]}`, "decline")
	run(task, nil, 502, 307, "", "")
	run(task, nil, 502, 429, "mock-key", "")
	for _, bad := range []string{
		`{}`, accept + accept, accept + strings.Repeat(" ", 64<<10),
		strings.Replace(accept, "completed", "requires_action", 1),
		strings.Replace(accept, "thought", "function_call", 1),
		strings.Replace(accept, output, output+","+output, 1),
		strings.Replace(accept, `"type":"text"`, `"type":"image"`, 1),
		strings.Replace(accept, "ball_to_pad", "run_motor", 1),
	} {
		run(task, nil, 502, 200, bad, "")
	}
}

func TestPlanFulfilment(t *testing.T) {
	const origin = "http://127.0.0.1:18110"
	g := &gateway{cfg: config{dev: true, origin: origin}}
	t.Setenv("GEM_GEMINI_API_KEY", "mock-key")
	t.Setenv("GEM_GEMINI_MODEL", "")
	run := func(output, wantSkill string, wantItems []string) {
		t.Helper()
		r := httptest.NewRequest("POST", origin+"/api/plan",
			strings.NewReader(`{"instruction":"pack two red and one blue","mode":"fulfilment"}`))
		r.Header.Set("Origin", origin)
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		g.planSkillWith(w, r, plannerTransport(func(req *http.Request) (*http.Response, error) {
			if req.URL.String() != "https://generativelanguage.googleapis.com/v1beta/interactions" ||
				req.Header.Get("x-goog-api-key") != "mock-key" || req.Header.Get("Api-Revision") != "2026-05-20" {
				t.Fatal("unexpected outbound request")
			}
			var got, want map[string]any
			expected := `{"type":"object","required":["skill","items"],"additionalProperties":false,
				"properties":{"skill":{"type":"string","enum":["pack","decline"]},
				"items":{"type":"array","maxItems":4,"items":{"type":"string","enum":["red","blue","yellow","green"]}}}}`
			if json.Unmarshal([]byte(expected), &want) != nil || json.NewDecoder(req.Body).Decode(&got) != nil ||
				!reflect.DeepEqual(got, map[string]any{
					"model": "gemini-4-hydrogen", "input": "pack two red and one blue", "store": false,
					"system_instruction": packingPrompt,
					"response_format":    map[string]any{"type": "text", "mime_type": "application/json", "schema": want},
				}) {
				t.Fatal("expected only a text order and constrained packing schema")
			}
			value, _ := json.Marshal(output)
			body := `{"status":"completed","steps":[{"type":"model_output","content":[{"type":"text","text":` + string(value) + `}]}]}`
			return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
		}))
		if wantSkill == "" {
			if w.Code != 502 || !strings.Contains(w.Body.String(), `"error"`) {
				t.Fatalf("accepted invalid plan %s: %s", output, w.Body)
			}
			return
		}
		var got struct {
			Skill, Model string
			Items        []string
		}
		if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &got) != nil || got.Model != "gemini-4-hydrogen" ||
			got.Skill != wantSkill || !reflect.DeepEqual(got.Items, wantItems) {
			t.Fatalf("unexpected plan %d %s", w.Code, w.Body)
		}
	}
	run(`{"skill":"pack","items":["red","red","blue"]}`, "pack", []string{"red", "red", "blue"})
	run(`{"skill":"decline","items":[]}`, "decline", []string{})
	for _, bad := range []string{
		`"ball_to_pad"`, `{"skill":"decline"}`, `{"skill":"decline","items":null}`,
		`{"skill":"decline","items":["red"]}`, `{"skill":"pack","items":[]}`,
		`{"skill":"pack","items":["blue","red","blue","green","red"]}`,
		`{"skill":"pack","items":["green","green","green"]}`, `{"skill":"pack","items":["purple"]}`,
		`{"skill":"start","items":["blue"]}`, `{"skill":"pack","items":["blue"],"run":true}`,
		`{"skill":"pack","items":["red"]}{}`,
	} {
		run(bad, "", nil)
	}
}
