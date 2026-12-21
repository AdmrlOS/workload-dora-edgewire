import json
import tempfile
import unittest
from pathlib import Path

from dora_arm.model import HOME
from dora_arm.takes import Takes


def measurement(tick, now):
    return dict(monotonic_s=now, feedback=dict(positions=HOME, tick=tick, session_id="operator", applied_sequence=5),
                controller_status=dict(session_id="operator", sequence=5))


class TakesTests(unittest.TestCase):
    def test_legacy_recording_cannot_replay_with_gem_geometry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "take.jsonl"
            old = measurement(0, 1.)
            old["feedback"]["positions"] = [0.] * 6
            path.write_text(json.dumps(old))
            with self.assertLogs(level="WARNING"):
                takes = Takes(path)
            takes.request(dict(capture="replay", request_id="1"), 2.)
            frame = takes.observe(measurement(1, 2.1))
            self.assertEqual(frame["recording"]["mode"], "idle")
            self.assertEqual(frame["recording"]["samples"], 0)
            self.assertEqual(frame["feedback"]["positions"], HOME)
            self.assertEqual(json.loads(path.read_text()), old)

    def test_completed_take_survives_interrupted_replacement_and_loops(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "take.jsonl"
            takes = Takes(path)
            takes.request(dict(capture="record", request_id="1"), 1.0)
            takes.observe(measurement(1, 1.0))
            takes.observe(measurement(2, 1.01))
            takes.request(dict(capture="stop", request_id="2"), 1.02)
            takes.request(dict(capture="record", request_id="3"), 2.0)
            takes.observe(measurement(3, 2.0))

            reopened = Takes(path)
            reopened.request(dict(capture="replay", request_id="4"), 3.0)
            first = reopened.observe(measurement(4, 3.0))
            second = reopened.observe(measurement(5, 3.011))
            loop = reopened.observe(measurement(6, 3.016))
            self.assertEqual([first["source_tick"], second["source_tick"], loop["source_tick"]], [1, 2, 1])
            self.assertEqual(loop["recording"]["loop"], 2)
            self.assertEqual(loop["feedback"]["tick"], 3)
            self.assertEqual(loop["feedback"]["session_id"], "")
            self.assertEqual(loop["feedback"]["applied_sequence"], 0)
