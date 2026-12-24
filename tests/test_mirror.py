"""The bench arm's joint map, clearance and motor loop, without any hardware."""
import math
import random
import struct
import unittest
from unittest.mock import patch

from dora_arm import body, mirror
from dora_arm.arm_demo import DemoServos
from dora_arm.body import GRIPPER, LIMITS, MARGIN, OFFSET, REST, SERVOS, Tracker, clearance, from_jaws, from_servo, to_jaws, to_servo, to_turns
from dora_arm.model import HOME
from dora_arm.serial_port import ArmError
from dora_arm.servo_bus import split, word
from dora_arm.shoulder import CLOSED_LOOP, IDLE

HANGING = 3., 0, 0, 0, 0, 0, 0
HOME_DEG = [math.degrees(v) for v in HOME[:7]]


class BodyTests(unittest.TestCase):
    def test_every_allowed_angle_is_a_single_turn_servo_goal(self):
        for servo, limit in zip(SERVOS, LIMITS[1:]):
            for degrees in limit:
                self.assertTrue(0 < to_servo(servo, degrees) < 4095)
                self.assertAlmostEqual(from_servo(servo, to_servo(servo, degrees)), degrees, delta=.05)

    def test_the_jaws_follow_the_opening_measured_on_the_bench(self):
        # Pad gaps in mm, from photographs taken by the gripper camera.
        for ticks, gap in ((4078, 0), (3830, 9), (3575, 24), (3415, 35), (3250, 45), (3080, 55)):
            self.assertAlmostEqual(from_jaws(ticks)*1000, gap, delta=2.5)
        for gap in range(61):
            self.assertTrue(2900 < to_jaws(gap/1000) <= 4080)
            self.assertAlmostEqual(from_jaws(to_jaws(gap/1000))*1000, gap, delta=.1)
        self.assertEqual((to_jaws(-1), to_jaws(1)), (to_jaws(0), to_jaws(.06)))

    def test_the_gripper_counts_as_part_of_the_hand(self):
        pose = -2, 0, 88, 0, 90, 70, 0
        with patch.object(body, 'JAWS', ((0, 0, 0), (0, 0, -.01), .026)):
            palm = clearance(pose)
        self.assertLess(clearance(pose), palm-.005)

    def test_the_simulator_home_and_hanging_poses_are_clear(self):
        for pose in (HOME_DEG, REST):
            self.assertEqual(body.clip(pose), list(pose))
            self.assertGreater(clearance(pose), MARGIN)

    def test_the_forearm_through_the_post_is_not_clear(self):
        self.assertLess(min(clearance((0, 27, 90, e, 0, 0, 0)) for e in range(-85, 116, 5)), 0)

    def test_the_parked_arm_touches_nothing_even_when_it_swings(self):
        # Seen on the bench: parked arms sagged on to the table and swung against its edge.
        for swing in (-7, 0, 7):
            for roll in (-7, 0, 7):
                self.assertGreater(clearance((REST[0]+swing, REST[1]+roll, *REST[2:])), .015)

    def test_the_table_is_where_the_hand_touched_it(self):
        for touching in ((7.8, -5.5, -94.5, .4, 90, 4.6, -1.1), (-2.1, 0, 88, .2, 89.6, 73.5, -.3)):
            self.assertLess(clearance(touching), 0)

    def test_the_hand_folded_back_to_the_upper_arm_is_not_clear(self):
        straight, folded = (clearance((90, -60, 0, 115, 0, pitch, 0)) for pitch in (0, -75))
        self.assertLess(folded, straight)

    def test_no_target_brings_the_arm_past_its_limits_or_into_the_post(self):
        rng, tracker = random.Random(4), Tracker(REST)
        for i in range(6000):
            if i % 60 == 0:
                target = [rng.uniform(-200, 200) for _ in range(7)]
                moving = [rng.uniform(-200, 200) for _ in range(7)]
            pose = tracker.step(target, moving, .01)
            self.assertGreaterEqual(clearance(pose), MARGIN-1e-6)
            for value, (low, high), speed, top in zip(pose, LIMITS, tracker.velocity, body.SPEED):
                self.assertTrue(low <= value <= high and abs(speed) <= top+1e-6)

    def test_it_keeps_up_with_a_moving_target(self):
        tracker = Tracker([80, -30, 0, 60, 0, 0, 0])
        wave = lambda t: [80+30*math.sin(t), -30, 0, 60+25*math.sin(t), 0, 20*math.sin(t), 0]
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

    def run_for(self, seconds, pose=None, gap=0.):
        for _ in range(round(seconds*100)):
            self.now += .01
            if pose:
                self.mirror.pose(pose, [0.]*7, self.now, gap)
            if not self.mirror.step(.01, self.now):
                return False
        return True

    def test_it_waits_for_the_simulator_and_joins_slowly(self):
        self.run_for(.5)
        self.assertEqual(self.mirror.note, 'Waiting for the simulator.')
        self.run_for(.5, HOME_DEG)
        self.assertEqual(self.mirror.phase, 'joining')
        self.assertLessEqual(max(map(abs, self.mirror.tracker.velocity)), max(body.SPEED)*mirror.SLOW+1)
        self.run_for(11, HOME_DEG)
        self.assertEqual(self.mirror.phase, 'mirroring')
        for a, b in zip(self.motors.actual, HOME_DEG):
            self.assertAlmostEqual(a, b, delta=.5)

    def test_a_simulator_out_of_step_with_the_loop_does_not_shake_the_arm(self):
        # Seen on the bench: every third or so tick reused an old speed, and each one jolted the arm.
        self.run_for(12, HOME_DEG)
        start, rng, turns, before = self.now, random.Random(2), [0]*7, None
        wave = lambda t: [h+d*(1-math.cos(1.5*t)) for h, d in zip(HOME_DEG, (-5, -5, 0, -15, 0, 0, 0))]
        for i in range(400):
            self.now += .01
            if i % 3:
                at = self.now-rng.uniform(.004, .014)
                speeds = [(b-a)/.002 for a, b in zip(wave(at-start-.001), wave(at-start+.001))]
                self.mirror.pose(wave(at-start), speeds, at, 0)
            last = self.mirror.tracker.velocity[:]
            self.mirror.step(.01, self.now)
            gained = [b-a for a, b in zip(last, self.mirror.tracker.velocity)]
            if before:
                turns = [n+(a*b < 0 and min(abs(a), abs(b)) > .05) for n, a, b in zip(turns, before, gained)]
            before = gained
        self.assertEqual(self.mirror.phase, 'mirroring')
        self.assertLess(max(turns), 12)

    def test_it_starts_and_stops_gently_while_joining(self):
        before, worst = [0.]*7, 0
        for _ in range(1200):
            self.run_for(.01, HOME_DEG)
            now = self.mirror.tracker.velocity[:]
            if self.mirror.phase == 'joining' and not self.mirror.tracker.blocked:
                worst = max(worst, *((abs(b)-abs(a))/.01/top for a, b, top in zip(before, now, body.ACCELERATION)))
            before = now
        self.assertEqual(self.mirror.phase, 'mirroring')
        self.assertLess(worst, mirror.SLOW+.01)

    def test_the_jaws_follow_the_simulator_and_keep_their_grip_while_held(self):
        self.run_for(12, HOME_DEG, .05)
        self.assertAlmostEqual(self.motors.gap, .05)
        self.run_for(.1, HOME_DEG, .02)
        self.assertAlmostEqual(self.motors.gap, .05-.1*mirror.GRIP_SPEED, delta=.002)
        self.run_for(2, HOME_DEG, .02)
        self.mirror.hold()
        self.run_for(1, HOME_DEG, .06)
        self.assertAlmostEqual(self.motors.gap, .02)
        self.mirror.park()
        self.run_for(1, HOME_DEG, .06)
        self.assertEqual(self.motors.gap, 0)

    def test_a_hand_on_the_table_goes_straight_up_with_the_jaws_still(self):
        # Seen on the bench: it swung sideways at once and scraped along the table top.
        start = [-2.1, 0, 88, .2, 89.6, 73.5, -.3]
        self.motors.actual = start[:]
        self.mirror = mirror.Mirror(self.motors)
        x, y, z = body.links(start)[3][0]
        while True:
            self.run_for(.01, HOME_DEG, .06)
            a, b, c = body.links(self.mirror.tracker.pose)[3][0]
            if c-z > .025:
                break
            self.assertLess(math.hypot(a-x, b-y), .02)
            self.assertEqual(self.motors.gap, 0)
        self.run_for(16, HOME_DEG, .06)
        self.assertEqual(self.mirror.phase, 'mirroring')
        self.assertAlmostEqual(self.motors.gap, .06)

    def test_a_hand_over_the_table_edge_lifts_forward_before_it_swings_sideways(self):
        # Seen on the bench after the gripper was fitted: it hung 7 cm below the table top.
        self.motors.actual = [7.8, -5.5, -94.5, .4, 90., 4.6, -1.1]
        self.assertTrue(body.over_edge(self.motors.actual))
        self.mirror = mirror.Mirror(self.motors)
        for _ in range(1300):
            self.run_for(.01, HOME_DEG)
            pose = self.mirror.tracker.pose
            if body.over_edge(pose):
                self.assertGreater(pose[1], -8)
        self.assertEqual(self.mirror.phase, 'mirroring')

    def test_a_silent_simulator_stops_the_arm(self):
        self.run_for(12, HOME_DEG)
        self.mirror.pose(REST, [-100., 0, 0, 0, 0, 0, 0], self.now, 0.)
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

    def test_a_wrist_that_strains_ends_the_session_at_a_lower_load_than_the_shoulder(self):
        # Seen on the bench: the wrist kept pushing against its own cable until it broke.
        self.motors.load = lambda joint: 48 if joint in (1, 2, 3) else 0
        self.run_for(3, HOME_DEG)
        self.motors.load = lambda joint: 48 if joint == 6 else 0
        with self.assertRaisesRegex(ArmError, 'J7 wrist roll'):
            self.run_for(1, HOME_DEG)

    def test_it_gets_up_from_hanging_straight_with_the_hand_on_the_table(self):
        for start in ([-2.1, 0, 88, .2, 89.6, 73.5, -.3], [-3., 1, 88, 1, 90, 60, 0], [2., 7, 90, -9, 90, 55, 0], [0., -8, 90, -2, 90, 58, 0]):
            self.motors = mirror.DemoMotors()
            self.motors.actual = start
            self.mirror, lowest = mirror.Mirror(self.motors), clearance(start)
            for _ in range(1600):
                self.run_for(.01, HOME_DEG)
                self.assertGreater(clearance(self.mirror.tracker.pose), lowest-.005)
            self.assertEqual(self.mirror.phase, 'mirroring')
            self.assertGreater(clearance(self.mirror.tracker.pose), MARGIN)

    def test_it_keeps_wide_of_the_clamp_when_it_rises_and_when_it_parks(self):
        # Seen on the bench: the hand hit the clamp on the way up and on the way down.
        def off_the_clamp(pose):
            start, end, radius = body.CLAMP
            _, forearm, hand, jaws, _ = body.links(pose)
            return min(body.gap(*link, start, end)-size for link, size in (
                (forearm, body.HAND), (hand, body.HAND), (jaws, body.JAWS[2])))-radius
        for start in (list(REST), [0., 0, 90, 0, 90, 60, 0]):
            self.motors = mirror.DemoMotors()
            self.motors.actual = start
            self.mirror = mirror.Mirror(self.motors)
            nearest = off_the_clamp(start)
            for i in range(4500):
                if i == 1600:
                    self.assertEqual(self.mirror.phase, 'mirroring')
                    self.mirror.park()
                if not self.run_for(.01, HOME_DEG):
                    break
                self.assertGreater(off_the_clamp(self.mirror.tracker.pose), min(nearest-body.SLACK, MARGIN-.001))
            self.assertEqual(self.mirror.phase, 'parked')

    def test_it_parks_from_a_pose_that_blocks_the_first_move(self):
        self.motors.actual = [9., -15., 30., 41., 2., 19., 23.]
        self.mirror = mirror.Mirror(self.motors)
        self.mirror.park()
        self.assertFalse(self.run_for(60))

    def test_it_parks_again_from_its_parking_pose_without_nearing_the_shoulder(self):
        self.mirror.park()
        while self.run_for(.01):
            self.assertGreater(clearance(self.mirror.tracker.pose), .03)
        self.assertEqual(self.mirror.phase, 'parked')

    def test_it_parks_with_the_elbow_folded_towards_the_post(self):
        self.run_for(10, [-5, -88, 59, 107, 18, -33, -32])
        self.mirror.park()
        self.assertFalse(self.run_for(60))

    def test_it_parks_from_any_pose_before_releasing(self):
        rng = random.Random(9)
        for _ in range(12):
            self.setUp()
            self.run_for(8, [rng.uniform(*limit) for limit in LIMITS])
            self.mirror.park()
            self.assertFalse(self.run_for(60))
            self.assertFalse(self.motors.powered)
            for a, b in zip(self.motors.actual, REST):
                self.assertAlmostEqual(a, b, delta=5)


class Wire(DemoServos):
    """Accept the broadcast goal write as well."""
    def __init__(self, pose=HANGING):
        super().__init__()
        self.mute = None
        self.banks[GRIPPER][31:33] = bytes(split(OFFSET[GRIPPER]))
        for servo, degrees in zip(SERVOS, pose[1:]):
            self.banks[servo][31:33] = bytes(split(OFFSET[servo]))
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
    def __init__(self, turns=to_turns(HANGING[0]), awake=False, state=IDLE):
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
        for a, b in zip(motors.actual, HANGING):
            self.assertAlmostEqual(a, b, delta=.1)

    def test_an_awake_drive_is_not_touched_while_connecting(self):
        self.connect(Drive(to_turns(60), awake=True))
        self.assertEqual(self.drive.history, [])

    def test_a_fresh_reference_away_from_hanging_is_refused(self):
        with self.assertRaisesRegex(ArmError, 'hang straight down'):
            self.connect(Drive(to_turns(20)))
        self.assertEqual(self.drive.state, IDLE)
        self.assertTrue(self.drive.closed)

    def test_a_parked_arm_is_not_taken_for_a_hanging_one_after_a_power_cycle(self):
        # Parked at 31 degrees, the shoulder reads -14 when its power returns.
        with self.assertRaisesRegex(ArmError, 'elbow included'):
            self.connect(Drive(to_turns(REST[0]-45)), Wire(REST))
        self.assertEqual(self.drive.state, IDLE)

    def test_an_arm_turned_over_the_top_is_refused_before_any_motor_is_powered(self):
        # Seen on the bench: a hanging arm whose roll servo read -166 degrees.
        drive = Drive()
        with self.assertRaisesRegex(ArmError, 'J2 shoulder roll reads -166'):
            self.connect(drive, Wire([0, -166.5, 49.8, 27.8, 0, 0, 0]))
        self.assertFalse(drive.awake)
        with self.assertRaisesRegex(ArmError, 'J1 shoulder pitch reads'):
            self.connect(Drive(to_turns(180), awake=True))

    def test_engaging_holds_the_measured_pose_and_goals_reach_every_joint(self):
        pose = [30, -40, 20, 70, 10, -20, 30]
        motors = self.connect(Drive(to_turns(30), awake=True), Wire(pose))
        motors.engage()
        self.assertAlmostEqual(self.drive.turns, to_turns(30), places=3)
        self.assertTrue(all(bank[40] for bank in self.wire.banks.values()))
        self.assertEqual({i: word(bank, 48) for i, bank in self.wire.banks.items() if word(bank, 48)},
                         {**dict.fromkeys(mirror.WRIST, mirror.WRIST_TORQUE), GRIPPER: mirror.SQUEEZE_TORQUE})
        goal = [35, -45, 10, 80, 20, -30, 40]
        motors.send(goal, [0]*7, .04)
        for _ in range(4):
            motors.poll()
        for a, b in zip(motors.actual, goal):
            self.assertAlmostEqual(a, b, delta=.1)
        self.assertAlmostEqual(motors.gap, .04, delta=.0002)

    def test_the_upper_arm_twist_gets_a_deadband(self):
        # Seen on the bench: without one it hunted around a still goal and shook the arm.
        self.connect().engage()
        self.assertEqual(list(self.wire.banks[mirror.TWIST][26:28]), [mirror.DEADBAND]*2)

    def test_the_jaws_move_with_more_torque_than_they_squeeze_with(self):
        motors = self.connect(Drive(awake=True))
        motors.engage()
        bank, torque = self.wire.banks[GRIPPER], lambda: word(self.wire.banks[GRIPPER], 48)
        def go(gap, ticks):
            for _ in range(24):
                motors.send(motors.actual, [0]*7, gap)
                bank[56:58] = bytes(split(ticks()))
                motors.poll()
        block = to_jaws(.03)
        go(0, lambda: block)
        self.assertEqual(torque(), mirror.SQUEEZE_TORQUE)
        go(.06, lambda: word(bank, 56)-40)
        self.assertEqual(torque(), mirror.GRIP_TORQUE)
        go(.05, lambda: to_jaws(.05))
        self.assertEqual(torque(), mirror.GRIP_TORQUE)

    def test_a_frozen_arm_keeps_squeezing_what_it_holds(self):
        motors = self.connect(Drive(awake=True))
        motors.engage()
        motors.send(motors.actual, [0]*7, .02)
        motors.gap = .024  # The jaws stand open on a block.
        motors.freeze()
        self.assertEqual(word(self.wire.banks[GRIPPER], 42), to_jaws(.02))

    def test_one_lost_reply_does_not_stop_the_arm_from_starting_or_letting_go(self):
        # Seen on the bench: the start failed with torque left on.
        motors = self.connect(Drive(awake=True))
        exchange, writes = self.wire.exchange, []
        def lossy(request, seconds):
            reply = exchange(request, seconds)
            if request[4] == 3:
                writes.append(request)
            return None if request[4] == 3 and len(writes) % 5 == 1 else reply
        self.wire.exchange = lossy
        motors.engage()
        motors.release()
        # Seen on the bench: without torque the folded elbow sagged at once.
        self.assertEqual([i for i, bank in self.wire.banks.items() if bank[40]], [mirror.ELBOW])
        self.wire.exchange = lambda request, seconds: None if request[4] == 3 else exchange(request, seconds)
        with self.assertRaisesRegex(ArmError, 'No write acknowledgement'):
            motors.engage()

    def test_a_missing_gripper_is_named(self):
        wire = Wire()
        del wire.banks[GRIPPER]
        with self.assertRaisesRegex(ArmError, 'No reply from the gripper'):
            self.connect(wire=wire)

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
            for _ in range(12):
                motors.poll()

    def test_a_silent_servo_ends_the_session(self):
        motors = self.connect()
        self.wire.mute = 2
        with self.assertRaisesRegex(ArmError, 'J4 elbow stopped answering'):
            for _ in range(20):
                motors.poll()

    def test_a_changed_servo_zero_is_refused(self):
        wire = Wire()
        wire.banks[1][31:33] = bytes(split(1040))
        with self.assertRaisesRegex(ArmError, 'ID 1 has a different zero'):
            self.connect(wire=wire)

    def test_a_missing_servo_is_named(self):
        wire = Wire()
        del wire.banks[6]
        with self.assertRaisesRegex(ArmError, 'No reply from J7 wrist roll'):
            self.connect(wire=wire)


if __name__ == '__main__':
    unittest.main()
