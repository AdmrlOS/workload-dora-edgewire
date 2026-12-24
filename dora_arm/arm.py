"""Operator access to the physical arm's motors, one child process per connected bus.

Manual gestures and explicit simulator mirroring share the calibrated worker.
Only one source can drive it at a time.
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

from .control import GESTURE, MANUAL_TIMEOUT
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
    def __init__(self, demo, source, watching, manual_feed, exited):
        self.demo, self.source, self.watching = demo, source, watching
        self.direct, self.manual_feed, self.exited = False, manual_feed, exited
        self.process = self.tasks = None
        self.state, self.note = None, ''

    @property
    def running(self):
        return self.process is not None

    async def start(self, paths):
        ready = asyncio.get_running_loop().create_future()
        self.note = ''
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'dora_arm.mirror', *paths, '--hold',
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
            if self.direct:
                # No simulator poses are forwarded in direct mode, including
                # before the first target and after a release.
                self.manual_feed()
                await asyncio.sleep(FEED_SECONDS)
                continue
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
                self.exited()
            if not ready.done():
                ready.set_result(None)

    async def close(self):
        """End the process. The arm comes to rest and keeps holding."""
        if self.process:
            self.process.stdin.close()
            await asyncio.gather(self.tasks, return_exceptions=True)


class Arm:
    def __init__(self, state, source, seen, *, has_realtime=False, gate=None, manual_check=None):
        self.seen, self.session = seen, None
        self.demo = bool(os.getenv('GEM_ARM_DEMO'))
        self.token = None if self.demo else read_token(os.getenv('GEM_ARM_TOKEN_FILE', TOKEN_FILE))
        # Opt in only for a private Admiral deployment with unpublished
        # ports. Keep the existing local token for device-side diagnostics.
        self.admiral = (has_realtime and not self.demo and os.getenv('GEM_ARM_ADMIRAL') == '1')
        self.can_mirror = self.demo or self.admiral and os.getenv('GEM_ARM_RECORDED') == MIRROR_PROFILE
        self.starting = asyncio.Lock()
        self.gate, self.manual_check = gate, manual_check
        self.gesture, self.wrist = None, False
        self.used_gestures = set()
        self.last_halt_ms = self.last_mirror_ms = -1
        self.stops = 0
        self.mirror = MirrorLink(self.demo, source, lambda: self.seen(self.session),
                                 self._manual_feed, self._end_manual)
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
        if stamp > self.last_halt_ms:  # never reissue a stamp within the same millisecond as Stop
            self.samples.append(stamp)
        buses = {k: b.snapshot() for k, b in self.buses.items()}
        mirror = dict(running=self.mirror.running, note=self.mirror.note,
                      manual=self.manual_check is not None, gesture=self.gesture,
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
        self.stops += 1
        self.last_halt_ms = time.monotonic_ns() // 1_000_000
        self.samples.clear()
        self._end_manual()
        self.mirror.tell(do='hold')

    def _end_manual(self):
        if self.gesture:
            self.gate.end_manual(self.session)
            self.gesture = None
            # A delayed simulator request must not take over at release.
            self.last_mirror_ms = time.monotonic_ns() // 1_000_000

    def _measured(self):
        state = self.mirror.state
        if not state or not 0 <= time.monotonic()-state['sampled_ms']/1000 < MANUAL_TIMEOUT:
            raise ValueError('Wait for fresh measured joint feedback.')
        return state

    def _manual_feed(self):
        if not self.gesture:
            return
        try:
            self.manual_check(self.session, self.wrist)
            state = self._measured()
            if state.get('gesture') == self.gesture:
                self.manual_ack = True
            elif self.manual_ack:
                raise ValueError('Manual control ended. The arm is holding.')
            if state['phase'] not in ('holding', 'manual'):
                raise ValueError('Wait for the arm to hold before steering.')
            packet = self.gate.manual_target(self.session, self.gesture)
            if not packet or packet['sequence'] == self.sent:
                return
            self.sent = packet['sequence']
            q = packet['positions']
            self.mirror.tell(do='manual', gesture=self.gesture, q=[math.degrees(v) for v in q[:7]],
                             gap=q[7], until=packet['until'])
            self.until = time.monotonic()+CLAIM_SECONDS
        except ValueError as exc:
            self.mirror.note = str(exc)
            self._end_manual()
            self.mirror.tell(do='hold')

    async def start_manual(self, data):
        """Hold the current measured pose until the first matching live target."""
        session, gesture, wrist = data.get('session'), data.get('gesture'), data.get('wrist', False)
        if not self.can_mirror or not self.manual_check:
            raise ValueError('This arm has no measured joint map.')
        if (not isinstance(session, str) or not isinstance(gesture, str) or not GESTURE.fullmatch(gesture)
                or type(wrist) is not bool or gesture in self.used_gestures):
            raise ValueError('Start a fresh manual gesture.')
        self.manual_check(session, wrist)
        if self.gesture:
            # A release may have reached the gate just before the next
            # gesture, between two ticks of the 100 Hz feed.
            try:
                self.gate.manual_target(self.session, self.gesture)
            except ValueError:
                self._end_manual()
                self.mirror.tell(do='hold')
            else:
                raise ValueError('Release the previous manual gesture first.')
        self.used_gestures.add(gesture)
        stops = self.stops
        self.gate.reserve_manual(session, gesture)
        try:
            state = await self._prepare_manual()
            # A cold start can outlast the gesture. Avoid granting a delayed
            # request after release, an ownership change or an explicit Stop.
            self.manual_check(session, wrist)
            if state['phase'] != 'holding' or stops != self.stops:
                raise ValueError('Manual start interrupted. Release and drag again.')
            deadline = self.gate.begin_manual(session, gesture)
        except BaseException:
            self.gate.end_manual(session)
            raise
        self.session, self.gesture, self.wrist = session, gesture, wrist
        self.manual_ack, self.sent = False, None
        self.mirror.note = ''
        self.mirror.tell(do='begin_manual', gesture=gesture, until=deadline)
        return dict(ok=True, state=state)

    async def _prepare_manual(self):
        if self.mirror.running:
            # A just-released gesture may still be braking for one report.
            if self.mirror.direct:
                async with asyncio.timeout(.2):
                    state = self._measured()
                    while state['phase'] == 'manual' or state.get('gesture'):
                        await asyncio.sleep(FEED_SECONDS)
                        state = self._measured()
            if self._measured()['phase'] != 'holding':
                raise ValueError('Stop mirroring or parking before steering.')
            self.mirror.direct = True
        else:
            self.mirror.direct = True
            await self._start_worker()
        return self._measured()

    async def start_mirror(self, session):
        if not self.can_mirror:
            raise ValueError('This arm has no measured joint map.')
        if not isinstance(session, str) or not self.seen(session):
            raise ValueError('Reconnect the dashboard and take simulator control first.')
        if not self.mirror.running:
            # Do not send a pose until the worker reports it is holding and
            # we have rechecked Stop. Startup can span several round trips.
            stops = self.stops
            self.mirror.direct = True
            await self._start_worker()
            if stops != self.stops or not self.seen(session):
                raise ValueError('Mirror start interrupted. The arm is holding.')
        self.session = session
        self.mirror.direct = False
        self.mirror.note = ''
        self.mirror.tell(do='resume')

    async def _start_worker(self):
        stops = self.stops
        if any(bus.connecting or bus.reply for bus in self.buses.values()):
            raise ValueError('Wait for the previous motor command to finish.')
        paths = ['demo', 'demo']
        if not self.demo:
            found = [await asyncio.to_thread(find, name) for name in NAMES]
            if any(len(ports) != 1 for ports in found):
                raise ValueError('Connect one CANable 2 and one Waveshare servo adapter.')
            paths = [ports[0] for ports in found]
        for bus in self.buses.values():
            if stops != self.stops:
                raise ValueError('Motor start interrupted.')
            await bus.disconnect('The mirror is using this bus.')
        if stops != self.stops:
            raise ValueError('Motor start interrupted.')
        await self.mirror.start(paths)

    async def dispatch(self, data, *, via_admiral=False):
        action = data.get('action')
        if action in ('probe', 'manual') and not (self.demo or self.admiral and via_admiral):
            raise ValueError('Reconnect the Admiral viewer.')
        if action == 'probe':
            # Warm the reliable connection without taking or extending the
            # motor lease, publishing a new sample or accessing either bus.
            return dict(ok=True)
        self.authorize(data, via_admiral=via_admiral)
        name = data.get('bus')
        bus = self.buses.get(name) if isinstance(name, str) else None
        if action == 'manual' or not self.demo and action in ('mirror', 'park', 'move', 'hold', 'teach', 'clear_limits'):
            stamp = data.get('feedback_ms')
            if (type(stamp) is not int or stamp not in self.samples or
                    action == 'mirror' and stamp <= self.last_mirror_ms or
                    not 0 <= time.monotonic_ns() // 1_000_000 - stamp < FEEDBACK_SECONDS*1000):
                raise ValueError('Motor command expired. Wait for fresh feedback and try again.')
        if action == 'unlock':
            return dict(ok=True)
        if action != 'pause' and self.starting.locked():
            raise ValueError('The arm is starting. Wait for live feedback.')
        if action == 'manual':
            try:
                async with self.starting:
                    return await self.start_manual(data)
            except TimeoutError:
                raise ValueError('Wait for the arm to hold before steering.') from None
            finally:
                self.publish()
        if self.gesture and action != 'pause':
            raise ValueError('Release manual control first.')
        if action in ('mirror', 'pause', 'park'):
            try:
                if action == 'mirror':
                    if not self.demo:
                        self.last_mirror_ms = stamp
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
