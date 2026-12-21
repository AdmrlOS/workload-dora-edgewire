"""One operator, bounded command freshness, and an overwrite-only Dora handoff."""
import math
import threading
import time
from .blocks import validate_action
from .model import HOME, validate_positions, inverse_kinematics


class ControlGate:
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.owner, self.owner_until, self.active_until = None, 0.0, 0.0
        self.last_sequence, self.pending = 0, None

    def claim(self, session, *, take_idle=False):
        with self.lock:
            now = self.clock()
            if self.owner and self.owner != session and now < self.owner_until and (not take_idle or now < self.active_until):
                raise ValueError('Another operator owns control')
            if self.owner != session:
                self.last_sequence = 0
            if take_idle:
                self.active_until = now + 0.45
            self.owner, self.owner_until = session, now+1.5
            return True

    def submit(self, session, data, challenge_deadline):
        with self.lock:
            now = self.clock()
            if self.owner != session or now >= self.owner_until:
                raise ValueError('Take control before sending a command')
            seq = data.get('sequence')
            if type(seq) is not int or not 1 <= seq < 2**53 or seq <= self.last_sequence:
                raise ValueError('Command sequence must advance')
            for key in ('enabled', 'stop', 'reset_stop', 'cartesian', 'reset_scene', 'random_ball'):
                if type(data.get(key, False)) is not bool:
                    raise ValueError('Control flags must be booleans')
            stop, reset, enabled = data.get('stop',False), data.get('reset_stop',False), data.get('enabled',False)
            if not stop and (not math.isfinite(challenge_deadline) or challenge_deadline <= now):
                raise ValueError('Command is stale; wait for fresh device feedback')
            if reset and enabled:
                raise ValueError('Release motion before resetting stop')
            validate_action(data)
            positions = validate_positions(data.get('positions'))
            cartesian, reset_scene = data.get('cartesian',False), data.get('reset_scene',False)
            tool_target, tool_pitch = data.get('tool_target',[0.0]*3), data.get('tool_pitch',3.0)
            random_ball = data.get('random_ball', False)
            if random_ball and not reset_scene:
                raise ValueError('Random ball requires a scene reset')
            if reset_scene and (enabled or stop or reset):
                raise ValueError('Release motion before resetting the scene')
            if cartesian and enabled and not stop:
                inverse_kinematics(tool_target,positions,tool_pitch)
            else:
                cartesian, tool_target, tool_pitch = False, [0.0]*3, 3.0
            self.last_sequence, self.owner_until = seq, now+1.5
            self.pending = dict(session_id=session, sequence=seq, positions=positions,
                enabled=enabled, stop=stop, reset_stop=reset, bridge_received_monotonic_s=now,
                cartesian=cartesian, tool_target=list(tool_target), tool_pitch=float(tool_pitch), reset_scene=reset_scene,
                random_ball=random_ball,
                valid_until_monotonic_s=min(now+0.35,challenge_deadline) if not stop else now+0.35)
            for key in ('block_action', 'block_id'):
                if key in data:
                    self.pending[key] = data[key]
            self.active_until = self.pending['valid_until_monotonic_s'] if enabled else 0.0
            return dict(sequence=seq, accepted=True)

    def release(self, session):
        with self.lock:
            if self.owner == session:
                self.owner, self.owner_until, self.active_until = None, 0.0, 0.0
                if self.pending and self.pending['session_id'] == session:
                    # Invalidate motion immediately; also survives a dropped close frame via the lease.
                    self.pending.pop('block_action', None)
                    self.pending.pop('block_id', None)
                    self.pending = dict(self.pending, enabled=False, reset_stop=False, reset_scene=False, random_ball=False,
                        sequence=self.last_sequence+1, valid_until_monotonic_s=self.clock()+0.35)

    def latest(self):
        with self.lock:
            return dict(self.pending) if self.pending else None

    def status(self, session):
        with self.lock:
            active = self.owner is not None and self.clock() < self.owner_until
            return dict(owned=active and self.owner==session, busy=active and self.owner!=session)
