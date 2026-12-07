#!/usr/bin/env python3
"""Build in a fresh directory using a local public EdgeWire SDK checkout.

The SDK pins an Admiral QUIC fork. Copy its exact vendored source into the
isolated build; the separate quic-go checkout may be a different release.
The original SDK and this demo are never modified.
"""
import argparse, os, shutil, subprocess
from sync_assets import sync
from pathlib import Path
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--edgewire', required=True, type=Path)
p.add_argument('--out', required=True, type=Path)
a=p.parse_args();source=a.edgewire.resolve();out=a.out.resolve();bundle=Path(__file__).resolve().parent
if out.exists() or source==out or source in out.parents: raise SystemExit('Choose a new output directory outside the SDK.')
pinned=source/'vendor/github.com/AdmrlOS/quic-go'
if not (pinned/'config.go').is_file(): raise SystemExit('Use the EdgeWire SDK checkout with its pinned vendor directory.')
shutil.copytree(bundle,out/'gateway',ignore=shutil.ignore_patterns('__pycache__','edgewire-browser-gateway'))
sync(out/'gateway/assets')
shutil.copytree(source,out/'edgewire',ignore=shutil.ignore_patterns('.git','vendor'))
shutil.copytree(pinned,out/'quic-go-pinned')
(out/'quic-go-pinned/go.mod').write_text('module github.com/AdmrlOS/quic-go\n\ngo 1.27.2\n')
env=dict(os.environ,GOTOOLCHAIN='go1.27.2',GOFLAGS='-mod=mod')
def run(*args):subprocess.run(args,cwd=out/'gateway',env=env,check=True)
run('go','mod','edit','-replace=github.com/AdmrlOS/edgewire=../edgewire','-replace=github.com/AdmrlOS/quic-go=../quic-go-pinned')
run('go','mod','tidy')
run('go','build','-o',str(out/'edgewire-browser-gateway'),'.')
print('Gateway built (UI included):',out/'edgewire-browser-gateway')
