import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dora_arm.telemetry import Store,TOPICS


class TelemetryTests(unittest.TestCase):
    def test_every_required_dora_stream_must_be_fresh(self):
        now=[10.0];s=Store('boot','revision',lambda:now[0])
        self.assertFalse(s.snapshot()['healthy'])
        for topic in TOPICS:s.update(topic,{})
        self.assertTrue(s.snapshot()['healthy'])
        now[0]+=.51
        self.assertFalse(s.snapshot()['healthy'])

    def test_snapshot_preserves_actual_joint_observations(self):
        s=Store('boot','revision');s.update('joint_states',{'position':[.1]*6})
        value=s.snapshot()
        value['observations']['joint_states']['position'][0]=100
        self.assertEqual(s.snapshot()['observations']['joint_states']['position'][0],.1)
