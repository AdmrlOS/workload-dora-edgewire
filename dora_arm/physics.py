"""Device-side sphere physics and a geometric parallel-jaw grasp constraint.

Metres, seconds, Z up. This deliberately small model has gravity, restitution,
floor friction and release velocity. It is not a contact/torque model for hardware.
"""
import math
import random
from .model import HOME_TOOL, clamp, tool_tip

BALL_RADIUS = 0.024
BALL_HOME = [*HOME_TOOL[:2], BALL_RADIUS]
DROP_ZONE = [.125, .215, 0.0]
DROP_RADIUS = .05
APPROACH_HEIGHT = .085
LIFT_HEIGHT = .090
# Ball-centre limits. This entire sector supports a down-facing grasp and
# vertical lift, with margin inside the configured arm joint limits.
PICKUP_AREA = dict(center=[0., .1], inner_radius=.115, outer_radius=.290, min_yaw=-.62, max_yaw=1.15)


def pickup_min_yaw(radius):
    # Beyond the original 190 mm reach, trim the near edge of the sector
    # gradually to stay below the shoulder-roll limit during the lift.
    return PICKUP_AREA['min_yaw'] + .05*clamp((radius-.190)/.020, 0., 1.)


def valid_ball_pickup(x, y):
    """The ball model sees a subset of the tray, excluding the pad row."""
    cx, cy = PICKUP_AREA['center']
    radius = math.hypot(x-cx, y-cy)
    return (PICKUP_AREA['inner_radius'] <= radius <= PICKUP_AREA['outer_radius']
            and pickup_min_yaw(radius) <= math.atan2(y-cy, x-cx) <= .46)


def random_ball_position(previous, rng=random):
    """Sample the reachable tray, clear of the pad and the last pickup."""
    cx, cy = PICKUP_AREA['center']
    # Leave more than one grasp tolerance between starts. A fixed pickup
    # at HOME cannot grasp a randomized ball just by closing the fingers.
    for _ in range(24):
        radius = math.sqrt(rng.uniform(.120**2, .285**2))
        angle = rng.uniform(pickup_min_yaw(radius), .42)
        point = [cx+radius*math.cos(angle), cy+radius*math.sin(angle)]
        if (math.dist(point, DROP_ZONE[:2]) > math.sqrt(2)*DROP_RADIUS + BALL_RADIUS
                and math.dist(point, BALL_HOME[:2]) > .035
                and math.dist(point, previous[:2]) > .035):
            return [*point, BALL_RADIUS]
    # Bound the work in one servo tick even with a pathological random source.
    options = ([.120, .070, BALL_RADIUS], [.180, .130, BALL_RADIUS])
    return max(options, key=lambda p: math.dist(p[:2], previous[:2]))


class BallWorld:
    def __init__(self):
        self.reset(0)

    def reset(self, sequence, randomize=False):
        self.position = random_ball_position(self.position) if randomize else BALL_HOME[:]
        self.velocity = [0.0]*3
        self.grasped, self.placed = False, False
        # Establish the current gap on the first sample. A reset with the
        # gripper already closed must not synthesize a closing edge.
        self.last_tool, self.last_gap = None, None
        self.reset_sequence, self.randomized = sequence, randomize

    def step(self, joints, dt):
        dt = clamp(dt, 0.0, 0.04)
        if not dt: return
        tool, gap = tool_tip(joints), joints[-1]
        tool_velocity = [(a-b)/dt for a,b in zip(tool,self.last_tool)] if self.last_tool else [0.0]*3
        opening = gap > BALL_RADIUS*2+0.006
        closing = self.last_gap is not None and gap < self.last_gap and gap <= BALL_RADIUS*2
        if self.grasped and opening:
            self.grasped = False
            self.velocity = [clamp(v,-3.0,3.0) for v in tool_velocity]
        elif not self.grasped and closing and math.dist(tool,self.position) < 0.035:
            self.grasped = True
        if self.grasped:
            self.position, self.velocity = tool[:], tool_velocity
        else:
            # Semi-implicit integration with a resting-contact threshold.
            self.velocity[2] -= 9.81*dt
            self.position = [p+v*dt for p,v in zip(self.position,self.velocity)]
            if self.position[2] < BALL_RADIUS:
                self.position[2] = BALL_RADIUS
                self.velocity[2] = -self.velocity[2]*0.30 if self.velocity[2] < -0.18 else 0.0
                for i in (0,1):
                    self.velocity[i] *= math.exp(-7.5*dt)
                    if abs(self.velocity[i]) < 0.002: self.velocity[i] = 0.0
            self.contain_in_pickup_area()
        self.placed = (not self.grasped and self.position[2] <= BALL_RADIUS+0.002
            and math.dist(self.position[:2],DROP_ZONE[:2]) < DROP_RADIUS
            and math.hypot(*self.velocity) < 0.05)
        self.last_tool, self.last_gap = tool, gap

    def contain_in_pickup_area(self):
        """Geometric tray constraint for free balls, with damped wall bounce."""
        center = PICKUP_AREA['center']
        x, y = (p-c for p, c in zip(self.position, center))
        radius,angle = math.hypot(x,y), math.atan2(y,x)
        bounded_angle = clamp(angle,pickup_min_yaw(radius),PICKUP_AREA['max_yaw'])
        radial = [math.cos(bounded_angle),math.sin(bounded_angle)]
        tangent = [-radial[1],radial[0]]
        if angle != bounded_angle:
            speed = sum(v*n for v,n in zip(self.velocity,tangent))
            if (angle < bounded_angle and speed < 0) or (angle > bounded_angle and speed > 0):
                for i in (0,1):self.velocity[i] -= 1.30*speed*tangent[i]
        bounded_radius = clamp(radius,PICKUP_AREA['inner_radius'],PICKUP_AREA['outer_radius'])
        if radius != bounded_radius:
            speed = sum(v*n for v,n in zip(self.velocity,radial))
            if (radius < bounded_radius and speed < 0) or (radius > bounded_radius and speed > 0):
                for i in (0,1):self.velocity[i] -= 1.30*speed*radial[i]
        self.position[:2] = [c+bounded_radius*n for c, n in zip(center, radial)]
