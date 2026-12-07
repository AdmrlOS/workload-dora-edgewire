package main

import (
	"bytes"
	"embed"
	"net/http"
	"path/filepath"
	"time"
)

// The canonical editable frontend lives in ../www. Refresh these generated
// build inputs with go generate, or let prepare.py stage them for an isolated build.
//
//go:generate python3 sync_assets.py
//go:embed assets/*
var frontend embed.FS

func (g *gateway) asset(w http.ResponseWriter, r *http.Request, name string) {
	if g.cfg.www != "" {
		file := filepath.Join(g.cfg.www, name)
		if name == "foxglove-layout.json" {
			file = filepath.Join(g.cfg.www, "../foxglove/arm-observability.json")
		}
		http.ServeFile(w, r, file)
		return
	}
	data, err := frontend.ReadFile("assets/" + name)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	http.ServeContent(w, r, name, time.Time{}, bytes.NewReader(data))
}
