"""Pure measurements. No camera, motor or network access."""
import io
import unittest
import numpy as np

from scripts import arm_landmarks as vision
from scripts import map_arm as mapping


class ArmMapTests(unittest.TestCase):
    def test_joint_differences_and_wrap(self):
        a = (-.3117, 3052, 2772, 1977)
        b = (-.8909, 3052, 2773, 1977)
        self.assertEqual(mapping.change(a, b), [-26.064, 0, .08789, 0])
        with self.assertRaises(ValueError):
            mapping.change(a, (0, 1, 2772, 1977))
        with self.assertRaises(ValueError):
            mapping.raw(dict(j1_turns='nan', sts1=10, sts2=10, sts3=10))

    def test_return_to_start_is_visible(self):
        poses = [(x, 10, 10, 10) for x in (0, .0001, -.2, 0, 0)]
        self.assertEqual(list(mapping.select(poses, [0, .1, .2, .3, .4])), [0, 2, 3, 4])

    def test_skew_and_corrupt_frame(self):
        self.assertIsNone(mapping.nearest([0, 1], .4))
        self.assertEqual(mapping.nearest([0, 1], .9), 1)
        with self.assertRaises(ValueError):
            mapping.frame(io.BytesIO(b'xxxx'), dict(byte_start=0, size=4, digest='invalid'))

    def test_post_reference_and_camera_shift(self):
        def xy(x, y):
            return dict(x=x, y=y, accepted=True)
        a = dict(post=xy(10, 20), housing=xy(15, 25), near_bolts=xy(10, 50))
        b = dict(post=xy(11, 20), housing=xy(16, 25), near_bolts=xy(11, 8))
        self.assertEqual(vision.relative(a, b), (True, {'near_bolts': [0, -42]}))
        b['housing'] = xy(19, 26)
        self.assertEqual(vision.relative(a, b), (False, {}))
        b.pop('housing')
        self.assertEqual(vision.relative(a, b), (False, {}))

    def test_patch_motion_and_occlusion(self):
        im = np.random.default_rng(7).uniform(0, 255, (100, 100))
        other = np.roll(im, (-6, 3), axis=(0, 1))
        self.assertEqual(vision.match(im, other, 50, 50, 12, 12, 13)[:2], (53, 44))
        self.assertIsNone(vision.match(im*0, other, 50, 50, 12, 12, 13))
