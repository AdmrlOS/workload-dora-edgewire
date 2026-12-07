"""Joint limits, kinematics and bounded-rate servo model. No browser simulation."""
import math

JOINTS = [
    dict(name='base_yaw', label='Base', unit='rad', lower=-2.8, upper=2.8, speed=2.8, home=-0.17985349979247825),
    dict(name='shoulder', label='Shoulder', unit='rad', lower=-0.5, upper=1.5, speed=2.2, home=0.6759054058747921),
    dict(name='elbow', label='Elbow', unit='rad', lower=-1.6, upper=1.6, speed=2.8, home=1.1086378600338302),
    dict(name='wrist_pitch', label='Wrist pitch', unit='rad', lower=-1.5, upper=1.5, speed=3.5, home=1.2154567340913776),
    dict(name='wrist_roll', label='Wrist roll', unit='rad', lower=-2.8, upper=2.8, speed=4.0, home=0.0),
    dict(name='gripper', label='Gripper', unit='m', lower=0.0, upper=0.06, speed=0.12, home=0.06),
]
HOME = [j['home'] for j in JOINTS]
GEOMETRY = dict(base_height=0.22, links=[0.44, 0.36, 0.16])
PERIOD = 0.005


def clamp(value, low, high):
    return max(low, min(high, value))


def validate_positions(values):
    if not isinstance(values, (list, tuple)) or len(values) != 6:
        raise ValueError('exactly six joint positions are required')
    for value, joint in zip(values, JOINTS):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('joint positions must be finite numbers')
        if not joint['lower'] <= value <= joint['upper']:
            raise ValueError('joint target is outside configured limits: ' + joint['name'])
    return list(map(float, values))


def kinematics(q):
    x, z, angle = 0.0, GEOMETRY['base_height'], 0.0
    points = [[0.0, 0.0, z]]
    for length, pitch in zip(GEOMETRY['links'], q[1:4]):
        angle += pitch
        x += length * math.sin(angle)
        z += length * math.cos(angle)
        points.append([x*math.cos(q[0]), x*math.sin(q[0]), z])
    return points


def tool_tip(q):
    point = kinematics(q)[-1]
    pitch = sum(q[1:4])
    return [point[0]+0.15*math.sin(pitch)*math.cos(q[0]),
            point[1]+0.15*math.sin(pitch)*math.sin(q[0]),
            point[2]+0.15*math.cos(pitch)]


def inverse_kinematics(target, seed, pitch=3.0):
    """Analytic tool-position IK at a requested pitch, with bounded joint solutions."""
    if (not isinstance(target,(list,tuple)) or len(target)!=3 or
        any(type(v) not in (int,float) or not math.isfinite(v) for v in target) or
        type(pitch) not in (int,float) or not math.isfinite(pitch) or not -3.6 <= pitch <= 4.6):
        raise ValueError('Tool target and pitch must be finite coordinates')
    x,y,z = target
    if z < 0.024 or z > 1.4 or math.hypot(x,y) > 1.2:
        raise ValueError('Tool target is outside the demo workspace')
    yaw = math.atan2(y,x) if math.hypot(x,y)>0.001 else seed[0]
    r = math.hypot(x,y)-(GEOMETRY['links'][2]+0.15)*math.sin(pitch)
    h = z-GEOMETRY['base_height']-(GEOMETRY['links'][2]+0.15)*math.cos(pitch)
    a,b = GEOMETRY['links'][:2]
    cosine = (r*r+h*h-a*a-b*b)/(2*a*b)
    if abs(cosine)>1.0000001: raise ValueError('Tool target is out of reach')
    candidates=[]
    for elbow in (math.acos(clamp(cosine,-1,1)),-math.acos(clamp(cosine,-1,1))):
        shoulder = math.atan2(r,h)-math.atan2(b*math.sin(elbow),a+b*math.cos(elbow))
        q=[yaw,shoulder,elbow,pitch-shoulder-elbow,seed[4],seed[5]]
        if all(j['lower'] <= v <= j['upper'] for v,j in zip(q,JOINTS)) and all(p[2]>=0.08 for p in kinematics(q)[1:]):
            candidates.append(q)
    if not candidates: raise ValueError('Tool target exceeds joint or floor limits')
    return min(candidates,key=lambda q:sum((a-b)**2 for a,b in zip(q,seed)))


class ArmController:
    def __init__(self):
        self.positions = HOME[:]
        self.feedback_at = -math.inf
        self.command = None
        self.stop_latched = False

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
            seed[5] = command['positions'][5]
            accepted['positions'] = inverse_kinematics(command['tool_target'], seed, command['tool_pitch'])
        if command['stop']:
            self.stop_latched = True
        elif command['reset_stop'] and not command['enabled']:
            self.stop_latched = False
        self.command = accepted
        return True

    def servo(self, now):
        cmd = self.command
        mode, velocity = 'holding', [0.0]*6
        if self.stop_latched:
            mode = 'stop_latched'
        elif now-self.feedback_at > 0.2:
            mode = 'feedback_timeout'
        elif cmd and cmd['enabled'] and now >= cmd['valid_until_monotonic_s']:
            mode = 'command_timeout'
        elif cmd and cmd['enabled']:
            for i, joint in enumerate(JOINTS):
                error = cmd['positions'][i]-self.positions[i]
                if abs(error) > (0.0005 if i == 5 else 0.003):
                    velocity[i] = clamp(error*12.0, -joint['speed'], joint['speed'])
            mode = 'moving' if any(velocity) else 'at_target'
        deadline = min(cmd['valid_until_monotonic_s'], now+0.12) if any(velocity) else now+0.12
        return dict(session_id=cmd['session_id'] if cmd else '', sequence=cmd['sequence'] if cmd else 0,
                    reset_scene=bool(cmd and cmd.get('reset_scene') and not cmd['enabled']),
                    velocities=velocity, valid_until_monotonic_s=deadline,
                    stop_latched=self.stop_latched, mode=mode,
                    bridge_received_monotonic_s=cmd.get('bridge_received_monotonic_s',0.0) if cmd else 0.0,
                    controller_processed_monotonic_s=cmd.get('controller_processed_monotonic_s',0.0) if cmd else 0.0)


class ArmPlant:
    def __init__(self):
        self.positions, self.velocities = HOME[:], [0.0]*6
        self.tick, self.workspace_limited = 0, False

    def step(self, servo, now, dt=PERIOD):
        velocity = servo['velocities'] if servo and now < servo['valid_until_monotonic_s'] and not servo['stop_latched'] else [0.0]*6
        velocity = [clamp(v, -j['speed'], j['speed']) if math.isfinite(v) else 0.0 for v,j in zip(velocity,JOINTS)]
        candidate = [clamp(q+v*min(dt,0.04),j['lower'],j['upper']) for q,v,j in zip(self.positions,velocity,JOINTS)]
        self.workspace_limited = any(p[2] < 0.08 for p in kinematics(candidate)[1:]) or tool_tip(candidate)[2] < 0.024
        if self.workspace_limited:
            velocity = [0.0]*6
        else:
            self.positions = candidate
        self.velocities = velocity
        self.tick += 1
