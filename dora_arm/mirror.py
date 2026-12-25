"""Move the bench arm and its gripper in step with the simulated arm.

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
from contextlib import ExitStack

from .body import (GRIPPER, JAWS_OPEN, LIMITS, MODELS, NAMES, OFFSET, REST, SERVOS, TABLE, TICKS, TURNS, Tracker, over_edge,
                   clearance, clip, from_jaws, from_servo, from_turns, links, to_jaws, to_servo, to_turns)
from .model import BENCH_PACE, clamp
from .serial_port import ArmError
from .servo_bus import ServoBus, ServoPort, split, word
from .shoulder import CANable, CLOSED_LOOP, Feedback, IDLE, command, state_frame

PERIOD = .01
LAG = 0, .09, .06, .09, .07, .07, .07  # s. Each motor trails a moving goal by this much, so its goal leads by it.
# s. The simulator and this loop tick at the same rate but not together, which jolted every
# speed. Two such low-pass stages remove that and round off each start and stop.
SMOOTH = .04
STALE = .25          # s without a simulated pose before the arm stops and waits.
SLOW = .5            # Speed factor while joining the simulator or parking.
MANUAL_DEGREES = 5.  # Maximum lead from the latest encoder when a packet arrives.
MANUAL_GAP = .006    # Same limit for the jaws, in metres.
# Bridge a 100 ms encoder update, packet alignment and a little jitter
# without predicting further travel. The viewer may repeat goals at 50 Hz.
MANUAL_RAMP = .16
# deg between command and encoder, and consecutive samples of it, some 30 ms apart.
ERROR, ERROR_TICKS = (14, 14, 14, 14, 10, 10, 10), (36, 12, 12, 12, 6, 6, 6)
LOAD_TICKS = 20      # Consecutive samples above the joint's LOAD, in % of stall torque.
# The wrist gets half its torque, enough to move but not to break a caught cable.
LOAD = 0, 85, 85, 85, 45, 45, 45
WRIST, WRIST_TORQUE = (4, 5, 6), 500  # Per mille, in servo RAM
# The upper arm twist came without a deadband. It hunted 0.35 degrees at 3 Hz around a still goal and
# shook the whole arm. In encoder counts either side, like the shoulder and elbow. Lost at power-off.
TWIST, DEADBAND = 3, 2
# The jaws need most of their torque to keep pace. Once they stop short of their goal they
# are holding something, for as long as it takes, and only squeeze it.
GRIP_TORQUE, SQUEEZE_TORQUE, GRIP_SPEED = 700, 300, BENCH_PACE[-1][0]*1.1
GRIP_ERROR, GRIP_STILL, GRIP_TICKS = .0005, 6, 4  # m short, servo counts, consecutive samples
ALL = *SERVOS, GRIPPER
ELBOW = SERVOS[2]
STILL = (0.,)*7
HOT, LOW_VOLTS = 60, 6.0
SHOULDER_AMPS, SHOULDER_SPEED = 12., 4.  # Rotor turns per second.


def _idle_shoulder(link):
    """Require two fresh node-1 IDLE heartbeats after the one IDLE request."""
    # CANable has no transmit acknowledgement. Discard all buffered reports
    # before the request, including any from a previous park or idle period.
    deadline = time.monotonic()+.15
    while link.receive() is not None:
        if time.monotonic() >= deadline:
            raise ArmError('Could not drain old CAN feedback.')
    link.send(state_frame(1, IDLE))
    feedback = Feedback(1)
    deadline = time.monotonic()+.9
    while time.monotonic() < deadline:
        frame = link.receive()
        if frame is None:
            time.sleep(.001)
            continue
        if frame[0] != (1 << 5 | 1):
            continue
        if not feedback.ingest(1, frame[1], time.monotonic()) or feedback.fault or feedback.state != IDLE:
            feedback = Feedback(1)
        elif feedback.heartbeats >= 2:
            return
    raise ArmError('No fresh confirmation of CAN idle.')


def _torque_off(bus, servo):
    """Identify one servo, disable torque and verify register 40 independently."""
    unit = bus.inspect(servo)
    if not unit.identified or unit.model != MODELS[servo]:
        raise ArmError('Unexpected servo model or ID.')
    if unit.torque:
        try:
            bus._write(unit, 40, [0])
        except ArmError:
            # A lost acknowledgement does not establish whether the write
            # took effect. Read the actual register instead of repeating it.
            pass
    status, data = bus._read(servo, 40, 1)
    if status or data != bytes([0]):
        raise ArmError('Torque off was not confirmed.')


def _release_result(sts_off=(), can_idle=False, errors=()):
    return dict(ok=can_idle and set(sts_off) == set(ALL) and not errors,
                sts_off=sorted(sts_off), can_idle=can_idle, errors=list(errors))


def _release_all(bus, link, errors=()):
    """Release a physically supported arm in place, including the elbow.

    This path never powers a motor, writes a pose, or uses cached torque
    values. Continue checking the other devices after a partial failure.
    """
    errors, off, idle = list(errors), [], False
    if bus is not None:
        for servo in reversed(ALL):
            try:
                _torque_off(bus, servo)
                off.append(servo)
            except (ArmError, OSError) as exc:
                errors.append(f'STS {servo}: {exc}')
    if link is not None:
        try:
            _idle_shoulder(link)
            idle = True
        except (ArmError, OSError) as exc:
            errors.append(f'J1: {exc}')
    return _release_result(off, idle, errors)


def release_only(can, sts):
    """Open bare adapters after parking. Never run Motors._wake or engage."""
    if can == sts == 'demo':
        return _release_result(ALL, True)
    with ExitStack() as ports:
        bus, link, errors = None, None, []
        try:
            wire = ServoPort(sts, 1_000_000)
            ports.callback(wire.close)
            bus = ServoBus(wire)
        except (ArmError, OSError) as exc:
            errors.append(f'STS: {exc}')
        try:
            link = CANable(can, 500_000)
            ports.callback(link.close)
        except (ArmError, OSError) as exc:
            errors.append(f'J1: {exc}')
        return _release_all(bus, link, errors)


def _release_report(result):
    phase = 'released' if result['ok'] else 'release_incomplete'
    note = ('All seven servo torque registers read off and the shoulder reports idle.'
            if result['ok'] else 'Release incomplete. Keep the arm supported. '+' '.join(result['errors']))
    return dict(state=dict(phase=phase, note=note, sampled_ms=time.monotonic_ns()//1_000_000),
                release_all=result)


def PARK(pose):
    """Get up if the arm is low. Lift forward and then sideways, away from the post and table. Open the elbow before the
    twist can turn it towards the post. Sink there, fold the elbow and come in where it balances."""
    up = RISE(pose)
    pose = up[-1] if up else pose
    lift = max(pose[0], 75)
    return (*up, (lift, *pose[1:]), (lift, -60, pose[2], 0, *REST[4:]), (lift, -60, REST[2], 0, *REST[4:]),
            (REST[0], -60, REST[2], 0, *REST[4:]), (REST[0], -60, *REST[2:]), REST)


def RISE(pose):
    """The first moves of a low arm. It swings out sideways: the clamp stands in its way forward.
    Over the table's edge it lifts forward instead. Just above the table it first bends the
    elbow to draw the hand straight up, because sideways it would scrape along the top."""
    if pose[0] > 45 or pose[1] < -45:
        return []
    if over_edge(pose):
        return [(75, *pose[1:])]
    out = pose[0], -60, *pose[2:3], 0, *pose[4:]
    if min(end[2] for link in links(pose)[2:4] for end in link) > TABLE+.1:
        return [(pose[0], -60, *pose[2:]), out]

    def bent(way):
        return [clip((pose[0], pose[1]-2.5*k, pose[2], pose[3]+way*5*k, *pose[4:])) for k in range(3, 12)]

    def drift(way):
        (x, y, _), (a, b, _) = (links(q)[2][1] for q in (pose, bent(way)[-1]))
        return math.hypot(x-a, y-b)
    return [*bent(min((-1, 1), key=drift)), out]


class Motors:
    """All seven motors. Every method raises ArmError if the arm's state is in doubt."""
    def __init__(self, can, sts):
        self.link = self.wire = None
        self.shoulder = Feedback(1)
        self.actual, self.gap, self.grip = list(STILL), 0., 0.
        self.jaws_at, self.short, self.squeeze = 0, 0, SQUEEZE_TORQUE
        self.health = {i: dict(load=0, volts=None, temperature=None) for i in ALL}
        self.silent, self.poor = dict.fromkeys(ALL, 0), dict.fromkeys(ALL, 0)
        self.turn = 0
        self.powered = False
        try:
            self.wire = ServoPort(sts, 1_000_000)
            self.bus = ServoBus(self.wire)
            self.bus.scan(sorted(ALL))
            models = {i: unit.model for i, unit in self.bus.units.items()}
            if models != MODELS:
                missing = [name for name, servo in zip((*NAMES[1:], 'the gripper'), ALL) if servo not in models]
                raise ArmError(f'No reply from {", ".join(missing)}. Check the servo cables.' if missing else
                               'Expected STS3095 at IDs 1 and 2, STS3250 at ID 3 and STS3215 at IDs 4 to 7.')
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
            self.gap = from_jaws(self.bus.units[GRIPPER].position)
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
        # only unambiguous with the arm hanging. Parked with its elbow folded, it reads the
        # same as an arm that hangs, 45 degrees away from the truth.
        if woken and (abs(self.actual[0]) > 15 or abs(self.actual[3]) > 45):
            raise ArmError('After a power cycle the arm must hang straight down, elbow included, before it can start.')
        self._in_range(0)

    def _in_range(self, joint):
        low, high = LIMITS[joint]
        if not low-8 <= self.actual[joint] <= high+8:
            raise ArmError(f'{NAMES[joint]} reads {self.actual[joint]:.0f}°, outside {low}° to {high}°. '
                           'With torque off, turn the arm back by hand and let it hang.')

    def _set(self, servo, address, data):
        """Write a torque setting. Repeating one is harmless, and a single reply does get lost."""
        for last in (False, False, True):
            try:
                return self.bus._write(self.bus.units[servo], address, data)
            except ArmError:
                if last:
                    raise

    def engage(self):
        """Hold every joint exactly where it is."""
        self.send(self.actual, STILL, self.gap)
        for servo in (*WRIST, GRIPPER):
            self._set(servo, 48, split(self.squeeze if servo == GRIPPER else WRIST_TORQUE))
        self._set(TWIST, 26, [DEADBAND, DEADBAND])
        for servo in ALL:
            self._set(servo, 40, [1])
        self._limits(SHOULDER_AMPS, SHOULDER_SPEED)
        self.link.send(command(1, 0x0B, struct.pack('<I', 3), struct.pack('<I', 1)))
        time.sleep(.004)
        self.send(self.actual, STILL, self.gap)
        time.sleep(.004)
        self.link.send(state_frame(1, CLOSED_LOOP))
        self._hear(.35)
        if self.shoulder.state != CLOSED_LOOP:
            raise ArmError('The shoulder did not engage.')
        self.powered = True

    def send(self, pose, velocity, gap):
        self.grip = gap
        lead = clip([p+v*lag for p, v, lag in zip(pose, velocity, LAG)])
        data = []
        for servo, goal in (*((s, to_servo(s, angle)) for s, angle in zip(SERVOS, lead[1:])), (GRIPPER, to_jaws(gap))):
            # Acceleration and speed stay open: this loop shapes the motion.
            data += [servo, 0, *split(goal), 0, 0, *split(int(260*TICKS))]
        body = [0xfe, len(data)+4, 0x83, 41, 7, *data]
        self.wire.write(bytes([255, 255, *body, ~sum(body) & 255]))
        speed = max(-32, min(32, velocity[0]*TURNS))
        self.link.send(command(1, 0x0C, struct.pack('<f', to_turns(lead[0])), struct.pack('<hh', round(speed*1000), 0)))

    def poll(self):
        """Read the shoulder and the next two servos. Return the joints read, without the jaws."""
        self._hear()
        if self.powered:
            if self.shoulder.expired(time.monotonic()):
                raise ArmError('Shoulder feedback stopped.')
            if self.shoulder.state != CLOSED_LOOP:
                raise ArmError('The shoulder drive switched itself off.')
        turn, self.turn = self.turn, (self.turn+2) % len(ALL)
        return [i+1 for i in (turn, (turn+1) % len(ALL)) if self._read(ALL[i]) and ALL[i] != GRIPPER]

    def _read(self, servo):
        joint = ALL.index(servo)+1
        name = 'The gripper' if servo == GRIPPER else NAMES[joint]
        reply = self.bus._transact(servo, 2, [56, 10], 10, .012)
        if reply is None:
            self.silent[servo] += 1
            if self.silent[servo] >= 6:
                raise ArmError(f'{name} stopped answering. Check the servo cable.')
            return False
        self.silent[servo] = 0
        status, data = reply
        load = (data[4] | data[5] << 8) & 0x7ff
        load = (load & 0x3ff)/10*(-1 if load & 0x400 else 1)
        volts, hot, fault = data[6]/10, data[7], status | data[9]
        position = data[0] | data[1] << 8
        if servo == GRIPPER:
            self._grip(position)
        else:
            self.actual[joint] = from_servo(servo, position)
        self.health[servo] = dict(load=load, volts=volts, temperature=hot)
        # A single odd sample occurs in practice. Act on three in a row.
        self.poor[servo] = self.poor[servo]+1 if fault or hot >= HOT or volts < LOW_VOLTS else 0
        if self.poor[servo] >= 3:
            raise ArmError(f'{name}: {volts} V, {hot} °C, fault 0x{fault:02X}.')
        return True

    def _grip(self, position):
        self.gap = from_jaws(position)
        moving = abs(position-self.jaws_at) > GRIP_STILL
        self.jaws_at = position
        self.short = 0 if moving or abs(self.gap-self.grip) < GRIP_ERROR else self.short+1
        torque = SQUEEZE_TORQUE if self.short >= GRIP_TICKS else GRIP_TORQUE
        if self.powered and torque != self.squeeze and self.bus._transact(GRIPPER, 3, [48, *split(torque)], 0, .012):
            self.squeeze = torque

    def load(self, joint):
        return self.health[SERVOS[joint-1]]['load'] if joint else 0

    def freeze(self):
        """Hold the measured pose and the present grip, on whichever buses still work."""
        for part in (lambda: self.send(self.actual, STILL, self.grip),
                     lambda: self.link.send(command(1, 0x0C, struct.pack('<f', self.shoulder.turns)))):
            try:
                part()
            except (ArmError, TypeError, AttributeError, struct.error):
                pass

    def release(self):
        """Let go of the parked arm, except for the elbow, which would unfold."""
        for servo in ALL:
            if servo != ELBOW:
                self._set(servo, 40, [0])
        self.link.send(state_frame(1, IDLE))
        self.powered = False
        self._hear(.15)

    def release_all(self):
        return _release_all(self.bus, self.link)

    def close(self):
        for port in (self.link, self.wire):
            if port:
                port.close()


class DemoMotors:
    """The same interface over an arm that trails its command slightly."""
    def __init__(self, *_):
        self.actual, self.powered, self.goal = [38., -3., 1., 104., 30., -47., 0.], False, None
        self.turn, self.health, self.stuck, self.gap = 0, {}, None, 0.

    def engage(self):
        self.goal, self.powered = self.actual[:], True

    def send(self, pose, velocity, gap):
        self.goal, self.gap = list(pose), gap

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

    def release_all(self):
        self.powered = False
        return _release_result(ALL, True)

    def close(self):
        pass


class Mirror:
    def __init__(self, motors, *, holding=False):
        self.motors = motors
        if holding and clip(motors.actual) != list(motors.actual):
            raise ArmError('Measured pose is outside the manual limits. Check the arm.')
        motors.engage()
        self.tracker = Tracker(motors.actual)
        self.phase, self.note = 'holding' if holding else 'joining', ''
        self.rise = [] if holding else RISE(motors.actual)
        self.gesture, self.until, self.sampled_ms = None, 0., 0
        self.direct = holding
        self.frame = self.frame_at = None
        self.stages, self.smoothed_at = None, 0.
        self.stuck = 0
        self.route, self.over, self.strained = [list(motors.actual)] if holding else [], [0]*7, [0]*7
        self.error, self.target = 0., list(motors.actual)
        self.gap = self.wanted = motors.gap

    def pose(self, degrees, speeds, at, gap):
        if self.direct:
            return
        self.frame, self.frame_at = (list(degrees), list(speeds)), at
        if self.phase in ('joining', 'mirroring'):
            self.wanted = gap

    def hold(self):
        self.gesture = None
        self.wanted = self.gap
        if self.phase in ('joining', 'mirroring', 'parking', 'manual'):
            self.phase, self.route = 'holding', [self.tracker._braking(self.tracker.velocity)]

    def begin_manual(self, gesture, until, axis=None):
        if self.phase != 'holding' or self.gesture:
            raise ArmError('Wait for the arm to hold before steering.')
        self.gesture, self.until, self.direct = gesture, until, True
        # Encoders can differ from the holding command under load. Preserve
        # that command on unselected axes instead of re-zeroing on each jog.
        self.manual_axis = axis
        self.anchor = self.tracker._braking(self.tracker.velocity)
        self.anchor_gap = self.gap
        self.rise, self.note, self.stages, self.stuck = [], '', None, 0
        self.frame = self.frame_at = None

    def manual(self, gesture, q, gap, until, now):
        # Check the original server deadlines here too. Queued IPC messages
        # cannot restart a gesture after a worker stall or a lost parent.
        if not self.gesture or self.gesture != gesture:
            return
        if now >= min(self.until, until):
            self.hold()
            return
        if self.phase != 'manual':
            self.reference = [*self.tracker.pose, self.gap]
            self.remaining = [MANUAL_RAMP]*len(self.reference)
        if self.manual_axis is not None:
            q = [v if i == self.manual_axis else self.anchor[i] for i, v in enumerate(q)]
            if self.manual_axis != 7:
                gap = self.anchor_gap
        previous = (*self.target, self.wanted)
        self.until, self.phase = until, 'manual'
        self.target = clip([clamp(v, a-MANUAL_DEGREES, a+MANUAL_DEGREES)
                            for v, a in zip(q, self.motors.actual, strict=True)])
        measured = self.motors.gap
        self.wanted = clamp(gap, max(0, measured-MANUAL_GAP), min(JAWS_OPEN, measured+MANUAL_GAP))
        # Identical packets renew the watchdog, never restart a ramp.
        for i, end in enumerate((*self.target, self.wanted)):
            if end != previous[i]:
                self.remaining[i] = MANUAL_RAMP

    def _manual_step(self, dt):
        """Interpolate to the latest bounded goal, never predict beyond it."""
        for i, (current, end) in enumerate(zip((*self.tracker.pose, self.gap), (*self.target, self.wanted))):
            # A retreat or reversal discards any still-pending travel in
            # the old direction. Tracker handles braking and clearance.
            start = clamp(self.reference[i], min(current, end), max(current, end))
            left = self.remaining[i]
            self.reference[i] = end if dt >= left else start+(end-start)*dt/left
            self.remaining[i] = max(0., left-dt)
        return self.reference[:-1], self.reference[-1]

    def resume(self):
        if self.phase == 'holding' and not self.gesture:
            if self.direct:
                # Only an explicit simulator task can request this route.
                self.direct, self.rise = False, RISE(self.tracker.pose)
                self.frame = self.frame_at = self.stages = None
            self.phase = 'joining'

    def park(self, until=math.inf):
        if self.phase in ('joining', 'mirroring', 'holding') and not self.gesture:
            self.phase, self.route, self.stuck = 'parking', list(PARK(self.tracker.pose)), 0
            self.park_until, self.note = until, ''
            self.wanted, self.rise = 0., []

    def park_heartbeat(self, until, now):
        # A delayed packet cannot revive an expired route, even if the worker
        # drains several queued heartbeats before the next servo tick.
        if self.phase == 'parking' and now < self.park_until:
            self.park_until = until

    def _stuck(self):
        """Whether the clearance has kept the arm still for half a second."""
        still = self.tracker.blocked and max(map(abs, self.tracker.velocity)) < 1
        self.stuck = self.stuck+1 if still else 0
        return self.stuck > 50

    def _smooth(self, target, now):
        """The simulated pose and its speed without their jitter, 2*SMOOTH seconds late."""
        if self.stages is None:
            self.stages = target[:], target[:]
        else:
            k = 1-math.exp(-(now-self.smoothed_at)/SMOOTH)
            first = [a+k*(b-a) for a, b in zip(self.stages[0], target)]
            self.stages = first, [a+k*(b-a) for a, b in zip(self.stages[1], first)]
        self.smoothed_at = now
        first, second = self.stages
        return second, [(a-b)/SMOOTH for a, b in zip(first, second)]

    def _target(self, now):
        if self.phase == 'parking' and now >= self.park_until:
            self.hold()
            self.note = 'Park interrupted. The arm is holding.'
        if self.gesture and now >= self.until:
            self.hold()
        if self.phase == 'manual':
            return self.target, STILL, SLOW
        if self.phase in ('joining', 'mirroring'):
            if self.frame is None or now-self.frame_at > STALE:
                self.phase, self.note, self.stages = 'joining', 'Waiting for the simulator.', None
                self.wanted = self.gap
                return self.tracker._braking(self.tracker.velocity), STILL, SLOW
            self.note = ''
            if self.rise:
                if max(abs(a-b) for a, b in zip(self.rise[0], self.tracker.pose)) < 5 or self._stuck():
                    self.stuck = 0
                    self.rise.pop(0)
                if self.rise:
                    return self.rise[0], STILL, SLOW
            pose, speeds = self.frame
            age = max(0, min(.05, now-self.frame_at))
            target, speeds = self._smooth([p+v*age for p, v in zip(pose, speeds)], now)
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
        # _target resolves stop and expiry before interpolation. Holding,
        # parking and simulator trajectories bypass the manual ramp entirely.
        goal, gap = self._manual_step(dt) if self.phase == 'manual' else (target, self.wanted)
        self.tracker.step(goal, moving, dt, speed)
        if self.phase != 'holding' and not self.rise:
            step = GRIP_SPEED*speed*dt
            self.gap = clamp(gap, max(0, self.gap-step), min(JAWS_OPEN, self.gap+step))
        self.motors.send(self.tracker.pose, self.tracker.velocity, self.gap)
        self._check(self.motors.poll())
        self.sampled_ms = time.monotonic_ns() // 1_000_000
        self.target = target
        self.error = max(abs(a-b) for a, b in zip(self.motors.actual, target))
        return True

    def state(self):
        digits = lambda values: [round(v, 2) for v in values]
        return dict(phase=self.phase, note=self.note, sampled_ms=self.sampled_ms, gesture=self.gesture,
                    target=digits(self.target), command=digits(self.tracker.pose), actual=digits(self.motors.actual),
                    error=round(self.error, 1), gap_mm=round(self.motors.gap*1000, 1), blocked=self.tracker.blocked, health=self.motors.health,
                    clearance_mm=round(clearance(self.motors.actual)*1000))


def run(can, sts, source=None, out=sys.stdout, *, holding=False, release=False):
    def say(**message):
        out.write(json.dumps(message, allow_nan=False)+'\n')
        out.flush()

    releasing = release
    motors = mirror = None
    try:
        if release:
            say(**_release_report(release_only(can, sts)))
            return
        source = sys.stdin.fileno() if source is None else source
        motors = (DemoMotors if can == 'demo' else Motors)(can, sts)
        mirror = Mirror(motors, holding=holding)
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
                    if message.get('do') == 'release_all':
                        if (mirror.phase != 'holding' or mirror.gesture or
                                max(map(abs, mirror.tracker.velocity)) >= .5):
                            say(state=mirror.state(), release_all=_release_result(
                                errors=['Stop and wait for the arm to hold before releasing torque.']))
                            continue
                        # Terminal on success AND failure. Never issue a new
                        # goal (including freeze) after any torque-off attempt.
                        releasing = True
                        say(**_release_report(motors.release_all()))
                        return
                    if message.get('do') == 'begin_manual':
                        mirror.begin_manual(message['gesture'], message['until'], message.get('axis'))
                    elif message.get('do') == 'manual':
                        mirror.manual(message['gesture'], message['q'], message['gap'], message['until'], time.monotonic())
                    elif message.get('do') == 'park':
                        mirror.park(message.get('until', math.inf if can == 'demo' else 0.))
                    elif message.get('do') == 'park_heartbeat':
                        mirror.park_heartbeat(message['until'], time.monotonic())
                    elif 'q' in message:
                        mirror.pose(message['q'], message['v'], message['at'], message['gap'])
                    else:
                        dict(hold=mirror.hold, resume=mirror.resume)[message['do']]()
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
    except (ArmError, OSError) as exc:
        if releasing:
            say(**_release_report(_release_result(errors=[str(exc)])))
            return
        held = bool(motors and motors.powered)
        if held:
            motors.freeze()
        say(failed=str(exc)+(' The arm is holding its position.' if held else ''),
            state=mirror.state() if mirror else None)
    finally:
        if motors:
            motors.close()


if __name__ == '__main__':
    if sys.argv[3:] not in ([], ['--hold'], ['--release']):
        raise SystemExit('Expected CAN and STS adapters followed by --hold or --release.')
    run(sys.argv[1], sys.argv[2], holding='--hold' in sys.argv[3:], release='--release' in sys.argv[3:])
