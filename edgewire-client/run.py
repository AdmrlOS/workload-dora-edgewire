#!/usr/bin/env python3
"""Build when source changes, then start the local EdgeWire client.

Gateway flags follow --, for example: ./edgewire-client/run.py -- -org ID -device ID
The binary stays in the repository's ignored build directory. Go uses its usual caches.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from sync_assets import NAMES

BUNDLE = Path(__file__).resolve().parent
ROOT = BUNDLE.parent
SKIP = {'.git', 'vendor', '__pycache__', 'node_modules', 'build', 'dist'}


def go_inputs(root):
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(name for name in folders if name not in SKIP)
        for name in sorted(files):
            path = Path(directory) / name
            if path.suffix == '.go' or name in ('go.mod', 'go.sum'):
                yield path


def fingerprint(sdk):
    digest = hashlib.sha256()
    settings = [str(ROOT), str(sdk), platform.system(), platform.machine()]
    settings += [os.environ.get(key, '') for key in ('GOOS', 'GOARCH', 'CGO_ENABLED', 'GOEXPERIMENT')]
    digest.update(json.dumps(settings).encode())
    groups = [
        ('gateway', BUNDLE, list(go_inputs(BUNDLE)) + [BUNDLE / name for name in ('run.py', 'prepare.py', 'sync_assets.py')]),
        ('frontend', ROOT / 'www', [ROOT / 'www' / name for name in NAMES]),
        ('foxglove', ROOT / 'foxglove', [ROOT / 'foxglove/arm-observability.json']),
        ('sdk', sdk, go_inputs(sdk)),
        ('quic', sdk / 'vendor/github.com/AdmrlOS/quic-go', go_inputs(sdk / 'vendor/github.com/AdmrlOS/quic-go')),
    ]
    for label, base, files in groups:
        for path in sorted(files):
            digest.update((label + '/' + path.relative_to(base).as_posix() + '\0').encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edgewire', type=Path, default=ROOT.parent / 'edgewire', help='SDK checkout (default: sibling edgewire directory)')
    parser.add_argument('--cache-dir', type=Path, default=ROOT / 'build/edgewire-client')
    parser.add_argument('--rebuild', action='store_true', help='Force a build using the shared Go cache')
    parser.add_argument('--build-only', action='store_true', help='Prepare the cached binary without starting it')
    args, gateway_args = parser.parse_known_args()
    if gateway_args[:1] == ['--']:
        gateway_args = gateway_args[1:]
    sdk, cache = args.edgewire.resolve(), args.cache_dir.resolve()
    if not (sdk / 'vendor/github.com/AdmrlOS/quic-go/config.go').is_file():
        parser.error('Choose an EdgeWire SDK checkout with its pinned vendor directory using --edgewire PATH.')
    if any(cache == source or source in cache.parents for source in (sdk, BUNDLE)):
        parser.error('Keep the cache outside the SDK and edgewire-client source directories.')
    cache.mkdir(parents=True, exist_ok=True)
    marker = cache / '.admiral-arm-cache'
    if not marker.exists():
        if any(cache.iterdir()):
            parser.error('Choose an empty cache directory; this directory belongs to another build.')
        marker.write_text('Admiral arm client build cache\n')
    app = cache / 'app'
    binary, stamp = app / 'edgewire-browser-gateway', app / 'launcher-build.json'
    with (cache / '.build-lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        key = fingerprint(sdk)
        try:
            recorded = json.loads(stamp.read_text())
            fresh = recorded['source'] == key and os.access(binary, os.X_OK) and recorded['binary'] == hashlib.sha256(binary.read_bytes()).hexdigest()
        except (OSError, ValueError, KeyError):
            fresh = False
        if args.rebuild or not fresh:
            if app.exists() and not stamp.is_file():
                parser.error('Cached app is not managed by this launcher; choose another --cache-dir.')
            print('Building the client with the shared Go cache…', flush=True)
            with tempfile.TemporaryDirectory(prefix='stage-', dir=cache) as staging:
                staged = Path(staging) / 'app'
                subprocess.run([sys.executable, str(BUNDLE / 'prepare.py'), '--edgewire', str(sdk), '--out', str(staged)], check=True)
                (staged / stamp.name).write_text(json.dumps({'source': key, 'binary': hashlib.sha256((staged / binary.name).read_bytes()).hexdigest()}) + '\n')
                previous = Path(staging) / 'previous'
                if app.exists():
                    app.rename(previous)
                try:
                    staged.rename(app)
                except OSError:
                    if previous.exists():
                        previous.rename(app)
                    raise
        else:
            print('Source unchanged — starting the cached client.', flush=True)
    if args.build_only:
        print(binary, flush=True)
        return
    os.execv(str(binary), [str(binary), '-local', '-open-browser', '-open-foxglove', *gateway_args])


if __name__ == '__main__':
    main()
