"""Feetech STS servos on a Waveshare adapter. Ported from GEMS Bench 3.3 (Bus.swift, Transport.swift)."""
from dataclasses import dataclass
import time

from .serial_port import ArmError, Port

MODELS = {2569: 'STS3095', 2825: 'STS3250'}
BAUDS = (1_000_000, 500_000, 115_200, 57_600, 38_400)
NO_REPLY = 'No servos replied. Check external power, baud and unique IDs.'


def packet(servo, op, args=()):
    body = bytes([servo, len(args)+2, op, *args])
    return b'\xff\xff'+body+bytes([~sum(body) & 255])


def word(data, at):
    return data[at] | data[at+1] << 8


def split(n):
    return [n & 255, n >> 8 & 255]


class ServoPort(Port):
    def exchange(self, request, seconds):
        """Send one request. Return the matching status frame, or None. Never resends."""
        self.flush()
        self.write(request)
        deadline = time.monotonic()+seconds
        received = b''
        while chunk := self.read(deadline):
            received += chunk
            # Check every header, so a corrupt length cannot hide a later valid reply.
            for i in range(len(received)-5):
                end = i+received[i+3]+4
                frame = received[i:end]
                if (frame[:3] == request[:3] and received[i+3] >= 2 and end <= len(received)
                        and sum(frame[2:]) & 255 == 255 and frame != request):
                    return frame
            received = received[-258:]
        return None


@dataclass(frozen=True)
class Servo:
    id: int
    registers: bytes  # EEPROM 0...33, then live values at 40...66
    status: int

    model = property(lambda self: word(self.registers, 3))
    position = property(lambda self: word(self.registers, 56))
    goal = property(lambda self: word(self.registers, 42))
    low = property(lambda self: word(self.registers, 9))
    high = property(lambda self: word(self.registers, 11))
    torque = property(lambda self: self.registers[40])
    moving = property(lambda self: self.registers[66] != 0)
    stationary = property(lambda self: not self.moving and (word(self.registers, 58) & 0x7fff) == 0)
    identified = property(lambda self: self.registers[2] == 0 and self.model in MODELS
                          and self.registers[5] == self.id)
    # Phase bit 2 selects 1 or 50 encoder counts per second per speed unit.
    ticks_per_unit = property(lambda self: 1 if self.registers[18] & 4 else 50)

    @property
    def name(self):
        if self.model == 2825:
            return 'Forearm rotation'
        return {1: 'Shoulder', 2: 'Forearm'}.get(self.id, f'Servo {self.id}') if self.model == 2569 else f'Servo {self.id}'

    @property
    def issue(self):
        r = self.registers
        if not self.identified:
            return 'Unrecognised model or ID. Read only.'
        if error := self.status | r[65]:
            return f'Servo fault 0x{error:02X}. Check load, voltage and temperature.'
        if r[33] != 0 or r[30] != 1:
            return 'Requires position mode 0 and resolution 1.'
        if self.low >= self.high or self.high > 4095 or not self.low <= self.position <= self.high:
            return 'Outside single-turn position limits.'
        if r[64] != 0 or r[55] != 1:
            return 'Pending instruction or EEPROM unlocked. Power-cycle and rescan.'
        if self.torque > 1:
            return 'Unsupported torque mode.'
        if not max(60, r[15]) <= r[62] <= min(90 if self.model == 2569 else 120, r[14]):
            return 'Voltage outside bench range. Cut power and check the label.'
        if r[63] >= min(60, r[13]):
            return 'High temperature. Allow the joint to cool.'
        return None

    def check(self, original):
        if self.id != original.id or self.registers[:34] != original.registers[:34]:
            raise ArmError('Servo or settings changed. Scan again.')
        if self.issue:
            raise ArmError(self.issue)

    def snapshot(self, target):
        speed = (word(self.registers, 58) & 0x7fff)*self.ticks_per_unit*360/4096
        return dict(id=self.id, name=self.name, model=MODELS.get(self.model, f'Model 0x{self.model:04X}'),
                    offset=word(self.registers, 31), phase=self.registers[18],
                    position=self.position, low=self.low, high=self.high, speed=round(speed, 1),
                    torque=self.torque == 1, moving=self.moving, voltage=self.registers[62]/10,
                    temperature=self.registers[63], issue=self.issue, target=target)


class ServoBus:
    """Every method raises ArmError on anything it cannot confirm. Nothing is repeated."""
    poll_seconds = .12

    def __init__(self, wire):
        self.wire, self.units, self.targets = wire, {}, {}
        self.message = 'Scanning.'

    def close(self):
        self.wire.close()

    def _transact(self, servo, op, args, count=0, seconds=.09):
        request = packet(servo, op, args)
        frame = self.wire.exchange(request, seconds)
        if frame is None:
            return None
        if (len(frame) != count+6 or frame[:3] != request[:3] or frame[3] != count+2
                or sum(frame[2:]) & 255 != 255 or frame == request):
            raise ArmError(f'Invalid reply from ID {servo}. Isolate the servo and check IDs.')
        return frame[4], frame[5:-1]

    def _read(self, servo, start, count):
        reply = self._transact(servo, 2, [start, count], count)
        if reply is None:
            raise ArmError(f'No reply from ID {servo}. Check power and connections, then rescan.')
        return reply

    def _write(self, servo, address, data):
        level = servo.registers[8]
        reply = self._transact(servo.id, 3, [address, *data], seconds=.09 if level else .022)
        if reply and reply[0]:
            raise ArmError(f'Write fault at ID {servo.id} (0x{reply[0]:02X}). Check the joint.')
        if reply is None and level:
            raise ArmError('No write acknowledgement. The command may have run. '
                           'Support the arm and check before rescanning.')

    def inspect(self, servo):
        flags, settings = self._read(servo, 0, 34)
        live_flags, live = self._read(servo, 40, 27)
        return Servo(servo, settings+bytes(6)+live, flags | live_flags)

    def scan(self, ids=range(11)):
        # Read the model instead of a ping: a ping reply with a voltage error
        # can be identical to a local echo of the request.
        self.units = {i: self.inspect(i) for i in ids if self._transact(i, 2, [3, 2], 2, .036) is not None}
        if not self.units:
            raise ArmError(NO_REPLY)
        self.message = 'Online IDs '+', '.join(map(str, self.units))+'.'

    def poll(self):
        for i, old in self.units.items():
            unit = self.inspect(i)
            if unit.registers[:34] != old.registers[:34]:
                raise ArmError('Servo identity or configuration changed. Scan again.')
            if unit.issue or not unit.torque:
                self.targets.pop(i, None)
            self.units[i] = unit

    def command(self, action, servo, data, allowed, *, drive=None):
        unit = self.units.get(servo) if type(servo) is int else None
        if unit is None:
            return 'Unknown servo ID.'
        if action == 'move':
            target, speed, ramp = (data.get(k) for k in ('target', 'speed', 'acceleration'))
            if unit.issue:
                return unit.issue
            if (any(type(v) is not int for v in (target, speed, ramp)) or not unit.low <= target <= unit.high
                    or not 1 <= speed <= 210 or not 1 <= ramp <= 254):
                return 'Provide a valid STS target, speed and acceleration.'
            # A slider that matches the feedback must not enable torque.
            if target == self.targets.get(servo, unit.position):
                return None
            if not allowed():
                return 'Command expired.'
            self.units[servo] = self._move(unit, target, speed, ramp, allowed, data.get('follow'),
                                           data.get('bounds'), drive)
            self.targets[servo] = target
            self.message = f'ID {servo} confirmed its goal.'
        elif action == 'release':
            if not unit.identified or unit.torque != 1:
                return 'Check the servo ID and torque state.'
            self.units[servo] = self._release(unit)
            self.targets.pop(servo, None)
            self.message = f'ID {servo} reports torque off.'
        else:
            return 'Unknown STS action.'
        return None

    def temporary_offset(self, servo, offset, allowed):
        # Only called with the fixed profile offset. Address 55 stays locked.
        # Do not write torque, a goal or a calibration-to-midpoint command.
        current = self.inspect(servo.id)
        current.check(servo)
        r = current.registers
        if (current.torque or not current.stationary or current.position != servo.position
                or r[55] != 1 or r[8] != 1 or word(r,31) != 0 or not 0 < offset < 2048):
            return 'Check the unloaded servo and EEPROM lock.'
        if not allowed():
            return 'Command expired.'
        expected = bytearray(r[:34])
        expected[31:33] = bytes(split(offset))
        self._write(current, 31, split(offset))
        time.sleep(.012)
        after = self.inspect(servo.id)
        if (after.registers[:34] != expected or after.issue or after.torque or not after.stationary
                or after.position != (current.position-offset) % 4096):
            raise ArmError('Could not verify temporary position offset. Check power and calibration.')
        self.units[servo.id] = after
        return None

    def _move(self, old, target, speed, ramp, allowed, follow, bounds, drive=None):
        # The full-bus poll validated old against the reviewed reading. A goal
        # write can energize the servo even before an explicit torque write.
        def check_drive(live):
            if drive is None:
                return
            expected, lead = drive
            if (live.torque != old.torque or not bounds[0] <= target <= bounds[1]
                    or abs(target-live.position) > lead or abs(expected-live.position) > lead
                    or not live.torque and (live.position != expected or not live.stationary)
                    or live.torque and (live.goal != self.targets.get(live.id)
                                        or abs(live.goal-live.position) > lead+4)):
                raise ArmError('Servo changed before the slider command. Check the arm.')

        current = self.inspect(old.id)
        current.check(old)
        check_drive(current)
        if bounds and not bounds[0] <= current.position <= bounds[1]:
            raise ArmError('Servo outside marked travel.')
        if current.torque != old.torque:
            raise ArmError('Torque state changed. Check and rescan.')
        # A poll or an external torque loss can occur between the parent's
        # follow decision and this worker's write. Do not silently re-engage.
        if follow is not None:
            if bool(current.torque) != follow['torque']:
                raise ArmError('Servo torque changed. Check and rescan.')
            if abs(target-current.position) > follow['step']:
                raise ArmError('Servo moved outside the follow step. Check and rescan.')
        # Never send zero: its meaning depends on the firmware.
        units = max(1, int(speed*4096/360/current.ticks_per_unit+(0 if follow or bounds else .5)))
        payload = bytes([ramp, *split(target), 0, 0, *split(units)])

        def readback():
            live = self.inspect(current.id)
            live.check(current)
            if bounds and not bounds[0] <= live.position <= bounds[1]:
                raise ArmError('Servo outside marked travel.')
            if live.registers[41:48] != payload:
                raise ArmError('Could not confirm the new goal. Check the arm before retrying.')
            return live

        if not allowed():
            raise ArmError('Command expired before it was sent.')
        self._write(current, 41, payload)
        # Some firmware enables torque on a goal write. Enable it separately only
        # if it was off before and the exact goal has been read back.
        after = readback()
        if not after.torque:
            if current.torque:
                raise ArmError('Torque dropped during motion. Check the joint.')
            check_drive(after)
            if not allowed():
                raise ArmError('Command expired before torque was enabled.')
            self._write(after, 40, [1])
            after = readback()
            if after.torque != 1:
                raise ArmError('Could not confirm torque. Check the joint.')
        return after

    def _release(self, old):
        current = self.inspect(old.id)
        if not current.identified or current.model != old.model or current.torque != 1:
            raise ArmError('Torque state or servo identity changed. Check and rescan.')
        self._write(current, 40, [0])
        after = self.inspect(current.id)
        if not after.identified or after.model != current.model or after.torque:
            raise ArmError('Release unconfirmed. Support the mechanism and check power.')
        return after

    def snapshot(self):
        return dict(message=self.message,
                    units=[unit.snapshot(self.targets.get(i)) for i, unit in self.units.items()])
