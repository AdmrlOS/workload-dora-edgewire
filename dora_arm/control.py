"""One operator, bounded command freshness, and an overwrite-only Dora handoff."""
import math
import re
import threading
import time
from .blocks import validate_action
from .model import HOME, validate_positions, inverse_kinematics

GESTURE = re.compile(r'[0-9a-f]{32}')
FIRST_TARGET = .5
MANUAL_TIMEOUT = .25


class ControlGate:
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.owner, self.owner_until, self.active_until = None, 0.0, 0.0
        self.last_sequence, self.pending = 0, None
        # Manual targets are consumed only by the calibrated motor worker.
        # Keep them out of the simulator, recordings and task command stream.
        self.manual = None

    def reserve_manual(self, session, gesture):
        """Invalidate a slow motor start if release or takeover arrives during it."""
        with self.lock:
            now = self.clock()
            if self.owner != session or now >= self.owner_until or self.manual:
                raise ValueError('Take control and release the previous gesture first.')
            self.manual = dict(session=session, gesture=gesture, until=None, target=None)
            self.active_until = self.owner_until

    def begin_manual(self, session, gesture):
        """Only a prepared, still-owned session can start sending targets."""
        with self.lock:
            m, now = self.manual, self.clock()
            if (not m or m['session'] != session or m['gesture'] != gesture or m['until'] is not None or
                    self.owner != session or now >= self.owner_until):
                raise ValueError('Manual start interrupted. Release and drag again.')
            self.active_until = m['until'] = now+FIRST_TARGET
            return self.active_until

    def end_manual(self, session):
        with self.lock:
            if self.manual and self.manual['session'] == session:
                self.manual = None
                self.active_until = 0.

    def manual_target(self, session, gesture):
        """Read the latest live packet, or None while waiting for the first one."""
        with self.lock:
            m, now = self.manual, self.clock()
            if (not m or m['until'] is None or m['gesture'] != gesture or m['session'] != session or
                    self.owner != session or now >= min(m['until'], self.owner_until)):
                raise ValueError('Manual control ended. The arm is holding.')
            return m['target']

    def claim(self, session, *, take_idle=False):
        with self.lock:
            now = self.clock()
            if self.owner and self.owner != session and now < self.owner_until and (not take_idle or now < self.active_until):
                raise ValueError('Another operator owns control')
            if self.owner != session:
                self.last_sequence = 0
            if self.owner != session or now >= self.owner_until:
                self.manual = None
            if take_idle:
                self.active_until = now + 0.45
            self.owner, self.owner_until = session, now+1.5
            if self.manual and self.manual['until'] is None:
                self.active_until = self.owner_until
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
            if 'manual' in data:
                gesture, m = data['manual'], self.manual
                if (not isinstance(gesture, str) or not GESTURE.fullmatch(gesture) or
                        not m or m['session'] != session or gesture != m['gesture'] or
                        m['until'] is None or now >= m['until']):
                    raise ValueError('Manual gesture expired. Release and drag again.')
                if (stop or reset or cartesian or reset_scene or data.get('random_ball')
                        or 'block_action' in data or 'block_id' in data):
                    raise ValueError('Manual control accepts only joint and gripper targets.')
                self.last_sequence, self.owner_until = seq, now+1.5
                if not enabled:
                    # End only this gesture. Never publish a release pose to Dora.
                    self.manual, self.active_until = None, 0.
                    return dict(sequence=seq, accepted=True)
                self.active_until = m['until'] = min(now+MANUAL_TIMEOUT, challenge_deadline)
                m['target'] = dict(sequence=seq, positions=positions, until=m['until'])
                return dict(sequence=seq, accepted=True)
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
            # An ordinary release invalidates the grant before the next feed
            # tick, even if another manual packet immediately follows it.
            self.manual = None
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
                self.manual = None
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
