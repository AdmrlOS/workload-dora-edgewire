"""Loopback fixture for teleop.playwright.js. No USB, serial ports or device grants."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dora_arm import scene_camera
from dora_arm.control import ControlGate
from dora_arm.model import ArmController, PERIOD
from dora_arm.simulator_node import Simulator
from dora_arm.telemetry import Store, TOPICS
from dora_arm.web import create_app


async def feedback_loop(store, gate, changed):
    """Drive the normal controller and simulator without starting a Dora graph."""
    driver, sim = ArmController(), Simulator()
    sim.shuffle(0)
    while True:
        now = time.monotonic()
        command = gate.latest()
        if command:
            command['paced'] = store.gem['arm']['mirror']['running']
            driver.accept(command, now)
        driver.feedback_at = now
        driver.positions = sim.arm.positions
        feedback = sim.step(driver.servo(now), now)['feedback']
        for topic in TOPICS:
            if TOPICS[topic][1]:
                store.update(topic, feedback if topic == 'arm/feedback' else {}, now)
        store.advance()
        changed.set()
        await asyncio.sleep(PERIOD)


async def main():
    frames = {role: base64.b64decode(jpeg) for role, jpeg in json.loads(sys.stdin.readline()).items()}

    def capture(role, stop):
        while not stop.wait(.03):
            yield frames[role]

    # Always use DemoMotors, even when invoked from a configured operator shell.
    os.environ['GEM_ARM_DEMO'] = '1'
    os.environ.pop('GEM_ARM_ADMIRAL', None)
    os.environ.pop('GEM_SOCKET', None)
    store, gate, changed = Store(), ControlGate(), asyncio.Event()
    with (patch.object(scene_camera, 'device', lambda role: role),
          patch.object(scene_camera, 'capture', capture)):
        app = create_app(store, gate, ROOT/'www', feedback_signal=changed)
        assert store.gem['arm']['demo'] is True
        async with TestServer(app, host='127.0.0.1') as server:
            loop = asyncio.create_task(feedback_loop(store, gate, changed))
            try:
                await changed.wait()
                print(server.make_url('/?teleop=demo'), flush=True)
                await asyncio.to_thread(sys.stdin.readline)  # EOF when the Playwright runner closes.
            finally:
                loop.cancel()
                await asyncio.gather(loop, return_exceptions=True)


if __name__ == '__main__':
    asyncio.run(main())
