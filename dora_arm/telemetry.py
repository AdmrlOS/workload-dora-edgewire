"""Dora observations. Rendering and round-trip measurement consume driver feedback."""
import copy
import math
import os
import threading
import time
import uuid
from collections import deque
from .model import JOINTS, GEOMETRY, HOME
from .physics import DROP_ZONE, DROP_RADIUS, BALL_HOME, PICKUP_AREA, APPROACH_HEIGHT, LIFT_HEIGHT

TOPICS = {
    'joint_states': ('dora_arm/JointState', 200),
    'arm/ball_state': ('dora_arm/BallState', 200),
    'arm/feedback': ('dora_arm/ArmFeedback', 200),
    'arm/controller_status': ('dora_arm/ControllerStatus', 200),
    'arm/recording': ('dora_arm/RecordingStatus', 0),
    'diagnostics': ('dora_arm/GraphDiagnostics', 2),
    'arm/teleop_metrics': ('dora_arm/TeleopMetrics', 0),
}


class Store:
    def __init__(self, boot_id=None, revision=None, clock=time.monotonic):
        self.lock, self.clock = threading.Lock(), clock
        self.boot_id = boot_id or os.environ.get('DEMO_BOOT_ID') or str(uuid.uuid4())
        self.gem = {}
        self.viewers = {}
        self.revision = revision or os.environ.get('IMAGE_REVISION','development')
        self.started, self.sequence = clock(), 0
        self.values = {}
        self.counts = {key:0 for key in TOPICS}
        self.times = {key:deque(maxlen=150) for key in TOPICS}

    def update(self, topic, value, sampled_at=None):
        with self.lock:
            self.values[topic] = value
            self.counts[topic] += 1
            self.times[topic].append(self.clock() if sampled_at is None else sampled_at)

    def watch(self, session):
        """Note that a control session was just served, and forget the ones that ended."""
        now = self.clock()
        self.viewers = {k: at for k, at in self.viewers.items() if now-at < 1} | {session: now}

    def watched(self, session):
        return self.clock()-self.viewers.get(session, -math.inf) < 1

    def latest(self, topic):
        """The newest value and its sample time. Values are replaced, never changed."""
        with self.lock:
            return (self.values[topic], self.times[topic][-1]) if self.times[topic] else None

    def advance(self):
        with self.lock: self.sequence += 1

    def feedback_snapshot(self):
        with self.lock:
            return dict(type='feedback',boot_id=self.boot_id,
                feedback=copy.deepcopy(self.values.get('arm/feedback')))

    def snapshot(self):
        with self.lock:
            now, topics = self.clock(), {}
            for name,(kind,target) in TOPICS.items():
                history = self.times[name]
                recent = [t for t in history if now-t < 2.0]
                hz = (len(recent)-1)/(recent[-1]-recent[0]) if len(recent)>1 else 0
                age = now-history[-1] if history else None
                topics[name] = dict(type=kind, target_hz=target, received=self.counts[name],
                    hz=round(hz,1), age_ms=round(age*1000,1) if age is not None else None,
                    fresh=age is not None and (target==0 or age<max(0.5,2.5/target)))
            return dict(runtime="dora", schema_version=3, boot_id=self.boot_id, image_revision=self.revision,
                gem=copy.copy(self.gem), recording=copy.copy(self.values.get('arm/recording')),
                sequence=self.sequence, uptime_s=round(now-self.started,2),
                healthy=all(t['fresh'] for t in topics.values() if t['target_hz'] > 0), topics=topics,
                observations=copy.deepcopy(self.values),
                arm=dict(model="gem",joints=JOINTS, geometry=GEOMETRY, home=HOME, simulated=True,control_hz=200,command_hz=50,
                    capabilities=dict(cartesian=True,physics=True,random_ball=True),scene=dict(ball_home=BALL_HOME,drop_zone=DROP_ZONE,drop_radius=DROP_RADIUS,
                        pickup_area=PICKUP_AREA,approach_height=APPROACH_HEIGHT,lift_height=LIFT_HEIGHT)))
