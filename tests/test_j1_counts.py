"""Replay of GDS68 cold-start traffic. No hardware or network required."""
import struct
import unittest
from unittest.mock import Mock

from dora_arm.arm import Bus
from dora_arm.shoulder import Shoulder, CANable
from dora_arm.travel import Travel


class Link:
    def __init__(self):
        self.frames, self.reads = [], 0
    def receive(self):
        return self.frames.pop(0) if self.frames else None
    def request_j1_count(self):
        self.reads += 1
    def send(self, frame):
        raise AssertionError(f'Unexpected command {frame}')


class CountTests(unittest.TestCase):
    def setUp(self):
        self.now, self.life = 0., 213
        self.link = Link()
        self.drive = Shoulder(self.link, lambda: self.now)
        self.guard = Travel('can', self.drive)
        self.step()
        self.step()

    def step(self, *frames, dt=.055, state=1, turns=0., fault=0):
        self.now += dt
        self.life = (self.life+1) % 256
        self.link.frames += [*frames, (0x021, struct.pack('<IBBBB', fault,state,128,38,self.life)),
                             (0x029, struct.pack('<ff',turns,0.))]
        self.drive.poll()
        return self.guard.snapshot()

    def start(self):
        self.assertIsNone(self.guard.command('read_counts',1,{},lambda:True))
        self.assertEqual(self.link.reads,1)

    def test_fixed_remote_frame(self):
        link = CANable.__new__(CANable)
        link.port = Mock()
        link.request_j1_count()
        link.port.write.assert_called_once_with(b'r02A8\r')

    def test_idle_zero_does_not_authorize_motion_or_teaching(self):
        self.assertFalse(self.drive.can_hold)
        self.assertTrue(self.drive.estimate_unavailable)
        self.assertEqual(self.link.reads,0)
        self.guard.points[1,'GIM6010-8'] = dict(negative=-1,positive=1)
        self.assertFalse(self.guard.snapshot()['units'][0]['limits']['ready'])
        self.assertEqual(self.guard.points,{})
        for op in ('teach','hold','move'):
            self.assertTrue(self.guard.command(op,1,dict(point='positive',speed=5,acceleration=60),lambda:True))
        self.assertEqual(self.link.reads,0)

    def test_separate_signed_counts_and_estimates(self):
        self.start()
        state=self.step((0x02A,bytes.fromhex('14000100c4130000')))
        u=state['units'][0]
        self.assertEqual((u['shadow_count'],u['count_in_cpr'],u['turns']),(65556,5060,0.))
        self.assertFalse(state['can_hold'])
        self.assertEqual(self.link.reads,1)
        self.step()
        self.assertEqual(self.link.reads,2)
        u=self.step((0x02A,struct.pack('<ii',-8192,0)))['units'][0]
        self.assertEqual((u['shadow_count'],u['count_in_cpr']),(-8192,0))

    def test_missing_malformed_or_unsolicited_read_does_not_repeat(self):
        self.assertNotIn('shadow_count',self.step((0x02A,bytes(8)))['units'][0])
        self.start()
        self.step((0x02A,bytes(7)))
        self.step((0x02A,struct.pack('<ii',10,-1)))
        s=self.step((0x02A,bytes(8)))
        self.assertFalse(s['reading_counts'])
        self.assertNotIn('shadow_count',s['units'][0])
        self.assertEqual(self.link.reads,1)

    def test_one_lost_reply_requires_fresh_idle_telemetry(self):
        self.start()
        self.step((0x02A,struct.pack('<ii',123,5163)))
        self.step()
        self.assertEqual(self.link.reads,2)
        lost=self.step(dt=.16)
        self.assertNotIn('shadow_count',lost['units'][0])
        self.assertEqual(self.link.reads,2)
        self.now+=.02
        self.link.frames.append((0x029,bytes(8)))
        self.drive.poll()
        self.assertEqual(self.link.reads,2)
        self.step()
        self.assertEqual(self.link.reads,3)
        recovered=self.step((0x02A,struct.pack('<ii',124,5164)))
        self.assertEqual(recovered['units'][0]['shadow_count'],124)
        self.assertFalse(recovered['can_hold'])

    def test_lost_reply_then_second_timeout_or_closed_loop_stops(self):
        for powered in (True, False):
            self.setUp()
            self.start()
            self.step((0x02A,struct.pack('<ii',123,5163)))
            self.step()
            self.step(dt=.16)
            self.step(state=8 if powered else 1)
            self.step(dt=.16)
            self.assertFalse(self.drive.reading_counts)
            self.assertEqual(self.link.reads,2 if powered else 3)

    def test_counts_stop_on_state_change_loss_recovery_or_fault(self):
        for opts in (dict(dt=.3),dict(state=8),dict(fault=64),dict(turns=1.2)):
            with self.subTest(opts=opts):
                self.setUp()
                self.start()
                self.step((0x02A,bytes(8)))
                s=self.step(**opts)
                self.assertFalse(s['reading_counts'])
                self.assertFalse(any('shadow_count' in u for u in s['units']))
                self.assertEqual(self.link.reads,1)
                if opts.get('state')==8:
                    self.assertTrue(s['can_idle'])

    def test_no_matching_node_no_query(self):
        self.step((0x041,bytes.fromhex('00000000018026d6')))
        self.assertTrue(self.guard.command('read_counts',1,{},lambda:True))
        self.assertEqual(self.link.reads,0)

    def test_parent_does_not_republish_stale_counts(self):
        self.start()
        bus=Bus('can',False)
        bus.state=self.step((0x02A,bytes(8)))
        self.assertEqual(bus.state['units'][0]['shadow_count'],0)
        self.assertNotIn('shadow_count',bus.snapshot()['units'][0])
        self.assertTrue(bus.snapshot()['units'][0]['issue'])
