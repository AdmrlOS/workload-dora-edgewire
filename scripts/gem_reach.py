"""Compare candidate GEM posts with the same inverse kinematics as the simulator.

Run python scripts/gem_reach.py for the 10 mm sweep or pass lengths in mm.
Reachability here is an endpoint test. It excludes motion between targets,
collision with surrounding objects, cable clearance, payload and motor loads.
"""

import argparse
from itertools import product
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dora_arm import blocks, model


HEIGHTS = (.100, .026, .035)  # approach/lift, grasp, release
PITCH = 3.0
SURVEY_XYZ = tuple(round(v, 6) for v in model.tool_tip(blocks.SURVEY))


def _solver(post_mm):
    # Each trial has private geometry. Never patch the simulator's live module.
    trial = runpy.run_path(model.__file__)
    origin = trial["GEOMETRY"]["offsets"][0]
    origin[2] += post_mm / 1000 - model.TUBE_LENGTH
    return trial["inverse_kinematics"]


def coverage(post_mm):
    solve = _solver(post_mm)

    def reachable(x, y, z):
        try:
            solve((x, y, z), model.HOME, pitch=PITCH)
        except ValueError:
            return False
        return True

    def usable(x, y):
        return all(reachable(x, y, z) for z in HEIGHTS)

    def corners(points):
        # Exercise both axes at maximum stock jitter. Apply the same margin
        # at tray centres to allow for a block settling slightly off target.
        margin = (-blocks.JITTER, blocks.JITTER)
        return sum(usable(x + dx, y + dy) for x, y in points for dx, dy in product(margin, repeat=2))

    # A 10 x 10 mm cell represents one square centimetre. Sample cell centres
    # across a common forward rectangle, including the near-base blind region.
    area = sum(usable(x / 1000, y / 1000) for x in range(5, 500, 10)
               for y in range(-345, 550, 10))
    scan = [x for x in range(501) if usable(x / 1000, .100)]
    stock, tray = corners(blocks.STOCK), corners(blocks.SLOTS)
    survey = reachable(*SURVEY_XYZ)
    complete = (survey and stock == 4 * len(blocks.STOCK) and tray == 4 * len(blocks.SLOTS)
                and all(usable(*xy) for xy in blocks.STOCK + blocks.SLOTS))
    return dict(post_mm=post_mm, survey=survey, stock=stock, tray=tray, area_cm2=area,
                min_x_mm=min(scan, default=None), max_x_mm=max(scan, default=None), complete=complete)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lengths", type=int, nargs="*", help="Post lengths in mm")
    args = parser.parse_args()
    print("GEM endpoint IK at pitch 3 rad, tool heights 100, 26 and 35 mm")
    print("X extrema sampled every mm at y=100 mm. Area sampled every 10 mm")
    print("in x=[0,500], y=[-350,550] mm. Corners include ±4 mm in X and Y.")
    print(f"post mm   survey  stock/{4*len(blocks.STOCK)}  tray/{4*len(blocks.SLOTS)}  X min  X max  cm²   all")
    for post in args.lengths or range(395, 244, -10):
        row = coverage(post)
        print(f"{post:7}   {str(row['survey']):6}  {row['stock']:8}  {row['tray']:7}"
              f"  {str(row['min_x_mm']):>5}  {str(row['max_x_mm']):>5}  {row['area_cm2']:4}"
              f"   {'yes' if row['complete'] else 'no'}")


if __name__ == "__main__":
    main()
