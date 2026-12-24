"""The bench arm in simulator coordinates: joint map, limits and clearance.

Measured on the staging arm on 2026-12-24 with the scene camera. The arm carries
J1 to J7, a PincOpen gripper and the camera on its bracket.
"""
import math

from .model import GEOMETRY, SHOULDER_HEIGHT, clamp, rotate_local, transform

NAMES = 'J1 shoulder pitch', 'J2 shoulder roll', 'J3 arm twist', 'J4 elbow', \
    'J5 forearm twist', 'J6 wrist pitch', 'J7 wrist roll'
TICKS = 4096/360  # STS counts per degree
TURNS = 1/45      # J1 rotor turns per degree, after the 8:1 gearbox
SERVOS = 1, 3, 2, 4, 5, 6  # STS IDs of J2 to J7
GRIPPER = 7               # STS ID of the jaws
MODELS = {1: 2569, 2: 2569, 3: 2825, 4: 777, 5: 777, 6: 777, GRIPPER: 777}
# Position offsets saved in the servos. The zeros below hold only with these.
OFFSET = {1: 1156, 2: 574, 3: 836, 4: 2973, 5: 1644, 6: 3811, GRIPPER: 85}
# Motor reading at simulated zero, and the sign of simulated degrees.
SHOULDER_ZERO = -.62305
ZERO = {1: 2190-1156, 2: 2048, 3: 2048, 4: 2048, 5: 2048, 6: 2048}
SIGN = {1: -1, 2: -1, 3: 1, 4: 1, 5: -1, 6: -1}
# Degrees. The elbow meets light resistance near 120. Its negative end stays
# clear of the servo's single-turn boundary. J2 meets its yoke near 30.
# J6 binds near -58. J7 pinched its cable against the hand bracket near -70.
# J1 stays off the side where the power supply and wiring stand on the table.
LIMITS = (-5, 150), (-90, 27), (-90, 90), (-85, 115), (-90, 90), (-50, 75), (-60, 60)
# Elbow folded, the hand held up in front of the post. J1 and J2 swing freely without torque
# and this is where the arm balances, touching nothing even if that is 7 degrees out. The
# elbow sags without torque, so it keeps its own.
REST = 31, -4, 0, 105, 30, -48, 0
# A little more than BENCH_PACE, to close a gap: deg/s and deg/s².
SPEED = 60, 60, 75, 66, 52, 52, 52
ACCELERATION = 180, 180, 260, 220, 180, 180, 180

# Capsules in metres: the links' radii include the printed yokes.
UPPER, FOREARM, HAND = .035, .045, .045
FOREARM_LENGTH = .182  # Elbow to wrist pitch
PALM = .033            # The hand's flat side, which is all that can meet the table
HAND_LENGTH = .085     # Wrist roll to the end of the palm
# In the wrist roll frame: the open jaws with their shells, and the camera on its arm.
JAWS = (-.012, -.035, -.125), (-.012, .035, -.125), .026
CAMERA = (.02, 0, -.02), (.08, 0, -.015), .024
# PincOpen crank linkage in mm, in the plane of the closed jaws, from its CAD files.
# The motor turns a crank at MOTOR. A rod joins its pin to the horn of the inner finger
# rod, which pivots at PIVOT and moves its jaw on a 40 mm radius.
MOTOR, PIVOT, HORN, PIN = (-18.04, 0), (0, -32.5), (-18.54, -42.92), (-21.58, -10.41)
JAWS_CLOSED, JAWS_OPEN = 4080, .06  # Ticks with the pads touching, and metres. Opening lowers the ticks.
# The table top, and its far edge, just in front of the post: about a centimetre above and two
# in front of where the closed jaws and the palm have touched them.
TABLE, EDGE = .03, .06
POST = (0, 0, TABLE), (0, 0, SHOULDER_HEIGHT-.05), .022
FOOT = (0, 0, TABLE), (0, 0, TABLE+.12), .04
# Two lever clamps hold the foot at the table's far edge, where the arm swings forward.
CLAMP = (.05, -.04, TABLE+.015), (.1, .05, TABLE+.015), .045
HOUSING = (0, -.04, SHOULDER_HEIGHT), (0, .05, SHOULDER_HEIGHT), .055
MARGIN, SLACK = .012, .004


def to_servo(number, degrees):
    return round(ZERO[number]+SIGN[number]*degrees*TICKS)


def _crank(gap):
    """Degrees the motor turns from closed for this many metres between the pads."""
    turn = math.radians(-30)-math.asin(gap/.08-.5)
    x, y = HORN[0]-PIVOT[0], HORN[1]-PIVOT[1]
    horn = (PIVOT[0]+x*math.cos(turn)-y*math.sin(turn)-MOTOR[0], PIVOT[1]+x*math.sin(turn)+y*math.cos(turn)-MOTOR[1])
    crank, rod, reach = math.dist(MOTOR, PIN), math.dist(PIN, HORN), math.hypot(*horn)
    pin = math.atan2(horn[1], horn[0])-math.acos((crank**2+reach**2-rod**2)/(2*crank*reach))
    start = math.atan2(PIN[1]-MOTOR[1], PIN[0]-MOTOR[0])
    return math.degrees((start-pin) % math.tau)


def to_jaws(gap):
    return round(JAWS_CLOSED-_crank(clamp(gap, 0, JAWS_OPEN))*TICKS)


def from_jaws(ticks):
    """Metres between the pads, by halving: the crank only ever opens them."""
    low, high = 0., JAWS_OPEN
    for _ in range(12):
        middle = (low+high)/2
        low, high = (middle, high) if to_jaws(middle) > ticks else (low, middle)
    return (low+high)/2


def from_servo(number, ticks):
    return SIGN[number]*(ticks-ZERO[number])/TICKS


def to_turns(degrees):
    return SHOULDER_ZERO+degrees*TURNS


def from_turns(turns):
    return (turns-SHOULDER_ZERO)/TURNS


def clip(pose):
    return [clamp(v, *limit) for v, limit in zip(pose, LIMITS)]


def links(pose):
    """Centre lines of the upper arm, forearm, hand, jaws and camera for seven joint angles in degrees."""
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
             transform(roll, (GEOMETRY['tool_offset'][0], 0, -HAND_LENGTH))),
            *((transform(roll, start), transform(roll, end)) for start, end, _ in (JAWS, CAMERA)))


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


def _capsule(a, b, size):
    """A capsule with its middle and the radius of the ball around it."""
    return a, b, size, [(p+q)/2 for p, q in zip(a, b)], math.dist(a, b)/2+size


SIZES = UPPER, FOREARM, HAND, JAWS[2], CAMERA[2]
FIXED = [_capsule(*part) for part in (POST, FOOT, CLAMP, HOUSING)]


def _off_table(a, b):
    """Metres from the line ab to the table, negative inside it."""
    nearest = math.inf
    for k in (0, .25, .5, .75, 1):
        x, z = a[0]+(b[0]-a[0])*k-EDGE, a[2]+(b[2]-a[2])*k-TABLE
        nearest = min(nearest, math.hypot(max(x, 0), max(z, 0))+min(max(x, z), 0))
    return nearest


def clearance(pose):
    """Metres between the moving links and the post, foot, motor housing, table and each other."""
    upper, forearm, hand, jaws, camera = (_capsule(*link, size) for link, size in zip(links(pose), SIZES))
    nearest = min(_off_table(*link[:2])-size for link, size in (
        (forearm, FOREARM), (hand, PALM), (jaws, JAWS[2]), (camera, CAMERA[2])))
    for link, obstacles in ((upper, FIXED[:3]), (forearm, FIXED), *((end, (*FIXED, upper)) for end in (hand, jaws, camera))):
        a, b, size, middle, reach = link
        for c, d, radius, centre, extent in obstacles:
            # Most pairs are too far apart to matter. Skip their exact distance.
            if math.dist(middle, centre)-reach-extent < nearest:
                nearest = min(nearest, gap(a, b, c, d)-size-radius)
    return nearest


def over_edge(pose):
    """Whether the hand hangs in front of the table's far edge, lower than the table top."""
    return any(x > EDGE and z < TABLE for link in links(pose)[2:4] for x, _, z in link)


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
        """Advance dt seconds towards target, itself moving at the given deg/s.

        A lower speed also gathers and sheds it more gently. Braking for clearance keeps its full strength."""
        goal, wanted, slower = clip(target), [], []
        for i in range(len(goal)):
            error, top, a = goal[i]-self.pose[i], SPEED[i]*speed, ACCELERATION[i]
            # A target pinned at a limit is standing still.
            lead = clamp(moving[i], -top, top) if goal[i] == target[i] else 0
            approach = math.copysign(min(self.gain*abs(error), math.sqrt(2*a*speed*.6*abs(error))), error)
            now = self.velocity[i]
            down, up = (a if now > 0 else a*speed), (a if now < 0 else a*speed)
            wanted.append(clamp(clamp(lead+approach, -top, top), now-down*dt, now+up*dt))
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
