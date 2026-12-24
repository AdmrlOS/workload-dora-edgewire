"""No real ports or motor writes. Exercise physical-only guards on demo drivers."""
import math
import time
import unittest
from unittest.mock import Mock

from dora_arm.arm_demo import DemoDrive, DemoServos
from dora_arm.control import ControlGate
from dora_arm.gem import Skill
from dora_arm.servo_bus import ServoBus, split
from dora_arm.shoulder import Shoulder
from dora_arm.telemetry import Store
from dora_arm.travel import Travel


def allowed():
    return True


class ServoTravelTests(unittest.TestCase):
    def setUp(self):
        self.wire = DemoServos()
        self.driver = ServoBus(self.wire)
        self.driver.scan()
        self.travel = Travel('sts', self.driver)
        self.before = self.wire.banks[1][:]

    def mark(self, point, position, number=1):
        self.wire.banks[number][56:58] = bytes(split(position))
        return self.travel.command('teach', number, dict(point=point, target=5), allowed)

    def move(self, target, speed=5):
        return self.travel.command('move', 1, dict(target=target, speed=speed, acceleration=20,
                                                   bounds=[0, 4095]), allowed)

    def test_marks_read_encoder_only_and_unknown_limits_never_enable_torque(self):
        self.assertTrue(self.move(1970))
        self.assertIsNone(self.mark('negative', 1964))
        self.assertTrue(self.move(1970))
        self.assertTrue(self.mark('positive', 1964))
        self.assertTrue(self.mark('positive', 4090))
        self.assertIsNone(self.mark('positive', 2020))
        self.assertTrue(self.move(2021))
        self.assertTrue(self.move(1963))
        self.assertTrue(self.move(2000, 6))
        self.assertEqual(self.wire.banks[1][40:48], self.before[40:48])
        self.assertIsNone(self.move(2010))
        self.assertTrue(self.mark('positive', 2010))
        self.assertIsNone(self.travel.command('release', 1, {}, allowed))
        self.assertIsNone(self.travel.command('clear_limits', 1, {}, allowed))
        self.assertTrue(self.move(2011))

    def test_fault_disconnect_and_outside_position(self):
        self.mark('negative', 1900)
        self.mark('positive', 2000)
        fresh = Travel('sts', self.driver)
        self.assertFalse(fresh.snapshot()['units'][0]['limits']['ready'])
        self.wire.banks[1][56:58] = bytes(split(2010))
        self.assertTrue(self.move(1990))
        self.wire.banks[1][63] = 65
        self.assertTrue(self.move(1990))
        self.assertFalse(self.travel.points)


class ShoulderTravelTests(unittest.TestCase):
    def test_idle_turns_bound_hold_and_relative_move_after_rezero(self):
        self.now = 0.
        drive = DemoDrive(lambda: self.now)
        driver = Shoulder(drive, drive.clock, lambda _:None)
        travel = Travel('can', driver)
        def observe(turns):
            drive.position = turns
            for _ in range(4):
                self.now += .03
                driver.poll()
        def ask(action, **kw):
            return travel.command(action, 0, dict(speed=5, acceleration=60, **kw), allowed)
        observe(1.)
        self.assertTrue(ask('hold'))
        self.assertIsNone(ask('teach', point='negative'))
        observe(1.5)
        self.assertIsNone(ask('teach', point='positive'))
        observe(1.6)
        self.assertTrue(ask('hold'))
        observe(1.25)
        self.assertIsNone(ask('hold'))
        observe(1.25)
        u = travel.snapshot()['units'][0]
        self.assertEqual((u['low'], u['high']), (-112,112))
        self.assertTrue(ask('move', target=113))
        self.assertIsNone(ask('move', target=10))
        drive.paused = True
        self.now += .7
        driver.poll()
        travel.snapshot()
        self.assertFalse(travel.points)


class InterlockTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_session_camera_and_task_interlocks(self):
        gate, store = ControlGate(), Store('boot')
        skill = Skill(store, gate, None, None)
        skill.arm.demo = False
        store.watch('viewer')
        self.assertTrue(skill.mirror_allowed('viewer'))
        self.assertIsNone(skill.mirror_pose())
        joints = dict(positions=[math.pi/2]+[0.]*6+[.03], velocities=[0.]*8)
        def feed(age=0., **extra):
            store.update('arm/feedback', dict(joints, **extra), time.monotonic()-age)
        feed()
        self.assertIsNone(skill.mirror_pose())  # No camera at startup.
        skill.scene = Mock()
        skill.scene.live.return_value = False
        for action in ('move', 'hold', 'mirror'):
            with self.assertRaisesRegex(ValueError, 'camera'):
                await skill.dispatch(dict(op='arm', boot='boot', action=action))
        skill.scene.live.return_value = True
        self.assertEqual(skill.mirror_pose()[0], [90, 0, 0, 0, 0, 0, 0])
        self.assertEqual(skill.mirror_pose()[3], .03)
        feed(replayed=True)
        self.assertIsNone(skill.mirror_pose())
        feed(age=.2)
        self.assertIsNone(skill.mirror_pose())
        gate.claim('other', take_idle=True)
        self.assertFalse(skill.mirror_allowed('viewer'))
        skill.state['active'] = True  # The viewer's own task holds control.
        self.assertTrue(skill.mirror_allowed('viewer'))
        with self.assertRaisesRegex(ValueError, 'Stop the simulator task'):
            await skill.dispatch(dict(op='arm', boot='boot', action='move'))
        self.assertFalse(skill.mirror_allowed('gone'))
