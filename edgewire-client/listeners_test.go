package main

import (
	"errors"
	"net"
	"syscall"
	"testing"
)

func TestLocalListenersHandleIndependentPortConflicts(t *testing.T) {
	for _, conflict := range []string{"http", "webtransport", "both", "neither"} {
		t.Run(conflict, func(t *testing.T) {
			c := config{dev: true, httpListen: "127.0.0.1:0", listen: "127.0.0.1:0"}
			if conflict == "http" || conflict == "both" {
				occupied, err := net.Listen("tcp", c.httpListen)
				if err != nil {
					t.Fatal(err)
				}
				defer occupied.Close()
				c.httpListen = occupied.Addr().String()
			}
			if conflict == "webtransport" || conflict == "both" {
				occupied, err := net.ListenPacket("udp", c.listen)
				if err != nil {
					t.Fatal(err)
				}
				defer occupied.Close()
				c.listen = occupied.LocalAddr().String()
			}
			requested := c
			tcp, udp, err := bindListeners(&c)
			if err != nil {
				t.Fatal(err)
			}
			defer tcp.Close()
			defer udp.Close()
			if c.httpListen == requested.httpListen || c.listen == requested.listen {
				t.Fatal("listener did not resolve an available port")
			}
			if c.origin != "http://"+tcp.Addr().String() || c.wtURL != "https://"+udp.LocalAddr().String()+"/wt" {
				t.Fatal("browser URLs do not match bound listeners")
			}
		})
	}
}

func TestHostedListenersKeepFixedPorts(t *testing.T) {
	for _, protocol := range []string{"tcp", "udp"} {
		t.Run(protocol, func(t *testing.T) {
			c := config{origin: "https://arm.example.com", wtURL: "https://arm.example.com/wt"}
			if protocol == "tcp" {
				occupied, err := net.Listen("tcp", "127.0.0.1:0")
				if err != nil {
					t.Fatal(err)
				}
				defer occupied.Close()
				c.listen = occupied.Addr().String()
			} else {
				occupied, err := net.ListenPacket("udp", "127.0.0.1:0")
				if err != nil {
					t.Fatal(err)
				}
				defer occupied.Close()
				c.listen = occupied.LocalAddr().String()
			}
			tcp, udp, err := bindListeners(&c)
			if tcp != nil {
				tcp.Close()
			}
			if udp != nil {
				udp.Close()
			}
			if !errors.Is(err, syscall.EADDRINUSE) || tcp != nil || udp != nil {
				t.Fatalf("hosted gateway changed port instead of failing: %v", err)
			}
			if protocol == "udp" {
				// Failing the second bind must release the first socket.
				rebound, err := net.Listen("tcp", c.listen)
				if err != nil {
					t.Fatal("dashboard listener leaked after UDP bind failure:", err)
				}
				rebound.Close()
			}
		})
	}
}
