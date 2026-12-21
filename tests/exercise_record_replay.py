#!/usr/bin/env python3
"""Record the pick-and-place exercise and check two Foxglove loops on a disposable demo."""
import asyncio
import json
import secrets
import struct
import sys

from aiohttp import ClientSession, WSMsgType

from exercise_pick_place import exercise


async def transition(client, base, action, mode):
    request_id = secrets.token_hex(8)
    async with client.ws_connect(base + "/ws", headers={"Origin": base}) as ws:
        issued = False
        async with asyncio.timeout(6):
            async for message in ws:
                data = json.loads(message.data)
                if data.get("type") == "error":
                    raise AssertionError(data.get("message"))
                if data.get("type") != "state":
                    continue
                if not issued:
                    await ws.send_json(dict(type="recording", action=action, request_id=request_id,
                                            freshness_token=data["freshness_token"]))
                    issued = True
                status = data["state"]["recording"]
                if status.get("request_id") == request_id:
                    assert not status["error"] and status["mode"] == mode, status
                    return status
    raise RuntimeError("Control socket closed before recording transition")


async def observe_playback(client, base, saved):
    async with client.ws_connect(base + "/foxglove-ws", protocols=["foxglove.websocket.v1"]) as ws:
        assert ws.protocol == "foxglove.websocket.v1"
        topic_ids = {"/arm/feedback": 1, "/arm/recording": 2, "/arm/scene": 3}
        completed = set()
        raised = placed = False
        previous_stamp = 0
        async with asyncio.timeout(saved["duration_ms"] / 1000 * 3 + 10):
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    header = json.loads(message.data)
                    if header["op"] == "advertise":
                        subscriptions = [dict(id=topic_ids[c["topic"]], channelId=c["id"])
                                         for c in header["channels"] if c["topic"] in topic_ids]
                        assert len(subscriptions) == len(topic_ids)
                        await ws.send_json(dict(op="subscribe", subscriptions=subscriptions))
                    continue
                if message.type != WSMsgType.BINARY:
                    raise RuntimeError("Foxglove connection closed")
                opcode, sub_id, _ = struct.unpack_from("<BIQ", message.data)
                assert opcode == 1
                sample = json.loads(message.data[13:])
                if sub_id == 1 and sample["replayed"]:
                    assert sample["tick"] > previous_stamp
                    previous_stamp = sample["tick"]
                    placed |= sample["ball"]["placed"]
                elif sub_id == 2 and sample["mode"] == "replaying":
                    completed.add(sample["loop"])
                elif sub_id == 3:
                    arm = sample["entities"][0]
                    assert arm["frame_id"] == "base_link" and len(arm["cylinders"]) >= 14
                    raised |= arm["spheres"][0]["pose"]["position"]["z"] > 0.07
                if len(completed) >= 2 and placed and raised:
                    return sorted(completed)
    raise RuntimeError("No complete recording observed")


async def main(base):
    async with ClientSession() as client:
        # Start recording after the block-to-ball scene change has settled.
        await exercise(base, prepare_only=True)
        await transition(client, base, "record", "recording")
        try:
            motion = await exercise(base)
        finally:
            saved = await transition(client, base, "stop", "idle")
        assert saved["samples"] > 1 and saved["duration_ms"] > 0
        await transition(client, base, "replay", "replaying")
        try:
            loops = await observe_playback(client, base, saved)
        finally:
            await transition(client, base, "stop", "idle")
        print(json.dumps(dict(checks=motion["checks"], samples=saved["samples"],
                              duration_ms=saved["duration_ms"], foxglove_loops=loops), indent=2))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8080"))
