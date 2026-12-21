import base64
import importlib.util
import json
import math
import random
import unittest
import zlib

import numpy as np

from dora_arm import block_vision as vision
from dora_arm.blocks import BlockWorld, SIZE, SLOTS, SURVEY
from dora_arm.model import HOME, inverse_kinematics
from scripts.gem_worker import LIMIT, Worker


class BlockVisionTests(unittest.TestCase):
    def assert_locations(self, result, items):
        self.assertEqual(result["views"], 2)
        self.assertGreater(result["ms"], 0)
        remaining = result["detections"][:]
        self.assertEqual(len(remaining), len(items))
        for item in items:
            match = [d for d in remaining if d["color"] == item["color"] and
                     math.dist(d["xy"], item["p"][:2]) < .003]
            self.assertEqual(len(match), 1, (item, remaining))
            remaining.remove(match[0])

    def test_stock_and_tray_at_measured_poses(self):
        for seed in range(10):
            rng = random.Random(seed)
            frame = BlockWorld(seed, seed, rng).sample()
            for index, item in enumerate(frame["items"][:seed % (len(SLOTS) + 1)]):
                item["p"][:2] = [v + rng.uniform(-.003, .003) for v in SLOTS[index]]
                item["slot"] = index
            pose = [x + rng.uniform(-.003, .003) for x in SURVEY[:7]] + [SURVEY[-1]]
            pair = vision.render_pair(pose, frame)
            self.assertEqual(set(pair), {"head", "wrist", "positions"})
            self.assert_locations(vision.detect(pair), frame["items"])

    def test_arbitrary_centres_and_pixel_changes(self):
        # Neither location is a site in the simulator's stock or tray layout.
        items = [dict(color="blue", p=[.256, .109, SIZE / 2]),
                 dict(color="red", p=[.161, .124, SIZE / 2])]
        frame = dict(size=SIZE, items=items, slots=[])
        pair = vision.render_pair(SURVEY, frame)
        empty = vision.render_pair(SURVEY, dict(frame, items=[]))
        self.assert_locations(vision.detect(empty), [])
        for name in ("head", "wrist"):
            self.assert_locations(vision.detect({**empty, name: pair[name]}), items)
        # Modify only RGB on the wire. No simulator item or pose changes.
        for name in ("head", "wrist"):
            rgb = vision._decode(pair[name]).copy()
            rgb[(rgb == vision.COLORS["blue"]).all(-1)] = [237, 194, 60]
            pair[name] = base64.b64encode(zlib.compress(rgb)).decode("ascii")
        self.assert_locations(vision.detect(pair), [dict(items[0], color="yellow"), items[1]])

    def test_jaw_occlusion_filled_by_bench_camera(self):
        pose = inverse_kinematics([.189, .058, .117], HOME)
        items = [dict(color="red", p=[.161, .124, SIZE / 2])]
        frame = dict(size=SIZE, items=items, slots=[])
        pair = vision.render_pair(pose, frame)
        self.assert_locations(vision.detect(pair), items)
        pair["head"] = vision.render_pair(pose, dict(frame, items=[]))["head"]
        self.assert_locations(vision.detect(pair), [])

    def test_worker_requires_no_model_or_browser(self):
        frame = BlockWorld(0, 1, random.Random(7)).sample()
        request = dict(mode="blocks", **vision.render_pair(SURVEY, frame))
        line = json.dumps(request, allow_nan=False) + "\n"
        self.assertLess(len(line), LIMIT)
        worker = Worker(None, device="cpu")
        response = worker.predict(json.loads(line))
        self.assert_locations(json.loads(json.dumps(response, allow_nan=False)), frame["items"])
        self.assertIsNone(worker.policy)
        self.assertEqual(response["device"], "CPU")

    def test_reject_malformed_frames(self):
        pair = vision.render_pair(SURVEY, dict(size=SIZE, slots=[], items=[]))
        raw = np.zeros((vision.HEIGHT, vision.WIDTH, 3), dtype=np.uint8).tobytes()
        for value in ("not-base64", base64.b64encode(zlib.compress(raw[:-1])),
                      base64.b64encode(zlib.compress(raw * 2)), pair["wrist"][:-4]):
            with self.assertRaises(ValueError):
                vision.detect(dict(pair, wrist=value))
        with self.assertRaises(ValueError):
            vision.detect(dict(pair, positions=[0.] * 7))

    @unittest.skipUnless(importlib.util.find_spec("torch"), "Optional PyTorch worker")
    def test_torch_matches_numpy(self):
        import torch
        frame = BlockWorld(0, 1, random.Random(19)).sample()
        pair = vision.render_pair(SURVEY, frame)
        expected = vision.detect(pair)["detections"]
        devices = [torch.device("cpu")]
        if torch.cuda.is_available():
            devices.append(torch.device("cuda"))
        for device in devices:
            worker = Worker(None, device=device)
            result = worker.predict(dict(mode="blocks", **pair))
            self.assertEqual(result["detections"], expected)
            self.assert_locations(result, frame["items"])


if __name__ == "__main__":
    unittest.main()
