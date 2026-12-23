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


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(',', ':')).encode()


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
        A WebSocket viewer, API snapshot or HTTP header cannot vouch for it.
        """
        now = self.clock()
        for address, peer in self.peers.items():
            session = peer['session']
            if (address[0] != '127.0.0.1' or not 0 <= now-peer['seen'] < 2
                    or session.id != data.get('session') or peer['client'] != data.get('client')):
                continue
            # Opening a cold reliable tunnel can take seconds. A panel open
            # acquires no rights for later operations and sends no bus command.
            if data.get('action') == 'unlock':
                return True
            return any(token == data.get('freshness_token') and now < deadline
                       for token, deadline in session.challenges)
        return False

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
        while True:
            self.expire()
            for address, peer in list(self.peers.items()): self.send(peer['session'].state(), address)
            await asyncio.sleep(0.1)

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
