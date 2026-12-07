"""Device-side sphere physics and a geometric parallel-jaw grasp constraint.

Metres, seconds, Z up. This deliberately small model has gravity, restitution,
floor friction and release velocity. It is not a contact/torque model for hardware.
"""
import math
from .model import clamp, tool_tip

BALL_RADIUS = 0.024
BALL_HOME = [0.66, -0.12, BALL_RADIUS]
DROP_ZONE = [0.55, 0.38, 0.0]
APPROACH_HEIGHT = 0.18
LIFT_HEIGHT = 0.24
# Ball-centre limits. This entire sector supports a down-facing grasp and
# vertical lift, with margin inside the configured arm joint limits.
PICKUP_AREA = dict(inner_radius=0.625, outer_radius=0.70, min_yaw=-1.1, max_yaw=1.1)


class BallWorld:
    def __init__(self):
        self.position, self.velocity = BALL_HOME[:], [0.0]*3
        self.grasped, self.placed = False, False
        self.last_tool, self.last_gap = None, 0.06
        self.reset_sequence = 0

    def reset(self, sequence):
        self.position, self.velocity = BALL_HOME[:], [0.0]*3
        self.grasped, self.placed = False, False
        self.last_tool, self.last_gap = None, 0.06
        self.reset_sequence = sequence

    def step(self, joints, dt):
        dt = clamp(dt, 0.0, 0.04)
        if not dt: return
        tool, gap = tool_tip(joints), joints[5]
        tool_velocity = [(a-b)/dt for a,b in zip(tool,self.last_tool)] if self.last_tool else [0.0]*3
        opening = gap > BALL_RADIUS*2+0.006
        closing = gap < self.last_gap and gap <= BALL_RADIUS*2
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
            and math.dist(self.position[:2],DROP_ZONE[:2]) < 0.12
            and math.hypot(*self.velocity) < 0.05)
        self.last_tool, self.last_gap = tool, gap

    def contain_in_pickup_area(self):
        """Geometric tray constraint for free balls, with damped wall bounce."""
        x,y = self.position[:2]
        radius,angle = math.hypot(x,y), math.atan2(y,x)
        bounded_angle = clamp(angle,PICKUP_AREA['min_yaw'],PICKUP_AREA['max_yaw'])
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
        self.position[:2] = [bounded_radius*n for n in radial]
