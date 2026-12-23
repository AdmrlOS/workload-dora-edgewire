"""Translate Dora arm observations into the arm viewer and Foxglove protocols."""
import asyncio
import json
import os
import signal
import time
from logging import LogRecord
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web
from dora import Node

from dora_arm.control import ControlGate
from dora_arm.recording import CaptureControls
from dora_arm.datagram import DatagramService
from dora_arm.foxglove import create_foxglove_app
from dora_arm.messages import publish, read
from dora_arm.model import JOINTS
from dora_arm.takes import Takes
from dora_arm.telemetry import Store
from dora_arm.web import create_app


async def read_graph(node, store, web_feedback, udp_feedback, captures, takes, stopped):
    names = [joint["name"] for joint in JOINTS]
    last_diagnostic = 0.0
    while True:
        event = await asyncio.wait_for(node.recv_async(), timeout=5)
        if event is None or event["type"] == "STOP":
            stopped.set()
            return
        if event["type"] == "INPUT_CLOSED":
            raise RuntimeError(f"Dora input closed: {event['id']}")
        if event["type"] != "INPUT" or event["id"] != "measurement":
            continue
        measurement = read(event)
        sample = measurement["monotonic_s"]
        if time.monotonic() - sample > 0.45:
            continue
        if not captures.requests.empty():
            action = captures.requests.get_nowait()
            if action["capture"] == "replay":
                publish(node, "command", None)
            elif action["capture"] == "stop" and takes.started is not None:
                publish(node, "command", None)
            await asyncio.to_thread(takes.request, action, sample)
        frame = await asyncio.to_thread(takes.observe, measurement) if takes.recording else takes.observe(measurement)
        feedback = frame["feedback"]
        status = frame["recording"]
        if status != captures.status:
            store.update("arm/recording", status, sample)
        captures.observe(status)
        feedback["source_tick"] = frame["source_tick"]
        feedback["replayed"] = status["mode"] == "replaying"
        ball = feedback["ball"]
        store.update("joint_states", dict(name=names, position=feedback["positions"],
                     velocity=feedback["velocities"]), sample)
        store.update("arm/feedback", feedback, sample)
        store.update("arm/ball_state", dict(position=ball["p"], velocity=frame["ball_velocity"],
                     radius=ball["r"], grasped=ball["held"], placed=ball["placed"]), sample)
        store.update("arm/controller_status", frame["controller_status"], sample)
        if sample - last_diagnostic >= 0.5:
            store.update("diagnostics", dict(tick=feedback["tick"], runtime="dora",
                         mode=feedback["mode"], workspace_limited=feedback["workspace_limited"]), sample)
            last_diagnostic = sample
        store.advance()
        web_feedback.set()
        udp_feedback.set()


async def send_commands(node, store, gate, changed, captures):
    last_sent = None
    while True:
        await changed.wait()
        changed.clear()
        command = gate.latest()
        if command is None:
            continue
        key = (command["session_id"], command["sequence"])
        if key != last_sent:
            if not captures.blocks_motion:
                mirror = (store.gem.get("arm") or {}).get("mirror") or {}
                publish(node, "command", dict(command, paced=bool(mirror.get("running"))))
            last_sent = key


class TelemetryFile(RotatingFileHandler):
    def handleError(self, record):
        raise RuntimeError("Could not record Dora observations")


async def record(store, directory):
    handler = TelemetryFile(directory / "telemetry.jsonl", maxBytes=4 * 1024 * 1024, backupCount=3)
    try:
        while True:
            snapshot = store.snapshot()
            for private in ('assistant', 'arm'):  # Keep prompts and physical joint readings out of the rolling log.
                snapshot['gem'].pop(private, None)
            record = LogRecord("telemetry", 20, "", 0, json.dumps(snapshot, separators=(",", ":"),
                               allow_nan=False), (), None)
            await asyncio.to_thread(handler.emit, record)
            await asyncio.sleep(0.2)
    finally:
        handler.close()


async def serve():
    store, gate, captures = Store(), ControlGate(), CaptureControls()
    web_feedback, udp_feedback, changed, stopped = (asyncio.Event() for _ in range(4))
    preview = os.environ.get("DORA_PREVIEW_DIR")
    host = "127.0.0.1" if preview else "0.0.0.0"
    directory = Path(preview or "/data/dora-arm")
    web_root = Path(__file__).resolve().parents[1] / "www"
    (directory / "last-boot.json").write_text(json.dumps(dict(boot_id=store.boot_id,
        image_revision=store.revision, started_at_unix_ms=round(time.time() * 1000))) + "\n")
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopped.set)
    node = Node()
    takes = Takes(directory / "take.jsonl")

    def on_metrics(metric):
        store.update("arm/teleop_metrics", metric)

    udp = DatagramService(store, gate, changed.set, on_metrics, captures=captures)
    endpoints = [(web.AppRunner(create_app(store, gate, web_root=web_root, on_metrics=on_metrics,
                  on_command=changed.set, feedback_signal=web_feedback, captures=captures,
                  motor_viewer=None if preview else udp.motor_viewer), access_log=None),
                  int(os.environ.get("PORT", 8080))),
                 (web.AppRunner(create_foxglove_app(store), access_log=None),
                  int(os.environ.get("FOXGLOVE_PORT", 8765)))]
    jobs = []
    try:
        for runner, port in endpoints:
            await runner.setup()
            await web.TCPSite(runner, host, port).start()
        await loop.create_datagram_endpoint(lambda: udp, local_addr=(host, int(os.environ.get("DATAGRAM_PORT", 8081))))
        jobs = [asyncio.create_task(job) for job in (
            read_graph(node, store, web_feedback, udp_feedback, captures, takes, stopped),
            send_commands(node, store, gate, changed, captures), udp.publish_states(), udp.publish_feedback(udp_feedback),
            record(store, directory), stopped.wait())]
        print(json.dumps(dict(event="dora_arm_started", boot_id=store.boot_id, revision=store.revision)), flush=True)
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        if not stopped.is_set():
            for task in done:
                task.result()
            raise RuntimeError("A Dora arm service exited")
    finally:
        udp.close()
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for runner, _ in endpoints:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(serve())
