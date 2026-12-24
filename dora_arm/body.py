"""The bench arm in simulator coordinates: joint map, limits and clearance.

Measured on the staging arm on 2026-12-24 with the scene camera. The arm carries
J1 to J7. The gripper is not fitted yet: the hand ends at its mounting bracket.
"""
import math

from .model import GEOMETRY, SHOULDER_HEIGHT, clamp, rotate_local, transform

NAMES = 'J1 shoulder pitch', 'J2 shoulder roll', 'J3 arm twist', 'J4 elbow', \
    'J5 forearm twist', 'J6 wrist pitch', 'J7 wrist roll'
TICKS = 4096/360  # STS counts per degree
TURNS = 1/45      # J1 rotor turns per degree, after the 8:1 gearbox
SERVOS = 1, 3, 2, 4, 5, 6  # STS IDs of J2 to J7
MODELS = {1: 2569, 2: 2569, 3: 2825, 4: 777, 5: 777, 6: 777}
# Position offsets saved in the servos. The zeros below hold only with these.
OFFSET = {1: 1156, 2: 574, 3: 836, 4: 2973, 5: 1644, 6: 3811}
# Motor reading at simulated zero, and the sign of simulated degrees.
SHOULDER_ZERO = -.62305
ZERO = {1: 2190-1156, 2: 2048, 3: 2048, 4: 2048, 5: 2048, 6: 2048}
SIGN = {1: -1, 2: -1, 3: 1, 4: 1, 5: -1, 6: -1}
# Degrees. The elbow meets light resistance near 120. Its negative end stays
# clear of the servo's single-turn boundary. J2 meets its yoke near 30.
# J6 binds near -58. J7 pinched its cable against the hand bracket near -70.
# J1 stays off the side where the power supply and wiring stand on the table.
LIMITS = (-5, 150), (-90, 27), (-90, 90), (-85, 115), (-90, 90), (-50, 75), (-60, 60)
# Hanging straight beside the post with the hand folded away from the clamp: the
# whole arm is longer than the shoulder is high. J1 and J2 swing freely without
# torque, so the arm has to balance here.
REST = 3, 0, 90, 0, 90, 70, 0
# A little more than BENCH_PACE, to close a gap: deg/s and deg/s².
SPEED = 135, 135, 150, 150, 110, 110, 110
ACCELERATION = 800, 800, 1100, 1100, 600, 600, 600

# Capsules in metres: the links' radii include the printed yokes.
UPPER, FOREARM, HAND = .035, .045, .045
FOREARM_LENGTH = .182  # Elbow to wrist pitch
HAND_LENGTH = .085     # Wrist roll to the end of the bracket
# The real shoulder is higher than the simulated one: with the hand resting on the
# table in two poses, the map put its lowest corner 5 cm below the simulated table.
TABLE = -.05
POST = (0, 0, TABLE), (0, 0, SHOULDER_HEIGHT-.05), .022
FOOT = (0, 0, TABLE), (0, 0, TABLE+.12), .04
# Two lever clamps hold the foot at the table's far edge, where the arm swings forward.
CLAMP = (.05, -.04, TABLE+.015), (.1, .05, TABLE+.015), .045
HOUSING = (0, -.04, SHOULDER_HEIGHT), (0, .05, SHOULDER_HEIGHT), .055
MARGIN, SLACK = .012, .004


def to_servo(number, degrees):
    return round(ZERO[number]+SIGN[number]*degrees*TICKS)


def from_servo(number, ticks):
    return SIGN[number]*(ticks-ZERO[number])/TICKS


def to_turns(degrees):
    return SHOULDER_ZERO+degrees*TURNS


def from_turns(turns):
    return (turns-SHOULDER_ZERO)/TURNS


def clip(pose):
    return [clamp(v, *limit) for v, limit in zip(pose, LIMITS)]


def links(pose):
    """Centre lines of the upper arm, forearm and hand for seven joint angles in degrees."""
    frame = (0, 0, 0), (0, 0, 0, 1)
    frames = []
    for offset, axis, angle in zip(GEOMETRY['offsets'], GEOMETRY['axes'], pose):
        frame = transform(frame, offset), rotate_local(frame[1], axis, math.radians(angle))
        frames.append(frame)
    twist, elbow, pitch, roll = frames[2], frames[3], frames[5], frames[6]
    side = -GEOMETRY['offsets'][3][1]
    return ((transform(twist, (0, 0, .07)), transform(twist, (0, 0, -.088))),
            (transform(elbow, (0, side, 0)), transform(elbow, (0, side, -FOREARM_LENGTH))),
            (transform(pitch, (0, -GEOMETRY['offsets'][5][1], 0)),
             transform(roll, (GEOMETRY['tool_offset'][0], 0, -HAND_LENGTH))))


def gap(a, b, c, d):
    """Shortest distance between segments ab and cd."""
    u, v, w = ([q-p for p, q in zip(*pair)] for pair in ((a, b), (c, d), (c, a)))
    dot = lambda p, q: p[0]*q[0]+p[1]*q[1]+p[2]*q[2]
    uu, uv, vv, uw, vw = dot(u, u), dot(u, v), dot(v, v), dot(u, w), dot(v, w)
    det = uu*vv-uv*uv
    s = clamp((uv*vw-vv*uw)/det, 0, 1) if det > 1e-12 else 0
    t = clamp((uv*s+vw)/vv, 0, 1)
    s = clamp((uv*t-uw)/uu, 0, 1)
    return math.dist([p+s*x for p, x in zip(a, u)], [p+t*x for p, x in zip(c, v)])


def clearance(pose):
    """Metres between the moving links and the post, foot, motor housing, table and each other."""
    upper, forearm, hand = links(pose)
    nearest = min(forearm[1][2]-FOREARM-TABLE, hand[1][2]-HAND-TABLE, gap(*hand, *upper)-HAND-UPPER)
    for start, end, radius in (POST, FOOT, CLAMP):
        nearest = min(nearest, gap(*upper, start, end)-radius-UPPER, gap(*forearm, start, end)-radius-FOREARM,
                      gap(*hand, start, end)-radius-HAND)
    return min(nearest, gap(*forearm, HOUSING[0], HOUSING[1])-HOUSING[2]-FOREARM,
               gap(*hand, HOUSING[0], HOUSING[1])-HOUSING[2]-HAND)


class Tracker:
    """Follow a moving pose within speed, acceleration, joint and clearance limits.

    A joint that would close the last of the clearance brakes while the others
    keep moving, so the arm slides past the post instead of stopping dead.
    """
    gain = 14  # 1/s

    def __init__(self, pose):
        self.pose, self.velocity = list(pose), [0.]*len(pose)
        self.blocked = False
        self.floor = clearance(self.pose)-SLACK

    def _braking(self, velocity):
        return [p+v*abs(v)/(2*a) for p, v, a in zip(self.pose, velocity, ACCELERATION)]

    def step(self, target, moving, dt, speed=1.):
        """Advance dt seconds towards target, itself moving at the given deg/s."""
        goal, wanted, slower = clip(target), [], []
        for i in range(len(goal)):
            error, top, a = goal[i]-self.pose[i], SPEED[i]*speed, ACCELERATION[i]
            # A target pinned at a limit is standing still.
            lead = clamp(moving[i], -top, top) if goal[i] == target[i] else 0
            approach = math.copysign(min(self.gain*abs(error), math.sqrt(2*a*.6*abs(error))), error)
            now = self.velocity[i]
            wanted.append(clamp(clamp(lead+approach, -top, top), now-a*dt, now+a*dt))
            slower.append(clamp(0, now-a*dt, now+a*dt))
        # An arm that starts inside the margin, say with its hand on the table, may only
        # open the gap. The slack lets it swing through its lowest point.
        floor = self.floor = min(MARGIN, max(self.floor, clearance(self.pose)-SLACK))

        def safe(velocity):
            stop = self._braking(velocity)
            ahead = [p+v*dt for p, v in zip(self.pose, velocity)]
            paths = [ahead]+[[p+k*(q-p) for p, q in zip(self.pose, stop)] for k in (.5, 1)]
            return all(clearance(clip(p)) >= floor for p in paths)
        self.blocked = not safe(wanted)
        if self.blocked:
            free = slower[:]
            for i in range(len(goal)):
                trial = free[:i]+[wanted[i]]+free[i+1:]
                if safe(trial):
                    free = trial
            wanted = free if safe(free) else [0.]*len(goal)
        moved = clip([p+v*dt for p, v in zip(self.pose, wanted)])
        self.velocity = [(b-a)/dt for a, b in zip(self.pose, moved)]
        self.pose = moved
        return self.pose
