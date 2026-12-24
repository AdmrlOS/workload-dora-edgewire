"""Move the bench arm in step with the simulated arm.

One process owns both motor buses and runs one 100 Hz loop. The parent streams
simulated joint angles as JSON lines on stdin and reads the arm's state on
stdout. Closing stdin freezes the arm where it is, with torque on.
"""
import json
import math
import os
import select
import struct
import sys
import time

from .body import (LIMITS, MODELS, NAMES, OFFSET, REST, SERVOS, TICKS, TURNS, Tracker, clearance, clip, from_servo,
                   from_turns, to_servo, to_turns)
from .serial_port import ArmError
from .servo_bus import ServoBus, ServoPort, split, word
from .shoulder import CANable, CLOSED_LOOP, Feedback, IDLE, command, state_frame

PERIOD = .01
LAG = 0, .09, .06, .09, .07, .07, .07  # s. Each motor trails a moving goal by this much, so its goal leads by it.
STALE = .25          # s without a simulated pose before the arm stops and waits.
SLOW = .35           # Speed factor while joining the simulator or parking.
# deg between command and encoder, and consecutive samples of it, some 30 ms apart.
ERROR, ERROR_TICKS = (14, 14, 14, 14, 10, 10, 10), (36, 12, 12, 12, 6, 6, 6)
LOAD_TICKS = 20      # Consecutive samples above the joint's LOAD, in % of stall torque.
# The wrist gets half its torque, enough to move but not to break a caught cable.
LOAD = 0, 85, 85, 85, 45, 45, 45
WRIST, WRIST_TORQUE = (4, 5, 6), 500  # Per mille, in servo RAM
STILL = (0.,)*7
HOT, LOW_VOLTS = 60, 6.0
SHOULDER_AMPS, SHOULDER_SPEED = 12., 4.  # Rotor turns per second.


def PARK(pose):
    """Lift forward and then sideways, away from the post and table. Open the elbow before the
    twist can turn it towards the post. Swing down there and come in."""
    lift = max(pose[0], 75)
    return ((lift, *pose[1:]), (lift, -60, pose[2], *REST[3:]), (lift, -60, *REST[2:]),
            (REST[0], -60, *REST[2:]), REST)


def RISE(pose):
    """A hanging arm first swings out sideways: the clamp stands in its way forward."""
    return [(pose[0], -60, *pose[2:])] if pose[0] < 45 and pose[1] > -45 else []


class Motors:
    """All seven motors. Every method raises ArmError if the arm's state is in doubt."""
    def __init__(self, can, sts):
        self.link = self.wire = None
        self.shoulder = Feedback(1)
        self.actual = list(STILL)
        self.health = {i: dict(load=0, volts=None, temperature=None) for i in SERVOS}
        self.silent, self.poor = dict.fromkeys(SERVOS, 0), dict.fromkeys(SERVOS, 0)
        self.turn = 0
        self.powered = False
        try:
            self.wire = ServoPort(sts, 1_000_000)
            self.bus = ServoBus(self.wire)
            self.bus.scan(sorted(SERVOS))
            models = {i: unit.model for i, unit in self.bus.units.items()}
            if models != MODELS:
                missing = [NAMES[i] for i, servo in enumerate(SERVOS, 1) if servo not in models]
                raise ArmError(f'No reply from {", ".join(missing)}. Check the servo cables.' if missing else
                               'Expected STS3095 at IDs 1 and 2, STS3250 at ID 3 and STS3215 at IDs 4 to 6.')
            for unit in self.bus.units.values():
                if unit.issue:
                    raise ArmError(f'{unit.name}: {unit.issue}')
                if word(unit.registers, 31) != OFFSET[unit.id]:
                    raise ArmError(f'Servo ID {unit.id} has a different zero from the one measured. Calibrate the arm again.')
            # J1 repeats every 45 degrees, so an arm turned over the top can
            # look like one that hangs. Its servos tell the two apart.
            for i, servo in enumerate(SERVOS, 1):
                self.actual[i] = from_servo(servo, self.bus.units[servo].position)
                self._in_range(i)
            self.link = CANable(can, 500_000)
            self._wake()
        except ArmError:
            self.close()
            raise

    def _hear(self, seconds=0.):
        deadline = time.monotonic()+seconds
        while True:
            frame = self.link.receive()
            if frame is None:
                if time.monotonic() >= deadline:
                    break
                time.sleep(.001)
            elif frame[0] >> 5 == 1 and frame[0] & 31 in (0x01, 0x09, 0x17):
                self.shoulder.ingest(frame[0] & 31, frame[1], time.monotonic())
        if self.shoulder.fault:
            raise ArmError(f'Shoulder: {self.shoulder.fault}')
        if self.shoulder.turns is not None:
            self.actual[0] = from_turns(self.shoulder.turns)

    def _limits(self, amps, speed):
        self.link.send(command(1, 0x0F, struct.pack('<f', speed), struct.pack('<f', amps)))
        time.sleep(.004)

    def _wake(self):
        """Obtain the shoulder's position.

        After power-up the drive reports exactly zero until it has first closed
        its loop, although its encoder already works. Closing the loop holds the
        present position. Keep it weak and end it at any movement.
        """
        self._hear(.35)
        f = self.shoulder
        if not f.fresh(time.monotonic()):
            raise ArmError('No shoulder feedback. Check the 24 V supply and the CAN cable.')
        if f.state == CLOSED_LOOP or f.turns:
            woken = False
        else:
            woken = True
            self._limits(5, 1)
            self.link.send(command(1, 0x0B, struct.pack('<I', 3), struct.pack('<I', 5)))
            time.sleep(.004)
            try:
                self.link.send(state_frame(1, CLOSED_LOOP))
                self._hear(.4)
                if f.state != CLOSED_LOOP or not f.turns:
                    raise ArmError('The shoulder drive did not report its position.')
                if abs(f.speed) > 60:
                    raise ArmError('The shoulder moved while starting. Check the drive.')
            finally:
                self.link.send(state_frame(1, IDLE))
            self._hear(.15)
        # One encoder turn is 45 degrees at the joint, so a fresh reference is
        # only unambiguous with the arm hanging.
        if woken and abs(self.actual[0]) > 15:
            raise ArmError('After a power cycle the arm must hang straight down before it can start.')
        self._in_range(0)

    def _in_range(self, joint):
        low, high = LIMITS[joint]
        if not low-8 <= self.actual[joint] <= high+8:
            raise ArmError(f'{NAMES[joint]} reads {self.actual[joint]:.0f}°, outside {low}° to {high}°. '
                           'With torque off, turn the arm back by hand and let it hang.')

    def engage(self):
        """Hold every joint exactly where it is."""
        self.send(self.actual, STILL)
        for servo in WRIST:
            self.bus._write(self.bus.units[servo], 48, split(WRIST_TORQUE))
        for servo in SERVOS:
            self.bus._write(self.bus.units[servo], 40, [1])
        self._limits(SHOULDER_AMPS, SHOULDER_SPEED)
        self.link.send(command(1, 0x0B, struct.pack('<I', 3), struct.pack('<I', 1)))
        time.sleep(.004)
        self.send(self.actual, STILL)
        time.sleep(.004)
        self.link.send(state_frame(1, CLOSED_LOOP))
        self._hear(.35)
        if self.shoulder.state != CLOSED_LOOP:
            raise ArmError('The shoulder did not engage.')
        self.powered = True

    def send(self, pose, velocity):
        lead = clip([p+v*lag for p, v, lag in zip(pose, velocity, LAG)])
        data = []
        for i, servo in enumerate(SERVOS, 1):
            goal = to_servo(servo, lead[i])
            # Acceleration and speed stay open: this loop shapes the motion.
            data += [servo, 0, *split(goal), 0, 0, *split(int(260*TICKS))]
        body = [0xfe, len(data)+4, 0x83, 41, 7, *data]
        self.wire.write(bytes([255, 255, *body, ~sum(body) & 255]))
        speed = max(-32, min(32, velocity[0]*TURNS))
        self.link.send(command(1, 0x0C, struct.pack('<f', to_turns(lead[0])), struct.pack('<hh', round(speed*1000), 0)))

    def poll(self):
        """Read the shoulder and the next two servos. Return the joints read."""
        self._hear()
        if self.powered:
            if self.shoulder.expired(time.monotonic()):
                raise ArmError('Shoulder feedback stopped.')
            if self.shoulder.state != CLOSED_LOOP:
                raise ArmError('The shoulder drive switched itself off.')
        turn, self.turn = self.turn, (self.turn+2) % len(SERVOS)
        return [joint for joint in (turn+1, turn+2) if self._read(joint)]

    def _read(self, joint):
        servo = SERVOS[joint-1]
        reply = self.bus._transact(servo, 2, [56, 10], 10, .012)
        if reply is None:
            self.silent[servo] += 1
            if self.silent[servo] >= 6:
                raise ArmError(f'{NAMES[joint]} stopped answering. Check the servo cable.')
            return False
        self.silent[servo] = 0
        status, data = reply
        load = (data[4] | data[5] << 8) & 0x7ff
        load = (load & 0x3ff)/10*(-1 if load & 0x400 else 1)
        volts, hot, fault = data[6]/10, data[7], status | data[9]
        self.actual[joint] = from_servo(servo, data[0] | data[1] << 8)
        self.health[servo] = dict(load=load, volts=volts, temperature=hot)
        # A single odd sample occurs in practice. Act on three in a row.
        self.poor[servo] = self.poor[servo]+1 if fault or hot >= HOT or volts < LOW_VOLTS else 0
        if self.poor[servo] >= 3:
            raise ArmError(f'{NAMES[joint]}: {volts} V, {hot} °C, fault 0x{fault:02X}.')
        return True

    def load(self, joint):
        return self.health[SERVOS[joint-1]]['load'] if joint else 0

    def freeze(self):
        """Hold the measured pose, on whichever buses still work."""
        for part in (lambda: self.send(self.actual, STILL),
                     lambda: self.link.send(command(1, 0x0C, struct.pack('<f', self.shoulder.turns)))):
            try:
                part()
            except (ArmError, TypeError, AttributeError, struct.error):
                pass

    def release(self):
        for servo in SERVOS:
            self.bus._write(self.bus.units[servo], 40, [0])
        self.link.send(state_frame(1, IDLE))
        self.powered = False
        self._hear(.15)

    def close(self):
        for port in (self.link, self.wire):
            if port:
                port.close()


class DemoMotors:
    """The same interface over an arm that trails its command slightly."""
    def __init__(self, *_):
        self.actual, self.powered, self.goal = [1., -2., 88., 1., 0., 0., 0.], False, None
        self.turn, self.health, self.stuck = 0, {}, None

    def engage(self):
        self.goal, self.powered = self.actual[:], True

    def send(self, pose, velocity):
        self.goal = list(pose)

    def poll(self):
        if self.powered:
            self.actual = [a if i == self.stuck else a+(g-a)*.5 for i, (a, g) in enumerate(zip(self.actual, self.goal))]
        self.turn = (self.turn+2) % 6
        return self.turn+1, self.turn+2

    def load(self, joint):
        return 0

    def freeze(self):
        self.goal = self.actual[:]

    def release(self):
        self.powered = False

    def close(self):
        pass


class Mirror:
    def __init__(self, motors):
        self.motors = motors
        motors.engage()
        self.tracker = Tracker(motors.actual)
        self.phase, self.note = 'joining', ''
        self.rise = RISE(motors.actual)
        self.frame = self.frame_at = None
        self.stuck = 0
        self.route, self.over, self.strained = [], [0]*7, [0]*7
        self.error, self.target = 0., list(motors.actual)

    def pose(self, degrees, speeds, at):
        self.frame, self.frame_at = (list(degrees), list(speeds)), at

    def hold(self):
        if self.phase in ('joining', 'mirroring', 'parking'):
            self.phase, self.route = 'holding', [self.tracker._braking(self.tracker.velocity)]

    def resume(self):
        if self.phase == 'holding':
            self.phase = 'joining'

    def park(self):
        if self.phase in ('joining', 'mirroring', 'holding'):
            self.phase, self.route, self.stuck = 'parking', list(PARK(self.tracker.pose)), 0

    def _stuck(self):
        """Whether the clearance has kept the arm still for half a second."""
        still = self.tracker.blocked and max(map(abs, self.tracker.velocity)) < 1
        self.stuck = self.stuck+1 if still else 0
        return self.stuck > 50

    def _target(self, now):
        if self.phase in ('joining', 'mirroring'):
            if self.frame is None or now-self.frame_at > STALE:
                self.phase, self.note = 'joining', 'Waiting for the simulator.'
                return self.tracker._braking(self.tracker.velocity), STILL, SLOW
            self.note = ''
            if self.rise:
                if max(abs(a-b) for a, b in zip(self.rise[0], self.tracker.pose)) < 5 or self._stuck():
                    self.rise, self.stuck = [], 0
                else:
                    return self.rise[0], STILL, SLOW
            pose, speeds = self.frame
            age = max(0, min(.05, now-self.frame_at))
            target = [p+v*age for p, v in zip(pose, speeds)]
            if self.phase == 'joining':
                goal = clip(target)
                # A pose too close to the post is never reached. Stop beside it.
                if max(abs(a-b) for a, b in zip(goal, self.tracker.pose)) < 4 or self._stuck():
                    self.phase = 'mirroring'
            return target, speeds, 1. if self.phase == 'mirroring' else SLOW
        if self.phase == 'parking':
            if len(self.route) > 1 and (
                    max(abs(a-b) for a, b in zip(self.route[0], self.tracker.pose)) < 3 or self._stuck()):
                self.stuck = 0
                self.route.pop(0)
            elif max(abs(a-b) for a, b in zip(self.route[0], self.tracker.pose)) < .2 and len(self.route) == 1 \
                    and max(abs(a-b) for a, b in zip(REST, self.motors.actual)) < 5:
                self.motors.release()
                self.phase = 'parked'
        return self.route[0], STILL, SLOW

    def _check(self, joints):
        """Compare the encoders with the command, and act on a sustained difference."""
        for i in (0, *joints):
            error = abs(self.motors.actual[i]-self.tracker.pose[i])
            self.over[i] = self.over[i]+1 if error > ERROR[i] else 0
            self.strained[i] = self.strained[i]+1 if i and abs(self.motors.load(i)) > LOAD[i] else 0
            if self.over[i] >= ERROR_TICKS[i] or self.strained[i] >= LOAD_TICKS:
                raise ArmError(f'{NAMES[i]} is {error:.0f}° from its command. Something is in the way.')

    def step(self, dt, now):
        target, moving, speed = self._target(now)
        if self.phase == 'parked':
            return False
        self.tracker.step(target, moving, dt, speed)
        self.motors.send(self.tracker.pose, self.tracker.velocity)
        self._check(self.motors.poll())
        self.target = target
        self.error = max(abs(a-b) for a, b in zip(self.motors.actual, target))
        return True

    def state(self):
        digits = lambda values: [round(v, 2) for v in values]
        return dict(phase=self.phase, note=self.note, target=digits(self.target), command=digits(self.tracker.pose), actual=digits(self.motors.actual),
                    error=round(self.error, 1), blocked=self.tracker.blocked, health=self.motors.health,
                    clearance_mm=round(clearance(self.motors.actual)*1000))


def run(can, sts, source=None, out=sys.stdout):
    source = sys.stdin.fileno() if source is None else source

    def say(**message):
        out.write(json.dumps(message, allow_nan=False)+'\n')
        out.flush()

    motors = mirror = None
    try:
        motors = (DemoMotors if can == 'demo' else Motors)(can, sts)
        mirror = Mirror(motors)
        buffer, tick, last, report, open_ = b'', time.monotonic(), None, 0, True
        while True:
            while open_ and select.select([source], [], [], 0)[0]:
                chunk = os.read(source, 65536)
                if not chunk:
                    # The parent has gone. Come to rest, then leave the arm holding.
                    open_ = False
                    mirror.hold()
                    break
                *lines, buffer = (buffer+chunk).split(b'\n')
                for line in lines:
                    message = json.loads(line)
                    if 'q' in message:
                        mirror.pose(message['q'], message['v'], message['at'])
                    else:
                        dict(hold=mirror.hold, resume=mirror.resume, park=mirror.park)[message['do']]()
            now = time.monotonic()
            dt = min(.03, now-last) if last else PERIOD
            last = now
            if not mirror.step(dt, now) or not open_ and max(map(abs, mirror.tracker.velocity)) < .5:
                say(state=mirror.state())
                return
            if now >= report:
                say(state=mirror.state())
                report = now+.05
            tick = max(tick+PERIOD, now)
            time.sleep(max(0, tick-time.monotonic()))
    except ArmError as exc:
        held = bool(motors and motors.powered)
        if held:
            motors.freeze()
        say(failed=str(exc)+(' The arm is holding its position.' if held else ''),
            state=mirror.state() if mirror else None)
    finally:
        if motors:
            motors.close()


if __name__ == '__main__':
    run(sys.argv[1], sys.argv[2])
