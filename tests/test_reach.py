import copy
import unittest

from dora_arm import blocks, model
from scripts import gem_reach


class ReachTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = copy.deepcopy(model.GEOMETRY)
        cls.results = {mm: gem_reach.coverage(mm) for mm in (395, 315, 295, 285)}

    def test_trials_leave_live_calibration_unchanged(self):
        self.assertEqual(self.before, model.GEOMETRY)
        self.assertAlmostEqual(model.TUBE_LENGTH, .315)
        self.assertAlmostEqual(model.GEOMETRY["offsets"][0][2], .475648)
        for angle, expected in zip(model.inverse_kinematics(gem_reach.SURVEY_XYZ, model.HOME),
                                   blocks.SURVEY):
            self.assertAlmostEqual(angle, expected)

    def test_selected_post_reaches_each_corner_and_survey(self):
        selected = self.results[315]
        self.assertTrue(selected["survey"])
        self.assertEqual(selected["stock"], 4 * len(blocks.STOCK))
        self.assertEqual(selected["tray"], 4 * len(blocks.SLOTS))
        self.assertTrue(selected["complete"])
        self.assertFalse(self.results[285]["complete"])
        self.assertLess(self.results[285]["stock"], 4 * len(blocks.STOCK))

    def test_forward_reach_and_table_area_tradeoff(self):
        original, selected = self.results[395], self.results[315]
        self.assertFalse(original["complete"])
        self.assertEqual(original["max_x_mm"], 225)
        self.assertEqual(selected["max_x_mm"], 328)
        self.assertGreater(selected["area_cm2"], original["area_cm2"])
        self.assertGreater(selected["min_x_mm"], original["min_x_mm"])
        self.assertGreater(selected["area_cm2"], self.results[295]["area_cm2"])
        self.assertLess(selected["max_x_mm"], self.results[295]["max_x_mm"])


if __name__ == "__main__":
    unittest.main()
