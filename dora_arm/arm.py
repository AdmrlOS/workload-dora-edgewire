"""Operator access to the physical arm's motors, one child process per connected bus.

Only requests from the dashboard's motor panel reach this module. The simulated
arm moves the motors only while the operator has following switched on.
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

from .model import clamp, validate_positions
from .recorded import Recorded, span, sts_block
from .serial_port import find
from .travel import DEMO_SERVO_JOINTS, HARDWARE_SPEED, SERVO_JOINTS

TOKEN_FILE = '/admrl/secrets/gem-arm-token'
CLAIM_SECONDS = 5
NAMES = dict(can='CANable 2', sts='Waveshare servo adapter')
DEFAULT_RATE = dict(can=500_000, sts=1_000_000)
TRAVELS = (5, 15, 30, 90)
FOLLOW = dict(can=dict(speed=30, acceleration=120), sts=dict(speed=30, acceleration=20))
UNITS_PER_DEGREE = dict(can=10, sts=4096/360)
FOLLOW_PERIOD = .1
FEEDBACK_SECONDS = .5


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

    async def command(self, data, *, follow=None):
        """Send one command and wait for its result. It is never queued or repeated."""
        if not self.process or self.connecting:
            raise ValueError('Connect the bus first.')
        if self.reply:
            raise ValueError('The bus is busy. Send a new command.')
        if data.get('action') in ('move', 'hold', 'align', 'drive'):
            self.require_fresh()
        self.seq += 1
        reply = self.reply = asyncio.get_running_loop().create_future()
        request = {k: data.get(k) for k in ('action', 'id', 'target', 'speed', 'acceleration', 'point')}
        if data['action'] in ('drive', 'align'):
            request.update(expected=data.get('expected'), expected_torque=data.get('expected_torque'),
                           offset=data.get('offset'))
        if follow is not None:
            request['follow'] = follow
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


class Follower:
    """Repeat the simulated arm's motion on the motors, relative to where both started.

    Each motor stays within the chosen travel of its starting pose. Any doubt
    ends following. The motors then hold their last target.
    """
    def __init__(self, buses, frame, watching, travel, reverse):
        self.buses, self.frame, self.watching, self.travel = buses, frame, watching, travel
        self.stopping = False
        start = validate_positions(frame().get('positions'))
        self.motors = {}
        if any(bus.connecting or bus.reply for bus in buses.values()):
            raise ValueError('Wait for the previous motor command to finish.')
        for bus, unit in self.units():
            mapping = DEMO_SERVO_JOINTS if buses[bus].demo else SERVO_JOINTS
            joint = 0 if bus == 'can' else mapping.get((unit['id'], unit['model']))
            if joint is None and not buses[bus].demo:
                raise ValueError('Unmapped servo on the bus. Check the joint IDs.')
            if joint is None or bus == 'can' and not buses[bus].state.get('active'):
                continue
            buses[bus].require_fresh()
            if unit['issue']:
                raise ValueError(unit['issue'])
            at, target, scale = unit['position'], unit['target'], UNITS_PER_DEGREE[bus]
            if (unit['moving'] or abs(unit['speed']) >= 1 or
                    target is not None and abs(target-at) > .5*scale):
                raise ValueError(f'Wait for {unit["name"]} to settle before following.')
            key = f'{bus}:{unit["id"]}'
            speed = FOLLOW[bus]['speed']
            sign = -1 if key in reverse else 1
            if not buses[bus].demo:
                limits = unit.get('limits')
                if not limits or not limits['ready']:
                    raise ValueError(f'Mark travel for {unit["name"]} first.')
                sign = 1 if limits['positive'] > limits['negative'] else -1
                speed = HARDWARE_SPEED
            self.motors[key] = dict(bus=bus, id=unit['id'], joint=joint, sim=start[joint], start=at,
                                    sent=at, torque=unit['torque'], sign=sign, speed=speed,
                                    limit=int(travel*scale), step=int(speed*FOLLOW_PERIOD*scale))
        if not self.motors:
            raise ValueError('Connect a servo, or hold the shoulder, before following.')

    def units(self):
        return [(name, unit) for name, bus in self.buses.items() for unit in bus.state['units']]

    def goal(self, motor, unit, positions):
        moved = motor['sign']*math.degrees(positions[motor['joint']]-motor['sim'])
        # Never leave a long move queued in a drive after Stop. Limit both the
        # step between commands and the lead over measured position to one tick.
        start, limit, step = motor['start'], motor['limit'], motor['step']
        at, sent = unit['position'], motor['sent']
        low = max(unit['low'], start-limit, at-step, sent-step)
        high = min(unit['high'], start+limit, at+step, sent+step)
        if low > high or abs(at-start) > limit:
            raise ValueError(f'{unit["name"]} moved outside the follow limits.')
        return clamp(start+round(moved*UNITS_PER_DEGREE[motor['bus']]), low, high)

    def goals(self):
        """Preflight every motor before sending any command, including after an await."""
        if not self.watching():
            raise ValueError('The dashboard disconnected or lost control.')
        positions = validate_positions(self.frame().get('positions'))
        units = {f'{name}:{u["id"]}': u for name, u in self.units()}
        goals = {}
        for key, motor in self.motors.items():
            bus, unit = self.buses[motor['bus']], units.get(key)
            if unit is None or motor['bus'] == 'can' and not bus.state['active']:
                raise ValueError(bus.state['message'])
            bus.require_fresh()
            if unit['issue']:
                raise ValueError(unit['issue'])
            if not bus.demo and not unit.get('limits', {}).get('ready'):
                raise ValueError('Motor outside marked travel. Check the joint.')
            if motor['torque'] != unit['torque']:
                raise ValueError(f'{unit["name"]} torque changed. Check the joint.')
            goals[key] = self.goal(motor, unit, positions)
        return goals

    async def run(self):
        """Return why following ended."""
        try:
            while not self.stopping:
                goals = self.goals()
                for key, motor in self.motors.items():
                    bus, goal = self.buses[motor['bus']], goals[key]
                    if abs(goal-motor['sent']) >= min(motor['step'], .5*UNITS_PER_DEGREE[motor['bus']]):
                        await bus.command(dict(FOLLOW[motor['bus']], speed=motor['speed'], action='move', id=motor['id'], target=goal),
                                          follow=dict(torque=motor['torque'], step=motor['step']))
                        motor['sent'], motor['torque'] = goal, True
                        if self.stopping:
                            break
                        goals = self.goals()
                if not self.stopping:
                    await asyncio.sleep(FOLLOW_PERIOD)
            return 'Following stopped. Motors hold their last target.'
        except ValueError as exc:
            return f'Following ended. {exc}'


class Arm:
    def __init__(self, state, frame, seen, *, has_realtime=False):
        self.frame, self.seen = frame, seen
        self.follower = self.following = None
        self.note = ''
        self.demo = bool(os.getenv('GEM_ARM_DEMO'))
        self.token = None if self.demo else read_token(os.getenv('GEM_ARM_TOKEN_FILE', TOKEN_FILE))
        # Opt in only for a private Admiral deployment with unpublished
        # ports. Keep the existing local token for device-side diagnostics.
        self.admiral = (has_realtime and not self.demo and os.getenv('GEM_ARM_ADMIRAL') == '1')
        self.recorded = Recorded() if self.admiral and os.getenv('GEM_ARM_RECORDED') == 'orin-hanging-v1' else None
        self.enabled = self.demo or self.admiral or bool(self.token)
        self.buses = {name: Bus(name, self.demo) for name in NAMES}
        self.owner, self.until = None, 0
        self.samples = deque(maxlen=24)
        self.last_drive_ms = -1
        self.state = state
        self.publish()

    def publish(self):
        # The browser echoes a recent sample. A delayed HTTP request must not
        # acquire a new lifetime simply by reaching the motor worker.
        stamp = time.monotonic_ns() // 1_000_000
        self.samples.append(stamp)
        buses = {k: b.snapshot() for k, b in self.buses.items()}
        if self.recorded:
            buses['recorded'], buses['can'] = self.recorded.view(self.buses, buses['can'], buses['sts'])
        self.state['arm'] = dict(demo=self.demo, admiral=self.admiral, note=self.note, feedback_ms=stamp,
                                 following=sorted(self.follower.motors) if self.follower else None, **buses) if self.enabled else None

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
                if self.follower:
                    self.until = time.monotonic()+CLAIM_SECONDS
                await asyncio.sleep(.1 if any(b.process for b in self.buses.values()) else 1)
        finally:
            await self.unfollow()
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
        """Stop sending targets at once. Also used by the live stop message."""
        self.samples.clear()
        if self.follower:
            self.follower.stopping = True

    async def unfollow(self):
        self.halt()
        if self.following:
            await self.following

    def follow(self, data):
        travel, reverse, session = data.get('travel'), data.get('reverse', []), data.get('session')
        if type(travel) is not int or travel not in TRAVELS or not isinstance(reverse, list) or len(reverse) > 8:
            raise ValueError('Choose a travel limit.')
        if not isinstance(session, str) or not self.seen(session):
            raise ValueError('Reconnect the dashboard and take simulator control first.')
        if self.follower:
            raise ValueError('The motors are already following.')
        self.follower = Follower(self.buses, self.frame, lambda: self.seen(session), travel, reverse)
        self.note = ''

        async def run():
            try:
                self.note = await self.follower.run()
            except Exception:
                self.note = 'Following ended after an internal error.'
                raise
            finally:
                self.follower = self.following = None
                self.publish()
        self.following = asyncio.create_task(run())

    async def dispatch(self, data, *, via_admiral=False):
        self.authorize(data, via_admiral=via_admiral)
        name = data.get('bus')
        bus, action = self.buses.get(name) if isinstance(name, str) else None, data.get('action')
        if not self.demo and action in ('follow', 'move', 'hold', 'align', 'drive', 'teach', 'clear_limits'):
            stamp = data.get('feedback_ms')
            if (type(stamp) is not int or stamp not in self.samples or
                    not 0 <= time.monotonic_ns() // 1_000_000 - stamp < FEEDBACK_SECONDS*1000):
                raise ValueError('Motor command expired. Wait for fresh feedback and try again.')
        if action == 'unlock':
            return dict(ok=True)
        if action in ('follow', 'unfollow'):
            await self.unfollow() if action == 'unfollow' else self.follow(data)
            self.publish()
            return dict(ok=True)
        if bus is None:
            raise ValueError('Unknown motor bus.')
        if action in ('drive','align'):
            if name != 'sts' or not self.recorded or not via_admiral:
                raise ValueError('Live sliders require the configured Admiral arm.')
            if self.follower:
                raise ValueError('Stop following before using the live sliders.')
            if stamp <= self.last_drive_ms:
                raise ValueError('Motor command expired. Wait for a new reading.')
            can, sts = self.buses['can'].snapshot(), bus.snapshot()
            if any(b.reply or b.connecting for b in self.buses.values()):
                raise ValueError('A motor command is still in progress.')
            number = 1 if action == 'align' else data.get('id')
            reason = self.recorded.check(self.buses, can, sts) or sts_block(sts['units'],number)
            if reason:
                raise ValueError(reason)
            unit = next(u for u in sts['units'] if u['id'] == number)
            limits = span(unit)
            if action == 'align':
                if data.get('id') is not None or any(u['moving'] or u['torque'] for u in sts['units']):
                    raise ValueError('All three servos must be stationary with torque off.')
            elif (type(data.get('target')) is not int or not limits['start'] <= data['target'] <= limits['end']
                    or type(data.get('offset')) is not int or data['offset'] != limits['offset']
                    or data.get('expected_torque') is not unit['torque']):
                raise ValueError('Check the current travel, offset and torque state.')
            self.last_drive_ms = stamp
            self.samples.clear()
        elif self.recorded:
            self.recorded.reset()
        if action == 'read_counts' and (name != 'can' or self.demo):
            raise ValueError('Direct counts require the physical CAN bus.')
        if self.follower:
            if action not in ('release', 'idle', 'disconnect'):
                raise ValueError('Stop following before moving a motor by hand.')
            await self.unfollow()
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
