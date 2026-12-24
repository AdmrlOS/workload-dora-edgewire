"""GEM follower simulation. Joint-space limits and rates are not motor calibration."""
import math


def revolute(name, label, low, high, speed):
    return dict(name=name, label=label, unit='rad', lower=math.radians(low),
                upper=math.radians(high), speed=speed)


JOINTS = [
    revolute('shoulder_pitch', 'Shoulder pitch', -135, 180, 2.2),
    revolute('shoulder_roll', 'Shoulder roll', -135, 35, 2.2),
    revolute('upper_arm_roll', 'Upper arm twist', -90, 90, 2.8),
    revolute('elbow_pitch', 'Elbow', -121, 121, 2.8),
    revolute('forearm_roll', 'Forearm twist', -90, 90, 3.5),
    revolute('wrist_pitch', 'Wrist pitch', -80, 80, 3.5),
    revolute('wrist_roll', 'Wrist roll', -80, 80, 4.0),
    dict(name='gripper', label='PincOpen', unit='m', lower=0.0, upper=0.06, speed=0.12),
]
# GEM follower joint origins, in metres in the preceding link frame. The
# shoulder mount is raised above the bench and faces +X in this demo.
# Shorter 30 mm square post. The tube is the only resized component.
TUBE_LENGTH = .315
SHOULDER_HEIGHT = .160648 + TUBE_LENGTH
GEOMETRY = dict(
    tube_length=TUBE_LENGTH,
    offsets=[[0, .0295, SHOULDER_HEIGHT], [.0318, .07013, 0], [-.03105, 0, -.1345],
             [.000325, -.03342, -.088087], [0, .03355, -.1345],
             [0, .0187, -.0472], [.0187, -.0187, -.050539]],
    axes=[[0, -1, 0], [-1, 0, 0], [0, 0, 1], [0, 1, 0],
          [0, 0, 1], [0, -1, 0], [-1, 0, 0]],
    tool_offset=[-.0119, 0, -.127],  # estimated centre between the PincOpen pads
    # Optical centres in metres. J7 moves with the PincOpen. The second U20
    # sits on a fixed bench stand so the shoulder does not obscure the tray.
    cameras={
        'wrist': dict(frame='joint_7', eye=[.086, 0, -.011],
                      forward=[-.5, 0, -.8660254], up=[.8660254, 0, -.5],
                      width=1280, height=720, hfov_deg=102),
        'head': dict(frame='base_link', eye=[.545, -.30, .46],
                     forward=[-.435, .4, -.22], up=[0, 0, 1],
                     width=1920, height=1080, hfov_deg=102),
    },
)
PERIOD = 0.005
# What the motors on the bench arm sustain, the gripper in m/s and m/s². J1 to J4 measured moving together on
# the 7.4 V servo supply: speed in rad/s and acceleration in rad/s².
# With the gripper's weight J7 trailed by 15 degrees at 1.6 rad/s, which ended a session.
# It now trails by 4. The others are slowed as a precaution.
# The simulated arm keeps to this while the real one copies it.
BENCH_PACE = [(1.6, 6.), (1.8, 8.), (2.3, 14.), (1.8, 8.),
              (1.3, 5.), (1.3, 5.), (1., 3.5), (.06, .6)]
JOINT_FLOOR, TIP_FLOOR = .045, .024


def clamp(value, low, high):
    return max(low, min(high, value))


def validate_positions(values):
    if not isinstance(values, (list, tuple)) or len(values) != len(JOINTS):
        raise ValueError('GEM requires seven joint angles and one gripper gap')
    for value, joint in zip(values, JOINTS):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('joint positions must be finite numbers')
        if not joint['lower'] <= value <= joint['upper']:
            raise ValueError('joint target is outside configured limits: ' + joint['name'])
    return list(map(float, values))


def rotate_local(quat, axis, angle):
    """Compose a local joint rotation with a world orientation (x, y, z, w)."""
    x, y, z, w = quat
    s, c = math.sin(angle/2), math.cos(angle/2)
    i, j, k = (a*s for a in axis)
    return (w*i+x*c+y*k-z*j, w*j+y*c+z*i-x*k, w*k+z*c+x*j-y*i, w*c-x*i-y*j-z*k)


def transform(frame, offset):
    """World coordinates of a local point. Uses v + 2 q_xyz × (q_xyz × v + w v)."""
    origin, (x, y, z, w) = frame
    a, b, c = offset
    i, j, k = y*c-z*b+w*a, z*a-x*c+w*b, x*b-y*a+w*c
    return [origin[0]+a+2*(y*k-z*j), origin[1]+b+2*(z*i-x*k), origin[2]+c+2*(x*j-y*i)]


def joint_frames(q):
    frame = ([0, 0, 0], (0, 0, 0, 1))
    frames = []
    for d, axis, angle in zip(GEOMETRY['offsets'], GEOMETRY['axes'], q[:-1], strict=True):
        frame = transform(frame, d), rotate_local(frame[1], axis, angle)
        frames.append(frame)
    return frames


def kinematics(q):
    return [p for p, _ in joint_frames(q)]


def grasp_point(wrist):
    return transform(wrist, GEOMETRY['tool_offset'])


def tool_tip(q):
    return grasp_point(joint_frames(q)[-1])


def inverse_kinematics(target, seed, pitch=3.0):
    """Elbow-forward, zero-twist branch for the tray. Preserve the gripper gap.

    With J3 and J5 neutral, J2 to J6 is a two-link chain in a tilted plane.
    Solve the elbow by the cosine rule, then find the two shoulder angles.
    Iterate only to compensate the short off-axis J6/J7 wrist. Manual joint
    commands retain all seven independent axes.
    """
    if (not isinstance(target, (list, tuple)) or len(target) != 3 or
        any(type(v) not in (int, float) or not math.isfinite(v) for v in target) or
        type(pitch) not in (int, float) or not math.isfinite(pitch) or not -3.6 <= pitch <= 4.6):
        raise ValueError('Tool target and pitch must be finite coordinates')
    if target[2] < TIP_FLOOR or max(map(abs, target)) > 1.4:
        raise ValueError('Tool target is outside the demo workspace')
    base, shoulder, upper, elbow, lower, wrist, hand = GEOMETRY['offsets']
    tx, _, tz = GEOMETRY['tool_offset']
    a, b = -upper[2]-elbow[2], -lower[2]-wrist[2]
    dx, dy = shoulder[0]+upper[0]+elbow[0], elbow[1]+lower[1]+wrist[1]
    theta = math.pi-pitch  # pitch pi aims straight down
    reach, lean = 0., 0.
    for _ in range(16):
        # Aim the tool along [sin(theta), 0, -cos(theta)] in the bench frame.
        sr, cr = math.sin(reach), math.cos(reach)
        sl, cl = math.sin(lean), math.cos(lean)
        bend = math.atan2(math.sin(reach-theta), cl*math.cos(reach-theta))
        sb, cb = math.sin(bend), math.cos(bend)
        u = (hand[0]+tx)*cb + hand[2]*sb
        v = hand[1]
        w = -(hand[0]+tx)*sb + hand[2]*cb
        x = target[0]-base[0]+tz*math.sin(theta) - (cr*u + sr*(sl*v-cl*w))
        y = target[1]-base[1]-shoulder[1] - (cl*v+sl*w)
        z = target[2]-base[2]-tz*math.cos(theta) - (sr*u - cr*(sl*v-cl*w))
        cosine = (x*x+y*y+z*z-dy*dy-a*a-dx*dx-b*b)/(2*b*math.hypot(a, dx))
        # Intermediate iterations may overestimate the required reach.
        flex = math.acos(clamp(cosine, -1, 1))-math.atan2(dx, a)
        length = a+b*math.cos(flex)
        new_lean = math.atan2(dy, length)-math.asin(clamp(y/math.hypot(dy, length), -1, 1))
        new_reach = math.atan2(x, -z)-math.atan2(dx-b*math.sin(flex),
                            math.sin(new_lean)*dy+math.cos(new_lean)*length)
        if abs(reach-new_reach)+abs(lean-new_lean) < 1e-10:
            break
        reach, lean = new_reach, new_lean

    bend = math.atan2(math.sin(reach-theta), math.cos(lean)*math.cos(reach-theta))
    roll = math.asin(-math.sin(lean)*math.cos(reach-theta))
    q = [reach, lean, 0., flex, 0., flex-bend, roll, seed[-1]]
    frames = joint_frames(q)
    if (any(not j['lower'] <= v <= j['upper'] for v, j in zip(q, JOINTS)) or
        min(p[2] for p, _ in frames) < JOINT_FLOOR or math.dist(grasp_point(frames[-1]), target) > 1e-6):
        raise ValueError('Tool target exceeds joint or floor limits')
    return q


# Start directly over the pickup position at a known reachable pose.
HOME_TOOL = [.15, .025, .11]
HOME = inverse_kinematics(HOME_TOOL, [0.] * 7 + [JOINTS[-1]['upper']])
for joint, value in zip(JOINTS, HOME):
    joint['home'] = value


class ArmController:
    def __init__(self):
        self.positions = HOME[:]
        self.feedback_at = -math.inf
        self.command = None
        self.stop_latched = False
        self.velocity, self.servo_at = [0.0]*len(JOINTS), math.inf

    def accept(self, command, now):
        validate_positions(command['positions'])
        previous = self.command
        if previous and previous['session_id'] == command['session_id'] and command['sequence'] <= previous['sequence']:
            return False
        if not command['stop'] and command['valid_until_monotonic_s'] <= now:
            return False
        accepted = dict(command, controller_processed_monotonic_s=now)
        if command.get('cartesian') and command['enabled'] and not self.stop_latched and not command['stop']:
            seed = self.positions[:]
            seed[-1] = command['positions'][-1]
            accepted['positions'] = inverse_kinematics(command['tool_target'], seed, command['tool_pitch'])
        if command['stop']:
            self.stop_latched = True
        elif command['reset_stop'] and not command['enabled']:
            self.stop_latched = False
        self.command = accepted
        return True

    def _pace(self, wanted, now):
        """Ramp the joints as the bench motors can, and brake in time."""
        dt = clamp(now-self.servo_at, 0, .02)
        for i, (speed, ramp) in enumerate(BENCH_PACE):
            limit = speed
            if wanted[i]:
                error = abs(self.command['positions'][i]-self.positions[i])
                limit = min(speed, math.sqrt(1.4*ramp*error))
            wanted[i] = clamp(clamp(wanted[i], -limit, limit), self.velocity[i]-ramp*dt, self.velocity[i]+ramp*dt)

    def servo(self, now):
        cmd = self.command
        mode, velocity = 'holding', [0.0]*len(JOINTS)
        if self.stop_latched:
            mode = 'stop_latched'
        elif now-self.feedback_at > 0.2:
            mode = 'feedback_timeout'
        elif cmd and cmd['enabled'] and now >= cmd['valid_until_monotonic_s']:
            mode = 'command_timeout'
        elif cmd and cmd['enabled']:
            for i, joint in enumerate(JOINTS):
                error = cmd['positions'][i]-self.positions[i]
                if abs(error) > (0.0005 if joint['unit'] == 'm' else 0.003):
                    velocity[i] = clamp(error*12.0, -joint['speed'], joint['speed'])
            mode = 'moving' if any(velocity) else 'at_target'
        moving = any(velocity)
        if cmd and cmd.get('paced') and mode in ('moving', 'at_target', 'holding', 'command_timeout'):
            self._pace(velocity, now)
        self.velocity, self.servo_at = velocity, now
        scene_ready = bool(cmd and not cmd['enabled'] and mode == 'holding'
                           and now < cmd['valid_until_monotonic_s'])
        reset_scene = scene_ready and bool(cmd.get('reset_scene'))
        block_action = cmd.get('block_action') if scene_ready else None
        deadline = now+0.12
        if moving or reset_scene or block_action:
            deadline = min(deadline, cmd['valid_until_monotonic_s'])
        return dict(session_id=cmd['session_id'] if cmd else '', sequence=cmd['sequence'] if cmd else 0,
                    block_action=block_action, block_id=cmd.get('block_id') if block_action else None,
                    reset_scene=reset_scene, random_ball=bool(reset_scene and cmd.get('random_ball')),
                    velocities=velocity, valid_until_monotonic_s=deadline,
                    stop_latched=self.stop_latched, mode=mode,
                    bridge_received_monotonic_s=cmd.get('bridge_received_monotonic_s',0.0) if cmd else 0.0,
                    controller_processed_monotonic_s=cmd.get('controller_processed_monotonic_s',0.0) if cmd else 0.0)


class ArmPlant:
    def __init__(self):
        self.positions, self.velocities = HOME[:], [0.0]*len(JOINTS)
        self.tick, self.workspace_limited = 0, False

    def step(self, servo, now, dt=PERIOD):
        velocity = servo['velocities'] if servo and now < servo['valid_until_monotonic_s'] and not servo['stop_latched'] else [0.0]*len(JOINTS)
        if len(velocity) != len(JOINTS):
            velocity = [0.0]*len(JOINTS)
        velocity = [clamp(v, -j['speed'], j['speed']) if math.isfinite(v) else 0.0 for v,j in zip(velocity,JOINTS)]
        candidate = [clamp(q+v*min(dt,0.04),j['lower'],j['upper']) for q,v,j in zip(self.positions,velocity,JOINTS)]
        frames = joint_frames(candidate)
        self.workspace_limited = min(p[2] for p, _ in frames) < JOINT_FLOOR or grasp_point(frames[-1])[2] < TIP_FLOOR
        if self.workspace_limited:
            velocity = [0.0]*len(JOINTS)
        else:
            self.positions = candidate
        self.velocities = velocity
        self.tick += 1
