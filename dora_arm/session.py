"""Application control session shared by WebSocket and EdgeWire UDP transports."""
import math
import secrets
import re
from collections import deque


class ControlSession:
    def __init__(self, store, gate, on_command=None, on_metrics=None, clock=None, captures=None):
        # Freshness tokens and their gate must share a monotonic time base.
        self.store, self.gate, self.clock = store, gate, gate.clock if clock is None else clock
        self.captures = captures
        self.on_command, self.on_metrics = on_command, on_metrics
        self.id, self.challenges = secrets.token_urlsafe(20), deque(maxlen=16)
        self.sequence = 0

    def state(self):
        token = secrets.token_urlsafe(16)
        self.challenges.append((token, self.clock()+0.45))
        self.sequence += 1
        self.store.watch(self.id)
        return dict(type='state', state=self.store.snapshot(), session_id=self.id,
                    freshness_token=token, operator=self.gate.status(self.id), session_sequence=self.sequence)

    def vouches(self, data):
        """Whether a motor request comes from this live viewer.

        Opening a cold reliable tunnel can outlast the initial challenge.
        Probe and legacy panel open never send commands to a bus.
        """
        now = self.clock()
        return self.id == data.get('session') and (data.get('action') in ('probe', 'unlock') or any(
            token == data.get('freshness_token') and now < deadline for token, deadline in self.challenges))

    def close(self):
        self.gate.release(self.id)
        self.store.viewers.pop(self.id, None)
        self.sequence += 1
        if self.on_command: self.on_command()

    def handle(self, data):
        if not isinstance(data, dict): raise ValueError('Object expected')
        kind = data.get('type')
        if kind == 'gem_stop':
            if hasattr(self.store, 'stop_skill'):
                self.store.stop_skill(data.get('run_id'))
            return None
        if kind == 'ping':
            nonce = data.get('nonce')
            if type(nonce) is not int or not 0 <= nonce < 2**53: raise ValueError('Invalid echo nonce')
            return dict(type='pong', nonce=nonce)
        if kind == 'claim':
            if (getattr(self.store, 'gem', {}).get('active') and not self.gate.status(self.id)['owned']):
                raise ValueError('Stop the active simulator task before taking control')
            self.gate.claim(self.id, take_idle=data.get('take_idle') is True)
            self.sequence += 1
            return dict(type='claimed', session_id=self.id, session_sequence=self.sequence)
        if kind == 'release':
            self.close()
            return dict(type='released', session_sequence=self.sequence)
        if kind == 'recording':
            request_id = data.get('request_id')
            action = data.get('action')
            if not isinstance(request_id, str) or not re.fullmatch('[a-f0-9]{16}', request_id):
                raise ValueError('Invalid recording request ID')
            try:
                if action not in ('record', 'replay', 'stop'):
                    raise ValueError('Unknown recording action')
                state = self.store.snapshot()
                if not self.captures or state.get('runtime') != 'dora' or not state['arm']['simulated']:
                    raise ValueError('The Dora simulator recorder is unavailable')
                motors = state.get('gem', {}).get('arm') or {}
                if motors.get('admiral') and action != 'stop':
                    raise ValueError('Simulator recordings are disabled on the physical arm.')
                if action == 'replay' and (motors.get('mirror') or {}).get('running') and not motors.get('demo'):
                    raise ValueError('Park the physical arm before replay')
                if action == 'replay' and state.get('gem', {}).get('active'):
                    raise ValueError('Stop the active simulator task before replay')
                token = data.get('freshness_token')
                if not any(value == token and expiry > self.clock() for value, expiry in self.challenges):
                    raise ValueError('Recording request expired; try again')
                self.captures.submit(request_id, action)
            except ValueError as error:
                return dict(type='error', request_id=request_id, message=str(error))
            return dict(type='recording_ack', request_id=request_id, action=action)
        if kind == 'target':
            try:
                if self.captures and self.captures.blocks_motion and (data.get('enabled') or data.get('reset_scene') or data.get('block_action')):
                    raise ValueError('Stop replay before moving the arm')
                state = self.store.snapshot()
                if not state['healthy']: raise ValueError('Dora feedback is not healthy')
                if (state.get('gem', {}).get('arm') or {}).get('admiral') and 'manual' not in data:
                    raise ValueError('Simulator targets are disabled on the physical arm.')
                token = data.get('freshness_token')
                deadline = next((expiry for value, expiry in self.challenges if value == token), 0.0)
                result = self.gate.submit(self.id, data, deadline)
            except (ValueError, TypeError, OverflowError):
                self.gate.end_manual(self.id)
                raise
            if self.on_command and 'manual' not in data: self.on_command()
            return dict(type='accepted', **result)
        if kind == 'metrics':
            if not self.gate.status(self.id)['owned']: raise ValueError('Only the current operator reports control latency')
            feedback = self.store.snapshot()['observations'].get('arm/feedback', {})
            seq = data.get('sequence')
            if type(seq) is not int or seq < 1 or feedback.get('session_id') != self.id or seq > feedback.get('applied_sequence', 0):
                raise ValueError('Metric must refer to driver-applied feedback for this session')
            for key in ('command_feedback_rtt_ms', 'p95_rtt_ms'):
                if type(data.get(key)) not in (int, float) or not math.isfinite(data[key]) or not 0 <= data[key] <= 10000:
                    raise ValueError('Latency metric must be finite and within 0–10000 ms')
            count = data.get('sample_count')
            if type(count) is not int or not 1 <= count <= 10000: raise ValueError('Invalid metric sample count')
            if self.on_metrics:
                self.on_metrics(dict(session_id=self.id, applied_sequence=seq,
                    command_feedback_rtt_ms=float(data['command_feedback_rtt_ms']),
                    p95_rtt_ms=float(data['p95_rtt_ms']), sample_count=count, source='operator_browser_monotonic'))
            return None
        raise ValueError('Unsupported control message')
