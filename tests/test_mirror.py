"""The bench arm's joint map, clearance and motor loop, without any hardware."""
import math
import random
import struct
import unittest
from unittest.mock import patch

from dora_arm import body, mirror
from dora_arm.arm_demo import DemoServos
from dora_arm.body import LIMITS, MARGIN, REST, SERVOS, Tracker, clearance, from_servo, to_servo, to_turns
from dora_arm.model import HOME
from dora_arm.serial_port import ArmError
from dora_arm.servo_bus import split
from dora_arm.shoulder import CLOSED_LOOP, IDLE

HOME_DEG = [math.degrees(v) for v in HOME[:4]]


class BodyTests(unittest.TestCase):
    def test_every_allowed_angle_is_a_single_turn_servo_goal(self):
        for servo, limit in zip(SERVOS, LIMITS[1:]):
            for degrees in limit:
                self.assertTrue(0 < to_servo(servo, degrees) < 4095)
                self.assertAlmostEqual(from_servo(servo, to_servo(servo, degrees)), degrees, delta=.05)

    def test_the_simulator_home_and_hanging_poses_are_clear(self):
        for pose in (HOME_DEG, REST):
            self.assertEqual(body.clip(pose), list(pose))
            self.assertGreater(clearance(pose), MARGIN)

    def test_the_forearm_through_the_post_is_not_clear(self):
        self.assertLess(min(clearance((0, 27, 90, e)) for e in range(-85, 116, 5)), 0)

    def test_no_target_brings_the_arm_past_its_limits_or_into_the_post(self):
        rng, tracker = random.Random(4), Tracker(REST)
        for i in range(6000):
            if i % 60 == 0:
                target = [rng.uniform(-200, 200) for _ in range(4)]
                moving = [rng.uniform(-200, 200) for _ in range(4)]
            pose = tracker.step(target, moving, .01)
            self.assertGreaterEqual(clearance(pose), MARGIN-1e-6)
            for value, (low, high), speed, top in zip(pose, LIMITS, tracker.velocity, body.SPEED):
                self.assertTrue(low <= value <= high and abs(speed) <= top+1e-6)

    def test_it_keeps_up_with_a_moving_target(self):
        tracker = Tracker([60, -30, 0, 60])
        wave = lambda t: [60+30*math.sin(3*t), -30, 0, 60+25*math.sin(3*t)]
        worst = 0
        for i in range(400):
            t = i*.01
            speed = [(b-a)/.002 for a, b in zip(wave(t-.001), wave(t+.001))]
            pose = tracker.step(wave(t), speed, .01)
            if i > 100:
                worst = max(worst, *(abs(a-b) for a, b in zip(pose, wave(t))))
        self.assertLess(worst, 1.5)


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.motors = mirror.DemoMotors()
        self.mirror, self.now = mirror.Mirror(self.motors), 0.

    def run_for(self, seconds, pose=None):
        for _ in range(round(seconds*100)):
            self.now += .01
            if pose:
                self.mirror.pose(pose, [0.]*4, self.now)
            if not self.mirror.step(.01, self.now):
                return False
        return True

    def test_it_waits_for_the_simulator_and_joins_slowly(self):
        self.run_for(.5)
        self.assertEqual(self.mirror.note, 'Waiting for the simulator.')
        self.run_for(.5, HOME_DEG)
        self.assertEqual(self.mirror.phase, 'joining')
        self.assertLessEqual(max(map(abs, self.mirror.tracker.velocity)), max(body.SPEED)*mirror.SLOW+1)
        self.run_for(5, HOME_DEG)
        self.assertEqual(self.mirror.phase, 'mirroring')
        for a, b in zip(self.motors.actual, HOME_DEG):
            self.assertAlmostEqual(a, b, delta=.5)

    def test_a_silent_simulator_stops_the_arm(self):
        self.run_for(6, HOME_DEG)
        self.mirror.pose([0, 0, 90, 0], [-100., 0, 0, 0], self.now)
        self.run_for(1)
        held = self.mirror.tracker.pose[:]
        self.run_for(1)
        self.assertEqual(self.mirror.phase, 'joining')
        for a, b in zip(held, self.mirror.tracker.pose):
            self.assertAlmostEqual(a, b, delta=.05)

    def test_a_blocked_joint_ends_the_session(self):
        self.motors.stuck = 3
        with self.assertRaisesRegex(ArmError, 'J4 elbow'):
            self.run_for(5, HOME_DEG)

    def test_it_parks_from_any_pose_before_releasing(self):
        rng = random.Random(9)
        for _ in range(12):
            self.setUp()
            self.run_for(4, [rng.uniform(*limit) for limit in LIMITS])
            self.mirror.park()
            self.assertFalse(self.run_for(20))
            self.assertFalse(self.motors.powered)
            for a, b in zip(self.motors.actual, REST):
                self.assertAlmostEqual(a, b, delta=5)


class Wire(DemoServos):
    """Accept the broadcast goal write as well."""
    def __init__(self, pose=REST):
        super().__init__()
        self.mute = None
        for servo, degrees in zip(SERVOS, pose[1:]):
            self.banks[servo][42:44] = self.banks[servo][56:58] = bytes(split(to_servo(servo, degrees)))

    def exchange(self, request, seconds):
        return None if request[2] == self.mute else super().exchange(request, seconds)

    def write(self, data):
        assert data[2] == 0xfe and data[4] == 0x83 and sum(data[2:]) & 255 == 255
        for i in range(7, len(data)-1, 8):
            bank = self.banks[data[i]]
            bank[41:48] = data[i+1:i+8]
            bank[56:58] = bank[42:44]


class Drive:
    """A GDS68 after power-up: position reads zero until the loop first closes."""
    def __init__(self, turns=to_turns(0), awake=False, state=IDLE):
        self.turns, self.awake, self.state, self.life, self.queue = turns, awake, state, 0, []
        self.history = []
        self.closed = False

    def send(self, frame):
        code, data = frame[0] & 31, frame[1]
        self.history.append((code, data))
        if code == 0x07:
            self.state = data[0]
            self.awake |= self.state == CLOSED_LOOP
        elif code == 0x0C and self.state == CLOSED_LOOP:
            self.turns = struct.unpack('<f', data[:4])[0]

    def receive(self):
        if not self.queue:
            self.life = self.life+1 & 255
            self.queue = [(1 << 5 | 1, bytes([0, 0, 0, 0, self.state, 128, 0, self.life])),
                          (1 << 5 | 9, struct.pack('<ff', self.turns if self.awake else 0, 0)), None]
        return self.queue.pop(0)

    def close(self):
        self.closed = True

    states = property(lambda self: [data[0] for code, data in self.history if code == 0x07])


class MotorTests(unittest.TestCase):
    def connect(self, drive=None, wire=None):
        self.drive, self.wire = drive or Drive(), wire or Wire()
        with patch.object(mirror, 'CANable', return_value=self.drive), \
                patch.object(mirror, 'ServoPort', return_value=self.wire):
            return mirror.Motors('can', 'sts')

    def test_a_drive_that_reports_zero_is_woken_and_left_idle(self):
        motors = self.connect()
        self.assertEqual(self.drive.states, [CLOSED_LOOP, IDLE])
        for a, b in zip(motors.actual, REST):
            self.assertAlmostEqual(a, b, delta=.1)

    def test_an_awake_drive_is_not_touched_while_connecting(self):
        self.connect(Drive(to_turns(60), awake=True))
        self.assertEqual(self.drive.history, [])

    def test_a_fresh_reference_away_from_hanging_is_refused(self):
        with self.assertRaisesRegex(ArmError, 'hang straight down'):
            self.connect(Drive(to_turns(20)))
        self.assertEqual(self.drive.state, IDLE)
        self.assertTrue(self.drive.closed)

    def test_an_arm_turned_over_the_top_is_refused_before_any_motor_is_powered(self):
        # Seen on the bench: a hanging arm whose roll servo read -166 degrees.
        drive = Drive()
        with self.assertRaisesRegex(ArmError, 'J2 shoulder roll reads -166'):
            self.connect(drive, Wire([0, -166.5, 49.8, 27.8]))
        self.assertFalse(drive.awake)
        with self.assertRaisesRegex(ArmError, 'J1 shoulder pitch reads'):
            self.connect(Drive(to_turns(180), awake=True))

    def test_engaging_holds_the_measured_pose_and_goals_reach_every_joint(self):
        pose = [30, -40, 20, 70]
        motors = self.connect(Drive(to_turns(30), awake=True), Wire(pose))
        motors.engage()
        self.assertAlmostEqual(self.drive.turns, to_turns(30), places=3)
        self.assertTrue(all(bank[40] for bank in self.wire.banks.values()))
        motors.send([35, -45, 10, 80], [0]*4)
        for _ in range(4):
            motors.poll()
        for a, b in zip(motors.actual, [35, -45, 10, 80]):
            self.assertAlmostEqual(a, b, delta=.1)

    def test_one_odd_reading_is_ignored_and_a_lasting_one_ends_the_session(self):
        motors = self.connect()
        self.wire.banks[3][63] = 63
        for _ in range(3):
            motors.poll()
        self.wire.banks[3][63] = 27
        for _ in range(9):
            motors.poll()
        self.wire.banks[3][63] = 63
        with self.assertRaisesRegex(ArmError, 'J3 arm twist.*63 °C'):
            for _ in range(9):
                motors.poll()

    def test_a_silent_servo_ends_the_session(self):
        motors = self.connect()
        self.wire.mute = 2
        with self.assertRaisesRegex(ArmError, 'J4 elbow stopped answering'):
            for _ in range(20):
                motors.poll()

    def test_a_moved_servo_zero_is_refused(self):
        wire = Wire()
        wire.banks[1][31:33] = bytes(split(1040))
        with self.assertRaisesRegex(ArmError, 'position offset'):
            self.connect(wire=wire)


if __name__ == '__main__':
    unittest.main()
