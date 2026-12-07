# Dora arm operator client

From the workload directory, run `make run`. The default target is the staging Orin Nano. The launcher opens a Chromium-compatible dashboard and Foxglove Desktop, reusing your staging Admiral CLI sign-in when available. Otherwise, sign in on the dashboard and Foxglove opens after approval. Keep the terminal open during the demo and press Ctrl+C to stop the client.

The browser uses WebTransport and the gateway opens native EdgeWire deadline datagrams to `arm-realtime`. Foxglove uses an independent reliable stream to `foxglove`. The Dora launcher's preferred loopback ports are 18150 (HTTP), 18151 (QUIC) and 18771 (Foxglove). The terminal prints the actual addresses if any ports are busy.

Install Go, Python 3, Chrome and Foxglove Desktop. Obtain the EdgeWire SDK checkout from Admiral and keep it alongside the workload with its pinned QUIC fork in the vendor directory. Provide the staging public issuer trust file at `~/.config/admrl-staging/edgewire-trust.json`. The build selects Go 1.27.2 and uses the standard Go caches. Use `make client` to build the viewer separately, or `make foxglove` for a standalone CLI forward. Use `local.mk` for optional machine settings such as your saved Foxglove layout. See the [workload guide](../README.md).
