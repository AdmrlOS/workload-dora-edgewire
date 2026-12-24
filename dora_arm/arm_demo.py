"""Simulated motors behind the same protocol as the real ones, for `make simulate` and the tests."""
import math
import struct
import time

from .servo_bus import packet, split, word
from .shoulder import CLOSED_LOOP, IDLE


class DemoServos:
    """Register banks of the seven servos. A goal is reached at once."""
    def __init__(self):
        self.banks = {}
        for servo, model, position in ((1, 2569, 1964), (2, 2569, 1320), (3, 2825, 2290),
                                       (4, 777, 2048), (5, 777, 2048), (6, 777, 2048), (7, 777, 4080)):
            r = bytearray(71)
            r[0:2], r[3:5], r[5], r[8] = b'\x03\x01', bytes(split(model)), servo, 1
            r[11:13], r[13:16], r[18], r[30], r[55] = bytes(split(4095)), bytes([70, 140, 40]), 4, 1, 1
            r[42:44] = r[56:58] = bytes(split(position))
            r[62], r[63] = 74, 24+servo
            self.banks[servo] = r

    def close(self):
        pass

    def exchange(self, request, _seconds):
        servo, op, args = request[2], request[4], request[5:-1]
        r = self.banks.get(servo)
        if r is None:
            return None
        if op == 2:
            return packet(servo, 0, r[args[0]:args[0]+args[1]])
        start = args[0]
        r[start:start+len(args)-1] = args[1:]
        if start == 41 or start == 40 and r[40]:
            r[40] = 1
            r[56:58] = r[42:44]
        return packet(servo, 0) if r[8] else None


class DemoDrive:
    """A shoulder drive that follows its trapezoidal trajectory."""
    def __init__(self, clock=time.monotonic):
        self.clock, self.last = clock, clock()
        self.node, self.state, self.fault, self.life = 0, IDLE, 0, 0
        self.position = self.target = 1.25
        self.speed, self.ramp, self.velocity = .5, 60/45, 0.
        self.queue = []
        self.paused = False

    def close(self):
        self.paused = True

    def send(self, frame):
        code, data = frame[0] & 31, frame[1]
        value = struct.unpack('<f', data[:4])[0]
        if code == 0x07:
            self.state = data[0]
            if self.state != CLOSED_LOOP:
                self.velocity = 0.
        elif code == 0x0C:
            self.target = value
        elif code == 0x11:
            self.speed = value
        elif code == 0x12:
            self.ramp = value

    def advance(self, dt):
        distance, step = self.target-self.position, self.ramp*dt
        if abs(distance) <= step*dt/2 and abs(self.velocity) <= step:
            self.position, self.velocity = self.target, 0.
            return
        sign = math.copysign(1, distance)
        remaining = max(0, abs(distance)-sign*self.velocity*dt/2)
        braking = math.sqrt(step*step/4+2*self.ramp*remaining)-step/2
        wanted = min(self.speed, braking)*sign
        velocity = self.velocity+max(-step, min(step, wanted-self.velocity))
        self.position += (self.velocity+velocity)*dt/2
        self.velocity = velocity

    def receive(self):
        now = self.clock()
        if self.paused:
            return None
        if not self.queue and now-self.last >= .001:
            if self.state == CLOSED_LOOP:
                self.advance(min(.1, now-self.last))
            self.last, self.life = now, self.life+1 & 255
            self.queue = [(self.node << 5 | 0x01, bytes([self.fault, 0, 0, 0, self.state, 128, 0, self.life])),
                          (self.node << 5 | 0x09, struct.pack('<ff', self.position, self.velocity))]
        return self.queue.pop(0) if self.queue else None
