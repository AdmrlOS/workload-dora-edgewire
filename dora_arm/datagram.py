"""Bounded UDP messages for EdgeWire Deadline datagrams; no public host port.

Each native EdgeWire flow has its own UDP peer and control session. Packet IDs
discard reordered commands. Freshness challenges and the Dora watchdog still
bound motion if the transport stops delivering. Large, replaceable snapshots
are fragmented; commands and fast feedback never wait for their completion.
"""
import asyncio
import base64
import json
import re
import time
from .session import ControlSession

MAX_DATAGRAM = 1000
MAX_SNAPSHOT = 16384
MOTOR_SNAPSHOT_PERIOD = .5


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(',', ':')).encode()


def _select(source, *keys):
    return {k: source[k] for k in keys if k in source}


def _arm_packet(value, client):
    """A single motor report, independent of fragmented simulator telemetry.

    Preserve both clocks verbatim. A new dashboard stamp is not a new
    encoder reading. Only the session checkpoint carries a challenge.
    """
    state = value['state']
    gem = state['gem']
    source = gem['arm']
    arm = _select(source, 'feedback_ms', 'demo', 'admiral')
    for bus in ('can', 'sts'):
        arm[bus] = {k: source.get(bus, {}).get(k, False) for k in ('present', 'connected')}
    arm['mirror'] = None
    mirror = source.get('mirror')
    if mirror:
        brief = arm['mirror'] = {k: mirror.get(k) for k in (
            'running', 'gesture', 'manual', 'power_controls', 'power_action',
            'parked', 'release_locked', 'release_all', 'note')}
        sample = mirror.get('state')
        brief['state'] = {k: sample.get(k) for k in (
            'actual', 'gap_mm', 'sampled_ms', 'phase', 'gesture',
            'clearance_mm', 'blocked', 'note')} if sample else None
    packet = dict(type='arm', _client=client, boot_id=state['boot_id'],
                  session_id=value['session_id'], session_sequence=value['session_sequence'],
                  healthy=state['healthy'], active=gem.get('active', False),
                  busy=gem.get('busy', False), scene_camera=gem.get('scene_camera') is True,
                  wrist_camera=gem.get('wrist_camera') is True, arm=arm)
    data = encode(packet)
    if len(data) > MAX_DATAGRAM and mirror:
        # Keep notices truthy for preview interlocks. Never shorten a
        # release error list into what looks like a successful readback.
        for report in (brief, brief['state']):
            if report and report['note']:
                report['note'] = 'Check motor diagnostics.'
        data = encode(packet)
        if len(data) > MAX_DATAGRAM and brief['release_all'] is not None:
            brief.update(release_all=None, release_locked=True)
            data = encode(packet)
    return data, arm


def _motor_view(value):
    """Bootstrap the motor UI without the simulator scene or unused plots.
    Only requested by viewers that support this subset of the full state."""
    state = value['state']
    arm = _select(state['arm'], 'model', 'geometry', 'simulated')
    arm['joints'] = [_select(j, 'name', 'lower', 'upper') for j in state['arm']['joints']]
    gem = _select(state['gem'], 'active', 'busy', 'arm', 'available', 'models', 'scene_camera',
                  'wrist_camera', 'stage', 'kind', 'run_id', 'successes', 'trials')
    topics = _select(state['topics'], 'joint_states', 'arm/feedback')
    feedback = state['observations'].get('arm/feedback')
    observations = {}
    if feedback:
        observations['arm/feedback'] = _select(feedback, 'positions', 'tick', 'stop_latched',
                                               'workspace_limited', 'replayed')
    return dict(value, state=dict(state, arm=arm, gem=gem, topics=topics, observations=observations))


class DatagramService(asyncio.DatagramProtocol):
    def __init__(self, store, gate, on_command=None, on_metrics=None, clock=time.monotonic, captures=None):
        self.store, self.gate, self.clock = store, gate, clock
        self.on_command, self.on_metrics = on_command, on_metrics
        self.peers, self.serial = {}, 0
        self.transport = None
        self.captures = captures

    def connection_made(self, transport):
        self.transport = transport

    def drop(self, address):
        peer = self.peers.pop(address, None)
        if peer: peer['session'].close()

    def expire(self):
        for address, peer in list(self.peers.items()):
            if self.clock()-peer['seen'] > 2: self.drop(address)

    def motor_viewer(self, data):
        """Match the two private EdgeWire services on the opted-in device.

        Only the loopback arm-realtime peer gets this session's challenges.
        """
        now = self.clock()
        return any(address[0] == '127.0.0.1' and 0 <= now-peer['seen'] < 2
                   and peer['client'] == data.get('client') and peer['session'].vouches(data)
                   for address, peer in self.peers.items())

    def datagram_received(self, packet, address):
        if len(packet) > MAX_DATAGRAM: return
        try:
            value = json.loads(packet)
            if not isinstance(value, dict): return
            client, number = value.get('_client'), value.get('_packet')
            if not isinstance(client, str) or not re.fullmatch(r'[a-f0-9]{32}', client): return
            if type(number) is not int or not 0 < number < 2**53: return
            self.expire()
            peer = self.peers.get(address)
            if peer is None:
                if value.get('type') != 'hello' or len(self.peers) >= 8: return
                peer = dict(client=client, number=0, seen=self.clock(),
                            session=ControlSession(self.store, self.gate, self.on_command, self.on_metrics, self.clock, self.captures))
                self.peers[address] = peer
            if client != peer['client'] or number <= peer['number']: return
            peer['number'], peer['seen'] = number, self.clock()
            if value.get('type') == 'hello':
                # A new peer must receive its own geometry before throttling.
                # The acknowledgement affects only its replaceable snapshots.
                peer['motor_ui'] = value.get('motor_ui') is True
                peer['arm_feedback'] = (value.get('arm_feedback') is True and
                                        value.get('session_id') == peer['session'].id)
                self.send(peer['session'].state(), address)
                return
            if value.get('session_id') != peer['session'].id: return
            if value.get('type') == 'close':
                self.drop(address)
                return
            response = peer['session'].handle(value)
            if response is not None: self.send(response, address)
        except (ValueError, TypeError, OverflowError, UnicodeError) as error:
            if address in self.peers:
                self.send(dict(type='error', message=str(error)[:200]), address)

    def send(self, value, address):
        peer = self.peers[address]
        compact_arm = None
        if value['type'] == 'state':
            # Control freshness must survive a lost telemetry fragment. Send it
            # independently as one small datagram, with the same challenge.
            checkpoint = dict(type='session', _client=peer['client'],
                boot_id=value['state']['boot_id'], healthy=value['state']['healthy'],
                **{k:value[k] for k in ('session_id','freshness_token','operator','session_sequence')})
            recording = value['state'].get('recording')
            if recording:
                checkpoint['recording'] = dict(recording)
                if recording.get('error'):
                    checkpoint['recording']['error'] = recording['error'][:100]
            self.transport.sendto(encode(checkpoint), address)
            arm = value['state'].get('gem', {}).get('arm')
            if arm and arm.get('admiral') is True:
                data, compact_arm = _arm_packet(value, peer['client'])
                if len(data) <= MAX_DATAGRAM:
                    self.transport.sendto(data, address)
                    if peer.get('arm_feedback') and self.clock() < peer.get('next_snapshot', 0):
                        return
                peer['next_snapshot'] = self.clock() + MOTOR_SNAPSHOT_PERIOD
                if peer.get('motor_ui'):
                    value = _motor_view(value)
        data = encode(dict(value, _client=peer['client']))
        if len(data) > MAX_SNAPSHOT and compact_arm and peer.get('motor_ui'):
            # An exceptional diagnostic must not prevent a newly connected
            # viewer receiving geometry and the torque interlock. _motor_view
            # made a private copy of the gem dictionary for this peer.
            value['state']['gem']['arm'] = compact_arm
            data = encode(dict(value, _client=peer['client']))
        if len(data) <= MAX_DATAGRAM:
            self.transport.sendto(data, address)
        elif value['type'] == 'state' and len(data) <= MAX_SNAPSHOT:
            self.serial += 1
            chunks = [data[i:i+600] for i in range(0, len(data), 600)]
            for part, chunk in enumerate(chunks):
                packet = encode(dict(type='fragment', _client=peer['client'], id=self.serial,
                                     part=part, total=len(chunks), data=base64.b64encode(chunk).decode()))
                self.transport.sendto(packet, address)
        # Oversized realtime messages are dropped, never split into a queued stream.

    async def publish_states(self):
        extra = False
        while True:
            self.expire()
            # Send active motor viewers the worker's 20 Hz encoder reports.
            # Legacy clients and the idle dashboard retain their 10 Hz rate.
            arm = self.store.gem.get('arm') or {}
            active = arm.get('admiral') and (arm.get('mirror') or {}).get('running')
            for address, peer in list(self.peers.items()):
                if not extra or active and peer.get('arm_feedback'):
                    self.send(peer['session'].state(), address)
            extra = not extra
            await asyncio.sleep(.05)

    async def publish_feedback(self, signal):
        while True:
            await signal.wait()
            signal.clear()
            frame = self.store.feedback_snapshot()
            if frame['feedback']:
                # Cubes travel in the 10 Hz state snapshots. The 200 Hz
                # datagram must stay within a single packet on every path.
                frame['feedback'].pop('blocks', None)
                # JSON floats at six decimal places retain sub-millimetre resolution
                # and leave room below the conservative 1000-byte datagram budget.
                def rounded(value):
                    if isinstance(value, float): return round(value, 6)
                    if isinstance(value, list): return [rounded(v) for v in value]
                    if isinstance(value, dict): return {k: rounded(v) for k, v in value.items()}
                    return value
                frame = rounded(frame)
                for address in list(self.peers): self.send(frame, address)

    def close(self):
        for address in list(self.peers): self.drop(address)
        if self.transport: self.transport.close()
