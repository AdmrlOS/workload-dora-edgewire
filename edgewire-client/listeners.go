package main

import (
	"errors"
	"fmt"
	"net"
	"syscall"
)

// Keep the chosen sockets open: probing and then reopening a free port would
// race another launcher. Only local mode may move away from a requested port.
func bindListeners(c *config) (net.Listener, net.PacketConn, error) {
	httpAddress := c.listen
	if c.dev {
		httpAddress = c.httpListen
	}
	tcp, err := net.Listen("tcp", httpAddress)
	if c.dev && errors.Is(err, syscall.EADDRINUSE) {
		host, _, _ := net.SplitHostPort(httpAddress)
		tcp, err = net.Listen("tcp", net.JoinHostPort(host, "0"))
	}
	if err != nil {
		return nil, nil, fmt.Errorf("open dashboard listener: %w", err)
	}
	udp, err := net.ListenPacket("udp", c.listen)
	if c.dev && errors.Is(err, syscall.EADDRINUSE) {
		host, _, _ := net.SplitHostPort(c.listen)
		udp, err = net.ListenPacket("udp", net.JoinHostPort(host, "0"))
	}
	if err != nil {
		tcp.Close()
		return nil, nil, fmt.Errorf("open WebTransport listener: %w", err)
	}
	if c.dev {
		c.httpListen = tcp.Addr().String()
		c.listen = udp.LocalAddr().String()
		// The browser, session origin check, ticket URL and CSP must all use
		// the listeners actually owned by this process.
		c.origin = "http://" + c.httpListen
		c.wtURL = "https://" + c.listen + "/wt"
	}
	return tcp, udp, nil
}
