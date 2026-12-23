"""The bench arm in simulator coordinates: joint map, limits and clearance.

Measured on the staging arm on 2026-12-23 with the scene camera. The arm carries
J1 to J4. Its forearm ends where the wrist and gripper will be fitted.
"""
import math

from .model import GEOMETRY, SHOULDER_HEIGHT, clamp, rotate_local, transform

NAMES = 'J1 shoulder pitch', 'J2 shoulder roll', 'J3 arm twist', 'J4 elbow'
TICKS = 4096/360  # STS counts per degree
TURNS = 1/45      # J1 rotor turns per degree, after the 8:1 gearbox
SERVOS = 1, 3, 2  # STS IDs of J2, J3 and J4
# Motor reading at simulated zero, and the sign of simulated degrees.
SHOULDER_ZERO = -.62305
ZERO = {1: 2190, 3: 3921-1024, 2: 3101}
SIGN = {1: -1, 3: 1, 2: -1}
# Degrees. The elbow meets light resistance near 120. Its negative end stays
# clear of the servo's single-turn boundary. J2 meets its yoke near 30.
LIMITS = (-45, 150), (-90, 27), (-90, 90), (-85, 115)
REST = 0, 0, 90, 0  # Hanging beside the post, where releasing torque is safe.
# A little more than BENCH_PACE, to close a gap: deg/s and deg/s².
SPEED = 135, 135, 150, 150
ACCELERATION = 800, 800, 1100, 1100

# Capsules in metres: the links' radii include the printed yokes.
UPPER, FOREARM = .035, .045
FOREARM_LENGTH = .17
POST = (0, 0, .16), (0, 0, SHOULDER_HEIGHT-.05), .022
FOOT = (0, 0, 0), (0, 0, .12), .04
HOUSING = (0, -.04, SHOULDER_HEIGHT), (0, .05, SHOULDER_HEIGHT), .055
MARGIN = .012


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
    """Centre lines of the upper arm and forearm for four joint angles in degrees."""
    frame = (0, 0, 0), (0, 0, 0, 1)
    frames = []
    for offset, axis, angle in zip(GEOMETRY['offsets'], GEOMETRY['axes'], pose):
        frame = transform(frame, offset), rotate_local(frame[1], axis, math.radians(angle))
        frames.append(frame)
    twist, elbow = frames[2], frames[3]
    side = -GEOMETRY['offsets'][3][1]
    return ((transform(twist, (0, 0, .07)), transform(twist, (0, 0, -.088))),
            (transform(elbow, (0, side, 0)), transform(elbow, (0, side, -FOREARM_LENGTH))))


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
    """Metres between the moving links and the post, foot, motor housing and bench."""
    upper, forearm = links(pose)
    nearest = min(forearm[0][2], forearm[1][2])-FOREARM
    for start, end, radius in (POST, FOOT):
        nearest = min(nearest, gap(*upper, start, end)-radius-UPPER, gap(*forearm, start, end)-radius-FOREARM)
    return min(nearest, gap(*forearm, HOUSING[0], HOUSING[1])-HOUSING[2]-FOREARM)


class Tracker:
    """Follow a moving pose within speed, acceleration, joint and clearance limits.

    A joint that would close the last of the clearance brakes while the others
    keep moving, so the arm slides past the post instead of stopping dead.
    """
    gain = 14  # 1/s

    def __init__(self, pose):
        self.pose, self.velocity = list(pose), [0.]*4
        self.blocked = False

    def _braking(self, velocity):
        return [p+v*abs(v)/(2*a) for p, v, a in zip(self.pose, velocity, ACCELERATION)]

    def step(self, target, moving, dt, speed=1.):
        """Advance dt seconds towards target, itself moving at the given deg/s."""
        goal, wanted, slower = clip(target), [], []
        for i in range(4):
            error, top, a = goal[i]-self.pose[i], SPEED[i]*speed, ACCELERATION[i]
            # A target pinned at a limit is standing still.
            lead = clamp(moving[i], -top, top) if goal[i] == target[i] else 0
            approach = math.copysign(min(self.gain*abs(error), math.sqrt(2*a*.6*abs(error))), error)
            now = self.velocity[i]
            wanted.append(clamp(clamp(lead+approach, -top, top), now-a*dt, now+a*dt))
            slower.append(clamp(0, now-a*dt, now+a*dt))
        # Inside the margin a step may only open the gap.
        floor = min(MARGIN, clearance(self.pose))

        def safe(velocity):
            stop = self._braking(velocity)
            ahead = [p+v*dt for p, v in zip(self.pose, velocity)]
            paths = [ahead]+[[p+k*(q-p) for p, q in zip(self.pose, stop)] for k in (.5, 1)]
            return all(clearance(clip(p)) >= floor for p in paths)
        self.blocked = not safe(wanted)
        if self.blocked:
            free = slower[:]
            for i in range(4):
                trial = free[:i]+[wanted[i]]+free[i+1:]
                if safe(trial):
                    free = trial
            wanted = free if safe(free) else [0.]*4
        moved = clip([p+v*dt for p, v in zip(self.pose, wanted)])
        self.velocity = [(b-a)/dt for a, b in zip(self.pose, moved)]
        self.pose = moved
        return self.pose
