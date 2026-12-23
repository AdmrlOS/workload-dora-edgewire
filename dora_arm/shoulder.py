"""SteadyWin GIM6010-8 shoulder: CAN Simple through a CANable 2.

Ported from GEMS Bench 3.3 (CANLink.swift, GDS.swift, GIMSession.swift).
Positions on the wire are rotor turns. The 8:1 gearbox gives 45 output degrees per turn.
"""
import math
import re
import struct
import time

from .serial_port import ArmError, Port

RATES = {125_000: 'S4', 250_000: 'S5', 500_000: 'S6', 1_000_000: 'S8'}
VERSIONS = (b'16e7497-dirty github.com/normaldotcom/canable2.git',
            b'b158aa7 github.com/normaldotcom/canable2.git')
MAX_TURNS = 1_000_000
IDLE, CLOSED_LOOP = 1, 8
_FRAME = re.compile(rb't([0-7][0-9A-Fa-f]{2})([0-8])((?:[0-9A-Fa-f]{2})*)')


class CANable:
    """Classic 11-bit data frames as (id, data). The adapter confirms no transmission."""
    def __init__(self, path, bitrate):
        self.port, self.partial, self.lines, self.dropping = Port(path, 115_200), b'', [], False
        try:
            # Never send a bare CR: this firmware can repeat its last transmission.
            # Configure off the bus, disable automatic retries and check V before joining.
            self.port.write(f'C\r{RATES[bitrate]}\rM0\rA0\rV\r'.encode())
            self._check_version(.6)
            self.port.write(b'O\r')
        except ArmError:
            self.port.close()
            raise

    def _check_version(self, seconds):
        deadline = time.monotonic()+seconds
        while (line := self._line(deadline)) is not None:
            if line in VERSIONS:
                return
        raise ArmError('The CANable did not confirm firmware b158aa7. Check the adapter and reconnect.')

    def close(self):
        if self.port.fd < 0:
            return
        try:
            # Closing right after a write can discard it. A reply to V shows C was handled.
            self.port.write(b'C\rV\r')
            self._check_version(.06)
        except ArmError:
            pass
        self.port.close()

    def send(self, frame):
        can_id, data = frame
        self._write(f't{can_id:03X}{len(data)}{data.hex().upper()}\r'.encode())

    def request_j1_count(self):
        """Node 1, Get_Encoder_Count, classic remote frame, no data payload."""
        self._write(b'r02A8\r')

    def _write(self, line):
        try:
            self.port.write(line)
        except ArmError:
            # Never append a close command to a partly written frame.
            self.port.close()
            raise

    def receive(self):
        while (line := self._line(0, immediate=True)) is not None:
            match = _FRAME.fullmatch(line)
            if match and len(match[3]) == 2*int(match[2]):
                return int(match[1], 16), bytes.fromhex(match[3].decode())
        return None

    def _line(self, deadline, immediate=False):
        while not self.lines:
            chunk = self.port.read(deadline, immediate)
            if not chunk:
                return None
            if b'\a' in chunk:
                raise ArmError('CANable rejected an SLCAN command.')
            *lines, self.partial = (self.partial+chunk).split(b'\r')
            if lines and self.dropping:
                lines, self.dropping = lines[1:], False
            self.lines = [line for line in (raw.lstrip(b'\n') for raw in lines) if 0 < len(line) <= 160]
            if len(self.partial) > 160:
                self.partial, self.dropping = b'', True
        return self.lines.pop(0)


def command(node, code, first, second=bytes(4)):
    return node << 5 | code, first+second


def _float(value):
    return struct.pack('<f', value)


def state_frame(node, state):
    return command(node, 0x07, struct.pack('<I', state))


def speed_frame(node, dps):
    return command(node, 0x11, _float(dps/45))


def ramp_frame(node, dps2):
    return command(node, 0x12, _float(dps2/45), _float(dps2/45))


def goal_frame(node, turns):
    return command(node, 0x0C, _float(turns))  # Both feedforwards stay zero.


class Feedback:
    """Validated periodic heartbeat and encoder samples of one node."""
    def __init__(self, node):
        self.node = node
        self.turns = self.speed = self.voltage = self.state = self.fault = None
        self.heartbeat_at = self.encoder_at = self.life = None
        self.heartbeats = self.encoders = 0
        self.counts_life = False
        self.latest = 0

    def expired(self, now):
        return bool(self.heartbeat_at is not None and now >= self.heartbeat_at+.6 or
                    self.encoder_at is not None and now >= self.encoder_at+.25)

    def fresh(self, now):
        """Freshness only. Callers also check the fault and state."""
        return now >= self.latest and self.heartbeats >= 2 and self.encoders >= 2 and not self.expired(now)

    def _modern(self, data, now):
        # Firmware before 0.5.12 has three error booleans in bytes 5-7. Later
        # versions have flags in byte 5 and a counter in byte 7. Assume the
        # counter only after a value that the older layout cannot produce.
        return self.counts_life and not self.expired(now) or data[5] > 1 or data[7] & 0x7e != 0

    def ingest(self, code, data, now):
        """Return False for a malformed or implausible sample, which must not refresh anything."""
        if len(data) != 8 or now < self.latest:
            return False
        first, second = struct.unpack('<ff', data)
        if code == 0x01:
            valid = 1 <= data[4] <= 13 and not data[5] & 0x70 and (self._modern(data, now) or data[6] <= 1)
        elif code == 0x09:
            valid = math.isfinite(first) and math.isfinite(second) and abs(first) <= MAX_TURNS and abs(second) <= 1000
        else:
            valid = math.isfinite(first) and math.isfinite(second) and 0 < first <= 100 and abs(second) <= 200
        if not valid:
            return False
        if self.expired(now):
            self.__init__(self.node)
        self.latest = now
        if code == 0x01:
            self._heartbeat(data, now)
        elif code == 0x09:
            self.turns, self.speed, self.encoder_at = first, second*45, now
            self.encoders = min(2, self.encoders+1)
        else:
            self.voltage = first
        return True

    def _heartbeat(self, data, now):
        error, flags, life = struct.unpack('<I', data[:4])[0], data[5], data[7]
        self.counts_life = self._modern(data, now)
        if self.counts_life and self.life is not None and life != self.life+1 & 255:
            self.heartbeats = 0  # Require a continuous pair again after a loss or repeat.
        self.life, self.state = life, data[4]
        legacy = not self.counts_life
        self.fault = (f'Axis fault 0x{error:08X}' if error else
                      'Motor fault' if flags & 1 else
                      'Encoder fault' if flags & 2 or legacy and data[6] else
                      'Controller fault' if flags & 4 or legacy and life & 1 else
                      'System fault' if flags & 8 else None)
        self.heartbeat_at = now
        self.heartbeats = min(2, self.heartbeats+1)


class Shoulder:
    """Telemetry checks and commands for one node, all run in order by one thread."""
    poll_seconds = .033

    def __init__(self, link, clock=time.monotonic, sleep=time.sleep):
        self.link, self.clock, self.sleep = link, clock, sleep
        self.seen, self.rejected, self.choice = {}, {}, None
        self.started = self.last = None
        self.requested = 0
        self.draining = False
        self.nodes, self.node, self.feedback, self.fresh = [], None, None, False
        self._stop_counts()
        self._monitor()

    def close(self):
        self.link.close()

    def _monitor(self, notice=None):
        self.phase, self.origin, self.sent, self.notice = 'monitor', None, 0, notice
        self.limits = dict(speed=0, ramp=0)

    active = property(lambda self: self.phase == 'control' and self.fresh
                      and self.feedback.state == CLOSED_LOOP and not self.feedback.fault)

    @property
    def estimate_unavailable(self):
        # A cold GDS68 can send an all-zero pair indefinitely despite a
        # changing shadow count. Even a genuine zero at rest is ambiguous.
        f = self.feedback
        return bool(self.fresh and f.state == IDLE and f.turns == 0 and f.speed == 0)

    def _stop_counts(self):
        self.reading_counts = False
        self.count_sent = self.count_at = self.count_pair = self.count_gap = None
        self.next_count = 0

    def _can_read_counts(self):
        return (self.phase == 'monitor' and self.nodes == [1] and self.node == 1
                and self.estimate_unavailable and not self.feedback.fault
                and self.feedback.counts_life and hasattr(self.link, 'request_j1_count'))

    def _poll_counts(self, now):
        # Opt in only. Never feed a powered drive's watchdog with periodic
        # reads. A dropped reply in an established stream invalidates the
        # displayed pair. Allow one new read only after a new idle heartbeat
        # AND a new zero estimate. Never retry a first or consecutive miss.
        if not self.reading_counts:
            return
        if not self._can_read_counts():
            self._stop_counts()
            return
        if self.count_sent is not None and now-self.count_sent >= .15:
            if self.count_at is None:
                self._stop_counts()
                return
            self.count_gap = now
            self.count_at = self.count_pair = self.count_sent = None
        if self.count_gap is not None:
            if now-self.count_gap >= .6:
                self._stop_counts()
                return
            if min(self.feedback.heartbeat_at, self.feedback.encoder_at) <= self.count_gap:
                return
            self.count_gap = None
        if self.count_sent is None and now >= self.next_count:
            self.link.request_j1_count()
            self.count_sent = now
            self.next_count = now+.1

    @property
    def can_hold(self):
        f = self.feedback
        return bool(self.phase == 'monitor' and self.fresh and f.state == IDLE and not f.fault
                    and f.turns != 0 and abs(f.speed) < 1 and abs(f.turns) < MAX_TURNS-10)

    @property
    def can_idle(self):
        return self.fresh and self.phase in ('control', 'monitor') and self.feedback.state == CLOSED_LOOP

    def _update(self, now):
        self.nodes = sorted(self.seen)
        self.node = self.choice if self.choice is not None else self.nodes[0] if len(self.nodes) == 1 else None
        f = self.feedback = self.seen.get(self.node)
        self.fresh = bool(f and f.fresh(now))
        if self.phase == 'monitor':
            return
        if not self.fresh or f.fault:
            self._monitor('Feedback interrupted. Check torque and driver state before taking control again.')
        elif self.phase == 'control':
            if f.state != CLOSED_LOOP:
                self._monitor('Closed loop ended. Check the joint before engaging again.')
        elif now-self.requested > 1.2:
            self._monitor('State change unconfirmed. Check the motor. No automatic retry.')
        elif f.heartbeat_at > self.requested:
            if self.phase == 'enabling' and f.state == CLOSED_LOOP:
                self.phase = 'control'
            elif self.phase == 'releasing' and f.state == IDLE:
                self._monitor()

    def poll(self):
        """Read everything received. Return whether the feedback is good enough to act on."""
        now = self.clock()
        if self.started is None:
            self.started = now
        # After a stall, old frames can be queued. Drop them and reacquire both signals.
        discard = self.last is not None and now-self.last >= .25 or self.draining
        self.last = now
        count = 0
        while count < 256 and (frame := self.link.receive()) is not None:
            count += 1
            node, code = frame[0] >> 5, frame[0] & 31
            if frame[0] == 0x02A and self.count_sent is not None and not discard:
                if len(frame[1]) == 8 and 0 <= now-self.count_sent < .15:
                    shadow, single = struct.unpack('<ii', frame[1])
                    if single >= 0:
                        self.count_pair = shadow, single
                        self.count_at, self.count_sent = now, None
                continue
            if discard or node > 62 or code not in (0x01, 0x09, 0x17):
                continue
            f = self.seen.get(node) or Feedback(node)
            if not f.ingest(code, frame[1], now):
                if code == 0x01:
                    self.rejected[node] = now
                continue
            if code == 0x01:
                self.rejected.pop(node, None)
            if self.reading_counts and (node != 1 or not f.fresh(now) or f.fault or
                                        f.state != IDLE or f.turns != 0 or f.speed != 0):
                self._stop_counts()
            if f.heartbeat_at is not None or f.encoder_at is not None:
                self.seen[node] = f
            # A second heartbeat in one batch must not hide a fault in the first.
            if node == self.choice and self.phase != 'monitor' and (
                    not f.fresh(now) or f.fault or self.phase == 'control' and f.state != CLOSED_LOOP):
                self._monitor('Feedback or closed loop interrupted. Check the joint before engaging again.')
        self.draining = count == 256
        if discard or self.draining:
            self.seen.clear()
            self.rejected.clear()
            if self.phase != 'monitor':
                self._monitor('Telemetry interrupted. Verify torque at the joint.')
            self.started = now
        self._update(now)
        self._poll_counts(now)
        return not discard and not self.draining

    def _send(self, frames, allowed):
        for i, frame in enumerate(frames):
            if i:
                self.sleep(.004)
            if not allowed():
                return False
            self.link.send(frame)
        return True

    def command(self, action, node, data, allowed):
        ready = self.poll()
        if type(node) is not int or node != self.node and action != 'select':
            return 'Select the node first.'
        if not ready:
            return 'Telemetry interrupted. Wait for feedback.'
        if not allowed():
            return 'Command expired.'
        if action == 'read_counts':
            if self.reading_counts or not self._can_read_counts():
                return 'J1 count reads require one idle node with fresh zero estimates.'
            self.reading_counts = True
            self._poll_counts(self.clock())
        elif action == 'select':
            if self.phase != 'monitor' or node not in self.nodes:
                return 'Select a detected node while monitoring.'
            self.choice = node
            self._monitor()
            self._update(self.clock())
        elif action == 'idle':
            if not self.can_idle:
                return 'Select a node in closed loop.'
            self.choice = node
            if not self._send([state_frame(node, IDLE)], allowed):
                return 'Command expired.'
            self.phase, self.notice, self.requested = 'releasing', None, self.last
        elif action in ('hold', 'move'):
            speed, ramp = data.get('speed'), data.get('acceleration')
            if type(speed) is not int or type(ramp) is not int or not 1 <= speed <= 720 or not 10 <= ramp <= 6000:
                return 'Provide a valid speed and acceleration.'
            if bounds := data.get('bounds'):
                if not self.fresh or not bounds[0] <= self.feedback.turns <= bounds[1]:
                    return 'Shoulder outside marked travel.'
                if action == 'move':
                    if self.origin is None or not bounds[0] <= self.origin+data['target']/450 <= bounds[1]:
                        return 'Target outside marked travel.'
                    if data.get('follow') and abs(data['target']-(self.feedback.turns-self.origin)*450) > data['follow']['step']+0.5:
                        return 'Shoulder moved outside the follow step.'
            return (self._hold if action == 'hold' else self._move)(node, data.get('target'), speed, ramp, allowed)
        else:
            return 'Unknown CAN action.'
        return None

    def _hold(self, node, _, speed, ramp, allowed):
        if not self.can_hold:
            return 'Select a healthy, stationary idle node.'
        here = self.feedback.turns
        self.choice = node
        if not self._send([speed_frame(node, speed), ramp_frame(node, ramp),
                           command(node, 0x0B, struct.pack('<I', 3), struct.pack('<I', 5)),  # position, trapezoidal
                           goal_frame(node, here), state_frame(node, CLOSED_LOOP)], allowed):
            self._monitor('Setup cancelled. Check the driver state.')
            return 'Command expired.'
        self.phase, self.notice, self.requested = 'enabling', None, self.last
        self.origin, self.sent, self.limits = here, 0, dict(speed=speed, ramp=ramp)
        return None

    def _move(self, node, target, speed, ramp, allowed):
        """Target is in tenths of an output degree from the held pose."""
        if not self.active:
            return 'Hold the selected joint before moving it.'
        if type(target) is not int or not -1800 <= target <= 1800:
            return 'Provide a valid CAN target.'
        if target == self.sent:
            return None
        turns = self.origin+target/10/45
        if abs(turns) > MAX_TURNS:
            return 'Target outside the encoder range.'
        frames = []
        # Forget a limit until its frame and the goal are out, so an interrupted
        # command refreshes it on the next move.
        previous, self.limits = self.limits, dict(speed=0, ramp=0)
        if previous['speed'] != speed:
            frames.append(speed_frame(node, speed))
        if previous['ramp'] != ramp:
            frames.append(ramp_frame(node, ramp))
        if not self._send([*frames, goal_frame(node, turns)], allowed):
            return 'Command expired.'
        self.limits, self.sent = dict(speed=speed, ramp=ramp), target
        return None

    @property
    def message(self):
        f, now = self.feedback, self.last or 0
        if f and f.fault:
            return f.fault+' · Check the driver before continuing.'
        if self.notice:
            return self.notice
        if self.node is None and len(self.nodes) > 1:
            return 'Multiple nodes detected. Choose the shoulder node.'
        if not self.fresh:
            if now-(self.started or now) < 1.5:
                return 'Listening for heartbeats and encoder positions…'
            if any(now < at+.6 for at in self.rejected.values()):
                return 'Heartbeats arrived but could not be decoded. Check the driver firmware and protocol.'
            if f:
                return 'Incomplete feedback. Both a heartbeat and encoder positions are needed.'
            return 'No CAN feedback. Check motor power, bitrate, CAN H/L and termination.'
        if self.phase != 'monitor':
            return dict(enabling='Waiting for closed loop…', releasing='Waiting for idle…',
                        control='Closed loop')[self.phase]
        if self.estimate_unavailable:
            if self.reading_counts:
                return 'Idle · Direct counts only. Zero CAN estimate. Motion locked.'
            return 'Idle · Zero CAN estimate. Check encoder counts. Motion locked.'
        if self.can_hold:
            return 'Idle · Hold here engages torque. This pose becomes 0°.'
        if self.can_idle:
            return 'Already in closed loop. Support the joint before choosing Idle.'
        return 'Support the joint and let it settle.' if f.state == IDLE else f'Driver state {f.state} · Waiting for idle.'

    def snapshot(self):
        state = dict(message=self.message, nodes=self.nodes, node=self.node, can_hold=self.can_hold,
                     can_idle=self.can_idle, active=self.active, reading_counts=self.reading_counts, units=[])
        f = self.feedback
        if f:
            degrees = (f.turns-self.origin)*45 if f.turns is not None and self.origin is not None else 0
            state['units'].append(dict(
                id=self.node, name='Shoulder pitch', model='GIM6010-8', position=round(degrees*10),
                low=-1800, high=1800, speed=round(f.speed or 0, 1), torque=f.state == CLOSED_LOOP,
                moving=abs(f.speed or 0) >= 1, voltage=f.voltage and round(f.voltage, 1), temperature=None,
                issue=f.fault if self.fresh else self.message, turns=f.turns and round(f.turns, 4),
                target=self.sent if self.active else None))
            unit = state['units'][0]
            unit['estimate_unavailable'] = self.estimate_unavailable
            # Counts are observations only. Never substitute them for the
            # controller's rotor reference, a hold target or a taught limit.
            if self.count_at is not None and 0 <= self.clock()-self.count_at < .2 and self._can_read_counts():
                unit['shadow_count'], unit['count_in_cpr'] = self.count_pair
        return state
