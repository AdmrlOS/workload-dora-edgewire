"""Operator access to the physical arm's motors, one child process per connected bus.

Only requests from the dashboard's motor panel reach this module. The simulated
arm moves the motors only while the operator has following switched on.
"""
import asyncio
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
# Simulated joint for each motor. GEM drives joint 1 with the CAN motor. The
# servo joints are inferred from their bench names, so check them on the arm.
SERVO_JOINTS = {(1, 'STS3095'): 1, (2, 'STS3095'): 3, (3, 'STS3250'): 4}
TRAVELS = (5, 15, 30, 90)
FOLLOW = dict(can=dict(speed=30, acceleration=120), sts=dict(speed=30, acceleration=20))
UNITS_PER_DEGREE = dict(can=10, sts=4096/360)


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

    async def command(self, data):
        """Send one command and wait for its result. It is never queued or repeated."""
        if not self.process or self.connecting:
            raise ValueError('Connect the bus first.')
        if self.reply:
            raise ValueError('The bus is busy. Send a new command.')
        self.seq += 1
        reply = self.reply = asyncio.get_running_loop().create_future()
        request = {k: data.get(k) for k in ('action', 'id', 'target', 'speed', 'acceleration')}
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
        start = frame()['positions']
        self.motors = {}
        for bus, unit in self.units():
            joint = 0 if bus == 'can' else SERVO_JOINTS.get((unit['id'], unit['model']))
            if joint is None or unit['issue'] or bus == 'can' and not buses[bus].state.get('active'):
                continue
            at = unit['position'] if unit['target'] is None else unit['target']
            key = f'{bus}:{unit["id"]}'
            self.motors[key] = dict(bus=bus, id=unit['id'], joint=joint, sim=start[joint], start=at, sent=at,
                                    sign=-1 if key in reverse else 1)
        if not self.motors:
            raise ValueError('Connect a servo, or hold the shoulder, before following.')

    def units(self):
        return [(name, unit) for name, bus in self.buses.items() for unit in bus.state['units']]

    def goal(self, motor, unit, positions):
        moved = motor['sign']*math.degrees(positions[motor['joint']]-motor['sim'])
        goal = motor['start']+max(-self.travel, min(self.travel, moved))*UNITS_PER_DEGREE[motor['bus']]
        return round(max(unit['low'], min(unit['high'], goal)))

    async def run(self):
        """Return why following ended."""
        good = time.monotonic()
        try:
            while not self.stopping:
                if not self.watching():
                    return 'Following ended because the dashboard disconnected.'
                try:
                    positions, good = self.frame()['positions'], time.monotonic()
                except ValueError as exc:
                    if time.monotonic()-good > 1:
                        return f'Following ended. {exc}'
                    positions = None  # Hold still through a brief interruption.
                for key, motor in self.motors.items():
                    bus = self.buses[motor['bus']]
                    unit = next((u for name, u in self.units() if f'{name}:{u["id"]}' == key), None)
                    if unit is None or unit['issue'] or motor['bus'] == 'can' and not bus.state['active']:
                        return f'Following ended. {bus.state["message"] if unit is None else unit["issue"] or bus.state["message"]}'
                    if positions is None or self.stopping:
                        continue
                    goal = self.goal(motor, unit, positions)
                    if abs(goal-motor['sent']) >= .5*UNITS_PER_DEGREE[motor['bus']]:
                        await bus.command(dict(FOLLOW[motor['bus']], action='move', id=motor['id'], target=goal))
                        motor['sent'] = goal
                await asyncio.sleep(.1)
            return 'Following stopped. Motors hold their last target.'
        except ValueError as exc:
            return f'Following ended. {exc}'


class Arm:
    def __init__(self, state, frame, seen):
        self.frame, self.seen = frame, seen
        self.follower = self.following = None
        self.note = ''
        self.demo = bool(os.getenv('GEM_ARM_DEMO'))
        self.token = None if self.demo else read_token(os.getenv('GEM_ARM_TOKEN_FILE', TOKEN_FILE))
        self.enabled = self.demo or bool(self.token)
        self.buses = {name: Bus(name, self.demo) for name in NAMES}
        self.owner, self.until = None, 0
        self.state = state
        self.publish()

    def publish(self):
        self.state['arm'] = dict(demo=self.demo, note=self.note,
                                 following=sorted(self.follower.motors) if self.follower else None, **{k: b.state for k, b in self.buses.items()}) if self.enabled else None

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

    def authorize(self, data):
        if not self.enabled:
            raise ValueError('Motor control is not enabled on this device.')
        token, client = data.get('token'), data.get('client')
        if self.token and not (isinstance(token, str) and hmac.compare_digest(token.encode(), self.token.encode())):
            raise ValueError('Enter the motor access token.')
        if not isinstance(client, str) or not 16 <= len(client) <= 64:
            raise ValueError('Reload the dashboard.')
        now = time.monotonic()
        if self.owner != client and now < self.until:
            raise ValueError('Another operator has the motors. Wait five seconds after their last command.')
        self.owner, self.until = client, now+CLAIM_SECONDS

    def halt(self):
        """Stop sending targets at once. Also used by the live stop message."""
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
            raise ValueError('Reconnect the dashboard first.')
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

    async def dispatch(self, data):
        self.authorize(data)
        name = data.get('bus')
        bus, action = self.buses.get(name) if isinstance(name, str) else None, data.get('action')
        if action == 'unlock':
            return dict(ok=True)
        if action in ('follow', 'unfollow'):
            await self.unfollow() if action == 'unfollow' else self.follow(data)
            self.publish()
            return dict(ok=True)
        if bus is None:
            raise ValueError('Unknown motor bus.')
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
