#!/usr/bin/env python3
"""Build ordered expert demonstrations from GEM inverse kinematics and ball physics."""
import json
import math
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dora_arm.model import HOME, JOINTS, PERIOD, inverse_kinematics, tool_tip, validate_positions
from dora_arm.blocks import SURVEY
from dora_arm.physics import BALL_HOME, BALL_RADIUS, BallWorld, DROP_ZONE, LIFT_HEIGHT, pickup_min_yaw
from dora_arm.telemetry import Store


def demonstration(trial, rng):
    def perturb(amplitude):
        return rng.uniform(-amplitude, amplitude) if trial else 0.

    arm = Store().snapshot()['arm']
    world = BallWorld()
    pickup = [x + perturb(.012) for x in BALL_HOME[:2]]
    drop = [x + perturb(.012) for x in DROP_ZONE[:2]]
    world.position = pickup + [BALL_RADIUS]
    world.contain_in_pickup_area()
    pickup = world.position[:2]
    arm['scene'].update(ball_home=world.position[:], drop_zone=drop+[0.])
    q = HOME[:]
    world.step(q, PERIOD)
    pick_height = .026 + perturb(.001)
    high = LIFT_HEIGHT + perturb(.004)
    low = .040 + perturb(.003)
    closed = .025 + perturb(.002)
    goals = [
        ('descend', pickup, pick_height, .060),
        ('grip', pickup, pick_height, closed),
        ('lift', pickup, high, closed),
        ('transport', drop, high, closed),
        ('lower', drop, low, closed),
        ('release', drop, low, .060),
        ('finish', drop, low, .060),
    ]
    rows = []
    for index, (stage, xy, height, gap) in enumerate(goals):
        target = inverse_kinematics(xy+[height], q[:-1]+[gap])
        validate_positions(target)
        rows.append(dict(trial=trial, stage=stage, stage_index=index, positions=q, target=target,
                         tool=tool_tip(q), scene=arm['scene'],
                         ball=dict(p=world.position[:], held=world.grasped,
                                   placed=world.placed, r=BALL_RADIUS)))
        # Speed-limited interpolation followed by a stationary dwell, so each
        # subsequent paired observation reflects a settled physical state.
        ticks = max(1, math.ceil(max(abs(a-b)/j['speed'] for a,b,j in zip(q,target,JOINTS))/PERIOD))
        for i in range(1, ticks+1):
            world.step([a+(b-a)*i/ticks for a,b in zip(q,target)], PERIOD)
        q = target
        for _ in range(100):
            world.step(q, PERIOD)
        if world.grasped != (1 <= index <= 4) or (index >= 5 and not world.placed):
            raise RuntimeError(f'Expert failed the simulator check in trial {trial} after {stage}')
    return rows


def ball_observation(trial, rng):
    arm = Store().snapshot()['arm']
    radius = rng.uniform(.116,.289)
    yaw = rng.uniform(pickup_min_yaw(radius),.455)
    p = [radius*math.cos(yaw), .1+radius*math.sin(yaw), BALL_RADIUS] if trial else BALL_HOME
    q = SURVEY
    return dict(trial=trial,stage='survey',stage_index=0,positions=q,scene=arm['scene'],
                ball=dict(p=p,held=False,placed=False,r=BALL_RADIUS))


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 9
    if not 1 <= count <= 1000:
        raise ValueError('Choose 1–1000 trials')
    rng = random.Random(42)
    if "--survey" in sys.argv:
        rows = [ball_observation(trial, rng) for trial in range(count)]
    else:
        rows = [row for trial in range(count) for row in demonstration(trial, rng)]
    print(json.dumps(dict(geometry=Store().snapshot()['arm']['geometry'], rows=rows), allow_nan=False))


if __name__ == '__main__':
    main()
