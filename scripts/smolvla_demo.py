#!/usr/bin/env python3
"""Run the adapted SmolVLA worker on the Jetson or on this computer."""
import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import sys
import time

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.smolvla_trial import run_trial

REMOTE = "/data/dora-arm/smolvla"


@asynccontextmanager
async def camera_server(base):
    # Ask the OS for a fresh port so old renderers cannot supply this trial.
    node = await asyncio.create_subprocess_exec(
        "node", str(Path(__file__).with_name("camera_pair.cjs")), "--port", "0", "--base", base,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE)
    try:
        line = await asyncio.wait_for(node.stdout.readline(), timeout=45)
        match = re.fullmatch(r"Virtual camera pair (http://127[.]0[.]0[.]1:[0-9]+/pair)", line.decode().strip())
        if not match:
            raise RuntimeError("Camera renderer failed. Run make smolvla-setup first.")
        yield match.group(1)
    finally:
        if node.returncode is None:
            node.terminate()
            try:
                await asyncio.wait_for(node.wait(), timeout=4)
            except TimeoutError:
                node.kill()
                await node.wait()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:18088")
    parser.add_argument("--camera-pair", default="http://127.0.0.1:18154/pair")
    parser.add_argument("--orin", help="Use the installed worker on this staging Admiral device ID")
    parser.add_argument("--runtime", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--directory", type=Path, default=Path("build/smolvla"))
    parser.add_argument("--execute-sim", action="store_true", help="Enable bounded simulator-only motion")
    parser.add_argument("--take-idle", action="store_true", help="Use an idle simulator dashboard lease")
    parser.add_argument("--reset", action="store_true", help="Return to HOME and reset ball before execution")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--connect", action="store_true", help="Start and stop the Orin forward and renderer")
    parser.add_argument("--frames", type=Path, help="Save each simulator input pair locally")
    parser.add_argument("--max-steps", type=int, default=10)
    args = parser.parse_args()
    if args.connect:
        if not args.orin:
            parser.error("--connect requires --orin")
        from scripts.check_edgewire import forward
        async with forward(args.orin, "arm", os.environ.get("ADMRL_ORG")) as address:
            args.base = "http://"+address
            async with camera_server(args.base) as pair:
                args.camera_pair = pair
                await evaluate(args)
    else:
        await evaluate(args)


async def evaluate(args):
    venv = "gpu" if args.runtime == "cuda" else "venv"
    if args.orin:
        groups = ["--groups", "28"] if args.runtime == "cuda" else ["--clear-groups"]
        command = ["admrl", "exec", "--no-login", "-i", args.orin, "--service", "app", "--",
                   "/usr/bin/setpriv", "--reuid=10001", "--regid=10001", *groups,
                   "--no-new-privs", "/usr/bin/env", "HOME="+REMOTE,
                   f"{REMOTE}/{venv}/bin/python", "-B", "-u", REMOTE+"/smolvla_worker.py"]
    else:
        command = [str(args.directory/venv/"bin/python"), "-B", "-u",
                   str(Path(__file__).with_name("smolvla_worker.py")), "--directory", str(args.directory)]
    if args.frames:
        args.frames.mkdir(parents=True, exist_ok=True)
    worker = await asyncio.create_subprocess_exec(*command, "--device", args.runtime,
                                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    replies = []

    async def reply():
        line = await worker.stdout.readline()
        if not line:
            raise RuntimeError("SmolVLA worker disconnected")
        return json.loads(line)

    async def predict(positions, images):
        if args.frames:
            for name in ("head", "wrist"):
                (args.frames/f"{len(replies)+1}-{name}.jpg").write_bytes(base64.b64decode(images[name]))
        request = dict(id=len(replies), positions=positions, images=images)
        worker.stdin.write(json.dumps(request, allow_nan=False).encode()+b"\n")
        await worker.stdin.drain()
        answer = await reply()
        if answer["id"] != request["id"]:
            raise RuntimeError("Unexpected inference reply")
        replies.append(answer)
        return answer["target"]

    def progress(step):
        print(f"Prediction {len(replies)} in {replies[-1]['compute_ms']} ms, "
              f"tool {[round(v, 3) for v in step['tool']]}, "
              f"held {step['ball']['held']}, placed {step['ball']['placed']}", flush=True)

    try:
        ready = await asyncio.wait_for(reply(), timeout=90)
        if ready.get("ready") is not True:
            raise RuntimeError("Model did not initialize")
        print(ready, flush=True)
        start = time.monotonic()
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
            report = await run_trial(client, args.base, predict, camera_pair=args.camera_pair,
                                     execute_sim=args.execute_sim, reset=args.reset, take_idle=args.take_idle,
                                     max_steps=args.max_steps, on_step=progress)
        report.update(worker=ready, predictions=replies, device=args.orin or "local",
                      elapsed_s=round(time.monotonic()-start, 3))
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, allow_nan=False, indent=2)+"\n")
        print(report["mode"], report["event_ticks"], flush=True)
        if args.execute_sim and not report["success"]:
            raise SystemExit("No verified placement within the trial budget")
    finally:
        worker.stdin.close()
        try:
            await asyncio.wait_for(worker.wait(), timeout=6)
        except TimeoutError:
            worker.terminate()
            await worker.wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, RuntimeError, OSError, aiohttp.ClientError, TimeoutError) as exc:
        sys.exit("Trial stopped. "+(str(exc) or type(exc).__name__))
