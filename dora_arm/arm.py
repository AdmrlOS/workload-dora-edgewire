"""Operator access to the physical arm's motors, one child process per connected bus.

Only requests from the dashboard's motor panel reach this module. The simulated
arm moves the motors only while the operator has the mirror switched on.
"""
import asyncio
from collections import deque
from contextlib import suppress
import hmac
import json
import math
import os
from pathlib import Path
import sys
import time

from .serial_port import find

TOKEN_FILE = '/admrl/secrets/gem-arm-token'
CLAIM_SECONDS = 5
NAMES = dict(can='CANable 2', sts='Waveshare servo adapter')
DEFAULT_RATE = dict(can=500_000, sts=1_000_000)
FEEDBACK_SECONDS = .5
FEED_SECONDS = .01
MIRROR_PROFILE = 'orin-hanging-v1'  # The arm that dora_arm/body.py was measured on.


def read_token(path):
    try:
        token = Path(path).read_text().strip()
    except OSError:
        return None
    return token if len(token) >= 32 and token.isascii() and token.isprintable() and ' ' not in token else None


class Bus:
    def __init__(self, name, demo):
        self.name, self.demo = name, demo
        self.process = self.reader = self.reply = None
        self.seq = 0
        self.connecting = False
        self.updated = -math.inf
        self.state = dict(connected=False, present=demo, message='Not connected.', units=[])

    def look(self):
        if not self.process and not self.demo:
            self.state['present'] = bool(find(self.name))

    async def connect(self, rate):
        if self.process or self.connecting:
            raise ValueError('Disconnect before connecting again.')
        paths = ['demo'] if self.demo else await asyncio.to_thread(find, self.name)
        if len(paths) != 1:
            raise ValueError(f'{"More than one" if paths else "No"} {NAMES[self.name]} is connected.')
        if self.process or self.connecting:
            raise ValueError('Disconnect before connecting again.')
        self.connecting = True
        ready = self.reply = asyncio.get_running_loop().create_future()
        try:
            self.process = await asyncio.create_subprocess_exec(
                sys.executable, '-m', 'dora_arm.arm_worker', self.name, paths[0], str(rate),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                env=dict(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE='1'))
            self.reader = asyncio.create_task(self.read(self.process))
            async with asyncio.timeout(8):
                error = await ready
        except TimeoutError:
            await self.disconnect('The adapter did not respond.')
            raise ValueError('The adapter did not respond.') from None
        finally:
            self.connecting = False
            self.reply = None
        if error:
            raise ValueError(error)

    async def read(self, process):
        failure = 'The motor process stopped. Torque may remain on. Check the arm before reconnecting.'
        try:
            async for line in process.stdout:
                message = json.loads(line)
                if 'failed' in message:
                    failure = message['failed']
                    break
                if self.process is not process:
                    continue  # Disconnected. A late report must not look like a live bus.
                self.state = dict(message['state'], connected=True, present=True)
                self.updated = time.monotonic()
                if self.reply and not self.reply.done() and message.get('reply', 0) == self.seq:
                    self.reply.set_result(message.get('error'))
        finally:
            with suppress(ProcessLookupError):
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 1)
            except TimeoutError:
                process.kill()
                await process.wait()
            if self.process is process:
                self.process = None
                self.state = dict(connected=False, present=self.state['present'], message=failure, units=[])
                if self.reply and not self.reply.done():
                    self.reply.set_result(failure)
                self.seq = 0

    def _fresh(self):
        return 0 <= time.monotonic()-self.updated < FEEDBACK_SECONDS

    def require_fresh(self):
        if not self._fresh():
            raise ValueError(f'{NAMES[self.name]} feedback expired. Check the connection.')

    def snapshot(self):
        # A dashboard timestamp cannot renew a stalled worker's sample.
        if self._fresh():
            return self.state
        if self.name == 'can' and self.state.get('reading_counts'):
            units = []
            for unit in self.state['units']:
                u = dict(unit, issue='CAN reader stalled.')
                u.pop('shadow_count', None)
                u.pop('count_in_cpr', None)
                units.append(u)
            return dict(self.state, units=units, message='CAN reader stalled.', stale=True)
        return dict(self.state, stale=True) if self.state.get('connected') else self.state

    async def command(self, data):
        """Send one command and wait for its result. It is never queued or repeated."""
        if not self.process or self.connecting:
            raise ValueError('Connect the bus first.')
        if self.reply:
            raise ValueError('The bus is busy. Send a new command.')
        if data.get('action') in ('move', 'hold'):
            self.require_fresh()
        self.seq += 1
        reply = self.reply = asyncio.get_running_loop().create_future()
        request = {k: data.get(k) for k in ('action', 'id', 'target', 'speed', 'acceleration', 'point')}
        try:
            self.process.stdin.write(json.dumps(dict(request, seq=self.seq, at=time.monotonic())).encode()+b'\n')
            async with asyncio.timeout(3):
                error = await reply
        except TimeoutError:
            # The result of the write is unknown. End the session instead of guessing.
            await self.disconnect('The motor process stopped responding. Torque may remain on.')
            raise ValueError(self.state['message']) from None
        finally:
            self.reply = None
        if error:
            raise ValueError(error)

    async def disconnect(self, message='Disconnected. Torque is unchanged.'):
        process, reader, self.process = self.process, self.reader, None
        self.seq = 0
        self.state = dict(connected=False, present=self.state['present'], message=message, units=[])
        if self.reply and not self.reply.done():
            self.reply.set_result(message)
        if process:
            process.stdin.close()
            await asyncio.gather(reader, return_exceptions=True)


class MirrorLink:
    """The process that moves the motors in step with the simulated arm.

    source() returns the simulated joints in degrees, their speeds and when they
    were sampled, or None while there is no pose to copy. The arm then waits.
    watching() is false once the operator who started it has gone or lost control.
    """
    def __init__(self, demo, source, watching):
        self.demo, self.source, self.watching = demo, source, watching
        self.process = self.tasks = None
        self.state, self.note = None, ''

    @property
    def running(self):
        return self.process is not None

    async def start(self, paths):
        ready = asyncio.get_running_loop().create_future()
        self.note = ''
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'dora_arm.mirror', *paths,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env=dict(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE='1'))
        self.tasks = asyncio.gather(self._read(self.process, ready), self._feed(self.process))
        try:
            async with asyncio.timeout(8):
                await asyncio.shield(ready)
        except TimeoutError:
            await self.close()
            raise ValueError('The motors did not respond.') from None
        if not self.running:
            raise ValueError(self.note)

    def tell(self, **message):
        if self.process and not self.process.stdin.is_closing():
            self.process.stdin.write(json.dumps(message, allow_nan=False).encode()+b'\n')

    async def _feed(self, process):
        sent = None
        while self.process is process:
            if self.state and self.state['phase'] in ('joining', 'mirroring') and not self.watching():
                self.note = 'The dashboard disconnected or lost control. The arm is holding.'
                self.tell(do='hold')
            pose = self.source()
            if pose and pose[2] != sent:
                sent = pose[2]
                self.tell(q=pose[0], v=pose[1], at=pose[2], gap=pose[3])
            await asyncio.sleep(FEED_SECONDS)

    async def _read(self, process, ready):
        note = 'The mirror process stopped. Torque may remain on. Check the arm.'
        try:
            async for line in process.stdout:
                message = json.loads(line)
                self.state = message['state'] or self.state
                if 'failed' in message:
                    note = message['failed']
                    continue
                if self.state['phase'] == 'parked':
                    note = 'Parked. Only the elbow is still powered, to hold itself up.'
                if not ready.done():
                    ready.set_result(None)
        finally:
            process.stdin.close()
            await process.wait()
            if self.process is process:
                self.process, self.state, self.note = None, None, note
            if not ready.done():
                ready.set_result(None)

    async def close(self):
        """End the process. The arm comes to rest and keeps holding."""
        if self.process:
            self.process.stdin.close()
            await asyncio.gather(self.tasks, return_exceptions=True)


class Arm:
    def __init__(self, state, source, seen, *, has_realtime=False):
        self.seen, self.session = seen, None
        self.demo = bool(os.getenv('GEM_ARM_DEMO'))
        self.token = None if self.demo else read_token(os.getenv('GEM_ARM_TOKEN_FILE', TOKEN_FILE))
        # Opt in only for a private Admiral deployment with unpublished
        # ports. Keep the existing local token for device-side diagnostics.
        self.admiral = (has_realtime and not self.demo and os.getenv('GEM_ARM_ADMIRAL') == '1')
        self.can_mirror = self.demo or self.admiral and os.getenv('GEM_ARM_RECORDED') == MIRROR_PROFILE
        self.starting = asyncio.Lock()
        self.mirror = MirrorLink(self.demo, source, lambda: self.seen(self.session))
        self.enabled = self.demo or self.admiral or bool(self.token)
        self.buses = {name: Bus(name, self.demo) for name in NAMES}
        self.owner, self.until = None, 0
        self.samples = deque(maxlen=24)
        self.state = state
        self.publish()

    def publish(self):
        # The browser echoes a recent sample. A delayed HTTP request must not
        # acquire a new lifetime simply by reaching the motor worker.
        stamp = time.monotonic_ns() // 1_000_000
        self.samples.append(stamp)
        buses = {k: b.snapshot() for k, b in self.buses.items()}
        mirror = dict(running=self.mirror.running, note=self.mirror.note,
                      state=self.mirror.state if self.mirror.running else None) if self.can_mirror else None
        self.state['arm'] = dict(demo=self.demo, admiral=self.admiral, feedback_ms=stamp,
                                 mirror=mirror, **buses) if self.enabled else None

    async def supervise(self):
        if not self.enabled:
            return
        looked = 0
        try:
            while True:
                if time.monotonic() >= looked:
                    for bus in self.buses.values():
                        await asyncio.to_thread(bus.look)
                    looked = time.monotonic()+2
                self.publish()
                # Starting the mirror needs a recent sample, before any motor is connected.
                busy = self.can_mirror or any(b.process for b in self.buses.values())
                await asyncio.sleep(.1 if busy else 1)
        finally:
            await self.mirror.close()
            await asyncio.gather(*(b.disconnect() for b in self.buses.values()))

    def authorize(self, data, *, via_admiral=False):
        if not self.enabled:
            raise ValueError('Motor control is not enabled on this device.')
        token, client = data.get('token'), data.get('client')
        if self.admiral and not via_admiral and (not self.token or not token):
            raise ValueError('Reconnect the Admiral viewer.')
        if self.token and not (self.admiral and via_admiral):
            if not isinstance(token, str) or not hmac.compare_digest(token.encode(), self.token.encode()):
                raise ValueError('Enter the motor access token.')
        if not isinstance(client, str) or not 16 <= len(client) <= 64:
            raise ValueError('Reload the dashboard.')
        now = time.monotonic()
        if self.owner != client and now < self.until:
            raise ValueError('Another operator has the motors. Wait five seconds after their last command.')
        self.owner, self.until = client, now+CLAIM_SECONDS

    def halt(self):
        """Stop the arm where it is. Also used by the live stop message."""
        self.samples.clear()
        self.mirror.tell(do='hold')

    async def start_mirror(self, session):
        if not self.can_mirror:
            raise ValueError('This arm has no measured joint map.')
        if not isinstance(session, str) or not self.seen(session):
            raise ValueError('Reconnect the dashboard and take simulator control first.')
        self.session = session
        if self.mirror.running:
            self.mirror.note = ''
            self.mirror.tell(do='resume')
            return
        if any(bus.connecting or bus.reply for bus in self.buses.values()):
            raise ValueError('Wait for the previous motor command to finish.')
        paths = ['demo', 'demo']
        if not self.demo:
            found = [await asyncio.to_thread(find, name) for name in NAMES]
            if any(len(ports) != 1 for ports in found):
                raise ValueError('Connect one CANable 2 and one Waveshare servo adapter.')
            paths = [ports[0] for ports in found]
        for bus in self.buses.values():
            await bus.disconnect('The mirror is using this bus.')
        await self.mirror.start(paths)

    async def dispatch(self, data, *, via_admiral=False):
        self.authorize(data, via_admiral=via_admiral)
        name = data.get('bus')
        bus, action = self.buses.get(name) if isinstance(name, str) else None, data.get('action')
        if not self.demo and action in ('mirror', 'park', 'move', 'hold', 'teach', 'clear_limits'):
            stamp = data.get('feedback_ms')
            if (type(stamp) is not int or stamp not in self.samples or
                    not 0 <= time.monotonic_ns() // 1_000_000 - stamp < FEEDBACK_SECONDS*1000):
                raise ValueError('Motor command expired. Wait for fresh feedback and try again.')
        if action == 'unlock':
            return dict(ok=True)
        if action in ('mirror', 'pause', 'park'):
            try:
                if action == 'mirror':
                    async with self.starting:
                        await self.start_mirror(data.get('session'))
                elif action == 'pause':
                    self.halt()
                else:
                    self.mirror.tell(do='park')
            finally:
                self.publish()
            return dict(ok=True)
        if bus is None:
            raise ValueError('Unknown motor bus.')
        if action == 'read_counts' and (name != 'can' or self.demo):
            raise ValueError('Direct counts require the physical CAN bus.')
        if self.mirror.running:
            raise ValueError('Park the arm before using a motor by hand.')
        try:
            if action == 'connect':
                rate = data.get('rate', DEFAULT_RATE[name])
                if type(rate) is not int:
                    raise ValueError('Unsupported bus rate.')
                await bus.connect(rate)
            elif action == 'disconnect':
                await bus.disconnect()
            else:
                await bus.command(data)
        finally:
            self.publish()
        return dict(state=bus.state)
