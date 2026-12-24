#!/usr/bin/env python3
"""Bundle the canonical workload frontend in the gateway executable.

Use --check in CI; use --destination to stage a build without changing source.
"""
import argparse
from pathlib import Path

NAMES = ('index.html', 'app.js', 'recording.js', 'auth-ui.js', 'datagram-transport.js', 'arm-gl.js', 'gem.bin', 'gem-credits.txt', 'cameras.js', 'fulfilment.js', 'gem-policy.js', 'teleop.js', 'arm-motors.js', 'arm-encoders.js', 'gem-handoff.js', 'style.css', 'foxglove.html', 'foxglove-client.js', 'dora-logo.svg', 'admiral-logo-ink.svg', 'admiral-icon.svg', 'Archivo.woff2', 'IBMPlexMono-Regular.woff2', 'paper-tile.webp')

def sync(destination, check=False):
    root = Path(__file__).resolve().parent.parent
    sources = {name: root/'www'/name for name in NAMES}
    sources['foxglove-layout.json'] = root/'foxglove/arm-observability.json'
    stale = []
    for name, source in sources.items():
        target = destination/name
        if not target.exists() or target.read_bytes() != source.read_bytes():
            stale.append(name)
            if not check:
                destination.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
    if check and stale:
        raise SystemExit('Gateway assets need refreshing: '+', '.join(stale)+'; run python3 edgewire-client/sync_assets.py')
    return stale

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--destination', type=Path, default=Path(__file__).resolve().parent/'assets')
    args = parser.parse_args()
    sync(args.destination, args.check)
