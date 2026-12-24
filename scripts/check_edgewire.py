#!/usr/bin/env python3
"""Observe a Dora arm through Admiral CLI forwards or existing HTTP and Foxglove endpoints."""
import argparse
import asyncio
import json
import re
import struct
import sys
from contextlib import AsyncExitStack, asynccontextmanager

from aiohttp import ClientError, ClientSession, WSMsgType


@asynccontextmanager
async def forward(device, service, org):
    args = ["admrl", "edgewire", "forward", "--no-login"]
    if org:
        args.extend(["--org", org])
    process = await asyncio.create_subprocess_exec(
        *args, device, service, "127.0.0.1:0", stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        # The CLI reports the bound port after the signed service grant succeeds.
        async with asyncio.timeout(45):
            while line := await process.stderr.readline():
                message = line.decode(errors="replace").strip()
                match = re.search(r"forwarding 127\.0\.0\.1:(\d+)", message)
                if match:
                    break
                if message.startswith("admrl:"):
                    print(message, file=sys.stderr)
            else:
                raise RuntimeError(f"Admiral could not open {service} (exit {await process.wait()})")
        yield f"127.0.0.1:{int(match[1])}"
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                process.kill()
                await process.wait()


async def state(client, url, path):
    async with client.get(url.rstrip("/") + path) as response:
        response.raise_for_status()
        snapshot = await response.json()
    if snapshot.get("runtime") != "dora" or snapshot.get("healthy") is not True:
        raise ValueError(f"{path} did not report a healthy Dora runtime")
    return snapshot


async def foxglove_ticks(client, url, boot_id):
    protocol = "foxglove.websocket.v1"
    ticks = []
    confirmed_boot = False
    async with client.ws_connect(url, protocols=[protocol]) as ws:
        if ws.protocol != protocol:
            raise ValueError("Foxglove subprotocol was not negotiated")
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                data = json.loads(message.data)
                if data["op"] == "serverInfo":
                    if data["sessionId"] != boot_id:
                        raise ValueError("Foxglove and HTTP reported different boot IDs")
                    confirmed_boot = True
                if data["op"] == "advertise":
                    channel = next((c for c in data["channels"] if c["topic"] == "/arm/feedback"), None)
                    if not channel or channel["encoding"] != "json" or channel["schemaName"] != "dora_arm/ArmFeedback":
                        raise ValueError("Foxglove did not advertise Dora arm feedback")
                    await ws.send_json({"op": "subscribe", "subscriptions": [{"id": 1, "channelId": channel["id"]}]})
            elif message.type == WSMsgType.BINARY:
                opcode, subscription, _ = struct.unpack_from("<BIQ", message.data)
                if (opcode, subscription) == (1, 1):
                    feedback = json.loads(message.data[13:])
                    if len(feedback["positions"]) not in (6, 8):
                        raise ValueError("Unexpected joint count in Foxglove feedback (expected GEM or legacy arm)")
                    ticks.append(feedback["tick"])
                    if len(ticks) == 2:
                        if not confirmed_boot:
                            raise ValueError("Foxglove did not identify the workload boot")
                        if ticks[1] <= ticks[0]:
                            raise ValueError("Foxglove feedback ticks did not advance")
                        return ticks
    raise RuntimeError("Foxglove closed before two live samples arrived")


async def camera_frames(client, url, role):
    """Verify live transport without persisting any camera image."""
    base = url.rstrip("/")
    async with client.get(base + f"/camera/{role}.mjpg", headers={"Origin": base},
                          allow_redirects=False) as response:
        response.raise_for_status()
        if response.content_type != "multipart/x-mixed-replace":
            raise ValueError(f"Expected an MJPEG {role} stream")
        stream = response.content
        first = None
        for count in range(1, 9):
            if (await stream.readline() != b"--frame\r\n" or
                    await stream.readline() != b"Content-Type: image/jpeg\r\n"):
                raise ValueError(f"Invalid {role} frame header")
            size = re.fullmatch(rb"Content-Length: ([0-9]{1,7})\r\n", await stream.readline())
            if not size or not 4 <= int(size[1]) <= 2*1024*1024 or await stream.readline() != b"\r\n":
                raise ValueError(f"Invalid {role} frame length")
            image = await stream.readexactly(int(size[1]))
            if (not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9") or
                    await stream.readexactly(2) != b"\r\n"):
                raise ValueError(f"Invalid JPEG in {role} stream")
            if first is None:
                first = image
            elif image != first:
                return count
        raise ValueError(f"{role.capitalize()} stream repeated the same JPEG eight times")


async def check(args):
    async with AsyncExitStack() as stack:
        if args.device:
            http_url = "http://" + await stack.enter_async_context(forward(args.device, "arm", args.org))
            ws_url = "ws://" + await stack.enter_async_context(forward(args.device, "foxglove", args.org))
        else:
            http_url, ws_url = args.http, args.foxglove
        async with asyncio.timeout(25), ClientSession() as client:
            first = await state(client, http_url, "/healthz")
            cameras = [role for role in ("scene", "wrist") if getattr(args, role+"_camera")]
            for role in cameras:
                if first["gem"].get(role+"_camera") is not True:
                    raise ValueError(f"Workload has no {role} camera")
            frames = await asyncio.gather(*(camera_frames(client, http_url, role) for role in cameras))
            ticks = await foxglove_ticks(client, ws_url, first["boot_id"])
            last = await state(client, http_url, "/api/state")
        http_ticks = [sample["observations"]["arm/feedback"]["tick"] for sample in (first, last)]
        if first["boot_id"] != last["boot_id"] or http_ticks[1] <= http_ticks[0]:
            raise ValueError("Dora state restarted or its feedback tick stopped advancing")
        return {"runtime": "dora", "boot_id": last["boot_id"], "image_revision": last["image_revision"],
                "http_ticks": http_ticks, "foxglove_ticks": ticks,
                **{role+"_frames_until_change": count for role, count in zip(cameras, frames)}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", help="Admiral device UUID or name, using your signed-in CLI")
    parser.add_argument("--org", help="Admiral organization, defaults to the CLI environment")
    parser.add_argument("--http", help="Existing arm HTTP base URL")
    parser.add_argument("--foxglove", help="Existing Foxglove WebSocket URL")
    parser.add_argument("--scene-camera", action="store_true", help="Require changing MJPEG frames from the scene camera")
    parser.add_argument("--wrist-camera", action="store_true", help="Require changing MJPEG frames from the wrist camera")
    options = parser.parse_args()
    if not ((options.device and not options.http and not options.foxglove) or
            (options.http and options.foxglove and not options.device and not options.org)):
        parser.error("use --device [--org] or both --http and --foxglove")
    try:
        print(json.dumps(asyncio.run(check(options)), indent=2))
    except (OSError, EOFError, ClientError, ValueError, RuntimeError, KeyError, struct.error, TimeoutError) as exc:
        sys.exit(f"Verification failed: {exc or type(exc).__name__}")
