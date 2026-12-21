import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dora_arm.control import ControlGate
from dora_arm.model import HOME


class GateTests(unittest.TestCase):
    def setUp(self):
        self.now=10.0;self.gate=ControlGate(lambda:self.now)
        self.gate.claim('a')

    def data(self,sequence=1):
        return dict(sequence=sequence,positions=HOME,enabled=True)

    def test_only_one_operator_can_command(self):
        with self.assertRaises(ValueError): self.gate.claim('b')
        with self.assertRaises(ValueError): self.gate.submit('b',self.data(),10.4)

    def test_gesture_can_take_over_from_an_idle_viewer(self):
        self.gate.submit('a', dict(self.data(), enabled=False), 10.4)
        self.gate.claim('b', take_idle=True)
        with self.assertRaises(ValueError):
            self.gate.submit('a', self.data(2), 10.4)
        with self.assertRaises(ValueError):
            self.gate.claim('a', take_idle=True)
        self.gate.submit('b', self.data(), 10.4)
        self.now += .05
        with self.assertRaises(ValueError):
            self.gate.claim('a', take_idle=True)
        self.now += .31
        self.gate.claim('a', take_idle=True)
        self.assertTrue(self.gate.status('a')['owned'])

    def test_stale_and_replayed_commands_are_rejected(self):
        with self.assertRaises(ValueError): self.gate.submit('a',self.data(),9)
        self.gate.submit('a',self.data(),10.4)
        with self.assertRaises(ValueError): self.gate.submit('a',self.data(),10.4)
        self.assertEqual(self.gate.latest()['valid_until_monotonic_s'],10.35)

    def test_release_overwrites_motion_with_disabled_command(self):
        self.gate.submit('a',self.data(),10.4)
        self.gate.release('a')
        self.assertFalse(self.gate.latest()['enabled'])
        self.gate.claim('b')
        self.assertTrue(self.gate.status('b')['owned'])

    def test_expired_owner_cannot_send_and_new_owner_can_claim(self):
        self.now=12
        with self.assertRaises(ValueError): self.gate.submit('a',self.data(),12.4)
        self.gate.claim('b')
        self.assertTrue(self.gate.status('b')['owned'])

    def test_out_of_range_boolean_and_nonfinite_targets_fail(self):
        for bad in ([0]*6,[100]*8,[True]*8,[float('inf')]*8):
            data=self.data();data['positions']=bad
            with self.assertRaises(ValueError): self.gate.submit('a',data,10.4)
