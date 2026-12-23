"""Tabletop simulation for the GEM packing demo, in metres with Z up.

Cubes have a resting contact, friction and a geometric jaw
constraint. This is a simulated contact model, not a calibration for motors.
"""
from dataclasses import dataclass, field
import math
import random

from .model import HOME, clamp, grasp_point, inverse_kinematics, joint_frames, transform

SIZE = .030
STOCK = [[x, y] for y in (.018, .087, .156) for x in (.140, .207, .274)]
# Number the tray left-to-right when viewed from its open (+Y) side.
SLOTS = [[x, .225] for x in (.272, .216, .160, .104)]
SURVEY = inverse_kinematics([.205, .095, .138], HOME)
COLORS = ('red', 'blue', 'yellow', 'green') * 2
BLOCK_RGB = {'red': (233, 66, 72), 'green': (47, 196, 128), 'blue': (54, 136, 247), 'yellow': (250, 202, 56)}
SLOT_TOLERANCE = .010
JITTER = .004
SMASH_REACH = .024  # horizontal distance at which the closed jaws strike a cube


def validate_action(data):
    """The operator can inject a bounded test event, never a custom pose."""
    if 'block_action' not in data and 'block_id' not in data:
        return
    action = data.get('block_action')
    if action not in ('shuffle', 'ball', 'miss', 'nudge', 'chaos'):
        raise ValueError('Unknown block action')
    if any(data.get(flag) for flag in ('enabled', 'stop', 'reset_stop', 'reset_scene', 'random_ball')):
        raise ValueError('Block actions require a separate disabled command')
    if action == 'nudge':
        item = data.get('block_id')
        if type(item) is not int or not 0 <= item < len(COLORS):
            raise ValueError('Select a block to nudge')
    elif 'block_id' in data:
        raise ValueError('Only a nudge accepts a block ID')


def _heading(q):
    """Where a cube faces once it lies flat. Its four sides look the same."""
    x, y, z, w = q
    turn = math.remainder(math.atan2(2*(w*z+x*y), 1-2*(y*y+z*z)), math.pi/2)
    return (0., 0., math.sin(turn/2), math.cos(turn/2))


@dataclass
class _Cube:
    id: int
    color: str
    p: list
    q: tuple = (0., 0., 0., 1.)  # orientation, x y z w
    grip: list | None = None  # centre in the jaws' frame while held
    slot: int | None = None
    broken: float | None = None  # seconds since it shattered
    velocity: list = field(default_factory=lambda: [0., 0., 0.])

    @property
    def held(self):
        return self.grip is not None

    def sample(self):
        return dict(id=self.id, color=self.color, p=self.p[:], q=list(self.q), held=self.held,
                    grip=self.grip, slot=self.slot,
                    broken=None if self.broken is None else round(self.broken, 2))

    def resting(self):
        return not self.held and abs(self.p[2]-SIZE/2) < .0001 and not any(self.velocity)

    def free_step(self, dt, others, released):
        if self.resting() and not released:
            return
        # Keep a dropped cube on the reachable table. A cube dropped on
        # another rests on top and cannot claim the occupied tray slot.
        self.velocity[2] -= 9.81*dt
        for axis, (low, high) in enumerate(((.095, .290), (.010, .235))):
            point = self.p[axis] + self.velocity[axis]*dt
            self.p[axis] = clamp(point, low, high)
            if self.p[axis] != point:
                self.velocity[axis] *= -.2
        floor = SIZE/2
        for other in others:
            if other is self or other.held or other.p[2] > self.p[2]:
                continue
            if all(abs(a-b) < SIZE for a, b in zip(self.p[:2], other.p[:2])):
                floor = max(floor, other.p[2]+SIZE)
        self.p[2] += self.velocity[2]*dt
        if self.p[2] <= floor:
            self.p[2] = floor
            self.velocity[2] = -self.velocity[2]*.13 if self.velocity[2] < -.35 else 0.
            for axis in (0, 1):
                self.velocity[axis] *= math.exp(-16*dt)
                if abs(self.velocity[axis]) < .002:
                    self.velocity[axis] = 0.
        if self.resting():
            self.slot = next((i for i, xy in enumerate(SLOTS)
                              if math.dist(self.p[:2], xy) < SLOT_TOLERANCE
                              and all(other.slot != i for other in others if other is not self)), None)


class BlockWorld:
    def __init__(self, sequence, revision, rng=random):
        self.ack, self.revision, self.rng = sequence, revision, rng
        self.error = self.last_gap = self.last_tool = None
        self.miss_pending = self.chaos = False
        points = rng.sample(STOCK, len(COLORS))
        self.items = [_Cube(i, color, self._position(points[i]))
                      for i, color in enumerate(rng.sample(COLORS, len(COLORS)))]

    def _position(self, xy):
        return [*(v+self.rng.uniform(-JITTER, JITTER) for v in xy), SIZE/2]

    def sample(self):
        return dict(revision=self.revision, ack=self.ack, error=self.error,
                    miss_pending=self.miss_pending, size=SIZE, slots=SLOTS,
                    items=[cube.sample() for cube in self.items])

    def fault(self, action, sequence, block_id=None):
        self.ack, self.error = sequence, None
        if action == 'miss':
            self.miss_pending = True
            return
        if action == 'chaos':
            self.chaos = True
            return
        if action != 'nudge' or type(block_id) is not int or not 0 <= block_id < len(self.items):
            self.error = 'Invalid nudge target'
            return
        cube = self.items[block_id]
        if not cube.resting() or cube.slot is not None:
            self.error = 'Only a resting, unpacked cube can move'
            return
        for center in self.rng.sample(STOCK, len(STOCK)):
            p = self._position(center)
            if all(math.dist(p[:2], other.p[:2]) > .045 for other in self.items):
                cube.p, cube.q = p, (0., 0., 0., 1.)
                return
        self.error = 'No vacant stock position'

    def step(self, joints, dt):
        dt = clamp(dt, 0., .04)
        if not dt:
            return
        wrist, gap = joint_frames(joints)[-1], joints[-1]
        tool = grasp_point(wrist)
        for cube in self.items:
            if cube.broken is not None:
                cube.broken = min(cube.broken+dt, 2.)
        if self.chaos:
            self.smash(tool)
        intact = [cube for cube in self.items if cube.broken is None]
        held = next((item for item in intact if item.held), None)
        # One closing edge per attempt. A miss cannot turn into a grasp on
        # the next servo tick without opening and trying again.
        if not self.chaos and held is None and self.last_gap is not None and self.last_gap > SIZE >= gap:
            for cube in intact:
                if (math.dist(tool[:2], cube.p[:2]) < .012 and
                        -.010 <= tool[2]-cube.p[2] <= .020):
                    if self.miss_pending:
                        self.miss_pending = False
                        break
                    held = cube
                    # The parallel fingers square the cube up and centre it
                    # along their closing axis Y.
                    x, y, z, w = wrist[1]
                    along, _, up = transform(([0, 0, 0], (-x, -y, -z, w)),
                                             [a-b for a, b in zip(cube.p, tool)])
                    cube.grip, cube.slot = [along, 0., up], None
                    break
        if held is not None:
            held.p, held.q = transform((tool, wrist[1]), held.grip), wrist[1]
            held.p[2] = max(SIZE/2, held.p[2])
            held.velocity = [clamp((a-b)/dt, -1., 1.) for a,b in zip(tool, self.last_tool)]
            if gap > SIZE+.006:
                held.grip, held.q = None, _heading(held.q)
        for cube in intact:
            if not cube.held:
                cube.free_step(dt, intact, released=cube is held)
        self.last_tool, self.last_gap = tool, gap

    def smash(self, tool):
        """Shatter what the jaws strike. The shock makes every other cube jump."""
        struck = [c for c in self.items if c.broken is None and math.dist(tool[:2], c.p[:2]) < SMASH_REACH
                  and abs(tool[2]-c.p[2]) < SIZE]
        for cube in struck:
            cube.broken, cube.grip, cube.slot = 0., None, None
        if struck:
            for cube in self.items:
                if cube.broken is None and cube.resting():
                    cube.velocity[2] = self.rng.uniform(.4, .9)
