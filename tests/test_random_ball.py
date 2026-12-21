"""Scene reset and repeatable pick/place via the operator, controller and driver."""
import math
import random
import unittest
from unittest.mock import patch

from dora_arm.control import ControlGate
from dora_arm.model import ArmController, HOME, PERIOD, inverse_kinematics, tool_tip
from dora_arm.physics import (APPROACH_HEIGHT, BALL_HOME, BALL_RADIUS, DROP_RADIUS,
                              DROP_ZONE, LIFT_HEIGHT, PICKUP_AREA, random_ball_position, valid_ball_pickup)
from dora_arm.simulator_node import Simulator


class RandomBallTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.
        self.sequence = 0
        self.control = ArmController()
        self.sim = Simulator()
        self.sim.last_step = self.now
        self.gate = ControlGate(lambda: self.now)
        self.gate.claim('operator')

    def command(self, gap=None, point=None, **flags):
        positions = self.sim.arm.positions[:]
        if gap is not None:
            positions[-1] = gap
        self.sequence += 1
        data = dict(sequence=self.sequence, positions=positions, cartesian=point is not None,
                    tool_target=point, **flags)
        self.gate.submit('operator', data, self.now+.45)
        self.assertTrue(self.control.accept(self.gate.latest(), self.now))

    def advance(self, ticks=4):
        for _ in range(ticks):
            self.now += PERIOD
            self.control.positions = self.sim.arm.positions[:]
            self.control.feedback_at = self.now
            feedback = self.sim.step(self.control.servo(self.now), self.now)['feedback']
        return feedback

    def move(self, gap, point=None, confirm=lambda ball: True):
        for _ in range(350):
            self.command(gap, point, enabled=True)
            feedback = self.advance()
            if (abs(feedback['positions'][-1]-gap) < .0015
                    and (point is None or math.dist(feedback['tool'], point) < .012)
                    and confirm(feedback['ball'])):
                return feedback['ball']
        self.fail(f'Failed to reach {point}, gap {gap}, final feedback {feedback}')

    def test_reachable_random_starts_clear_of_pad_home_and_previous(self):
        rng = random.Random(51)
        previous = BALL_HOME
        for _ in range(500):
            p = random_ball_position(previous, rng)
            self.assertEqual(p[2], BALL_RADIUS)
            self.assertGreater(math.dist(p, previous), .035)
            self.assertGreater(math.dist(p, BALL_HOME), .035)
            self.assertGreater(math.dist(p[:2], DROP_ZONE[:2]), math.sqrt(2)*DROP_RADIUS + BALL_RADIUS)
            r = math.dist(p[:2], PICKUP_AREA['center'])
            self.assertTrue(.120-1e-9 <= r <= .285+1e-9)
            self.assertTrue(valid_ball_pickup(*p[:2]))
            for z in (.026, APPROACH_HEIGHT, LIFT_HEIGHT):
                point = [*p[:2], z]
                self.assertLess(math.dist(tool_tip(inverse_kinematics(point, HOME)), point), 1e-6)
            previous = p

    def test_guarded_reset(self):
        for flags in [dict(random_ball=True), dict(random_ball=1, reset_scene=True),
                      dict(enabled=True, reset_scene=True), dict(stop=True, reset_scene=True),
                      dict(reset_stop=True, reset_scene=True)]:
            with self.assertRaises(ValueError):
                self.command(**flags)
        self.command(reset_scene=True, random_ball=True)
        self.gate.release('operator')
        self.assertFalse(self.gate.latest()['random_ball'])
        self.now += .36
        self.assertEqual(self.advance()['ball']['reset'], 0)
        self.gate.claim('operator')
        self.command(stop=True)
        self.command(reset_scene=True, random_ball=True)
        self.assertEqual(self.advance()['ball']['reset'], 0)

    def test_reset_does_not_grasp_with_already_closed_hand(self):
        self.sim.arm.positions = inverse_kinematics([*BALL_HOME[:2], .026], HOME)
        self.sim.arm.positions[-1] = .035
        self.command(reset_scene=True)
        self.assertFalse(self.advance()['ball']['held'])

    def test_repeated_random_pick_place_and_reset(self):
        with patch('dora_arm.physics.random.uniform', side_effect=random.Random(7).uniform):
            for _ in range(4):
                self.command(reset_scene=True, random_ball=True)
                start = self.advance()['ball']
                self.assertEqual(start['reset'], self.sequence)
                self.assertTrue(start['randomized'])
                self.assertFalse(start['placed'] or start['held'])
                # The driver's 200 Hz servo input repeats the same reset several times.
                self.assertLess(math.dist(start['p'], self.advance()['ball']['p']), 1e-9)
                xy = start['p'][:2]
                self.move(.06, [*xy, APPROACH_HEIGHT])
                self.move(.06, [*xy, .026])
                self.move(.035, confirm=lambda ball: ball['held'])
                self.move(.035, [*xy, LIFT_HEIGHT], lambda ball: ball['held'] and ball['p'][2] >= LIFT_HEIGHT-.02)
                self.move(.035, [*DROP_ZONE[:2], LIFT_HEIGHT], lambda ball: ball['held'])
                self.move(.06, confirm=lambda ball: not ball['held'] and ball['placed'])
                self.command(reset_scene=True)
                reset = self.advance()['ball']
                self.assertEqual(reset['reset'], self.sequence)
                self.assertFalse(reset['held'] or reset['placed'] or reset['randomized'])
                self.assertLess(math.dist(reset['p'], BALL_HOME), 1e-9)
