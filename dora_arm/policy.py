"""Opt-in observation/action adapter for the GEM simulator, independent of the servo loop."""
import asyncio
import base64
from dataclasses import dataclass
import json
import math
import time
from typing import Protocol
from urllib.parse import urlsplit

from .model import JOINTS, validate_positions

JOINT_NAMES = [joint['name'] for joint in JOINTS]
MAX_HORIZON = .4  # seconds from observation, including transport and inference
MAX_FEEDBACK_GAP = .25


class Policy(Protocol):
    async def __call__(self, observation: dict) -> dict: ...


def check_url(url, *, allow_cloud=False):
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or parsed.fragment):
        raise ValueError('Expected HTTP(S) URL without embedded credentials or fragment')
    if parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        if allow_cloud is not True or parsed.scheme != 'https':
            raise ValueError('Remote inference requires HTTPS and explicit --allow-cloud')
    return url


async def read_json(response, limit):
    if response.status != 200:
        raise RuntimeError(f'Expected HTTP 200, got {response.status}')
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError('Response exceeds size limit')
    return json.loads(data)


class HttpPolicy:
    """Use a persistent connection to a local inference worker or opt-in HTTPS worker."""
    def __init__(self, client, endpoint, *, allow_cloud=False, token=None):
        self.client = client
        self.endpoint = check_url(endpoint, allow_cloud=allow_cloud)
        self.headers = {'Authorization': 'Bearer '+token} if token else {}

    async def __call__(self, observation):
        async with self.client.post(self.endpoint, json=observation, headers=self.headers,
                                    allow_redirects=False) as response:
            return await read_json(response, 64*1024)


def demo_policy(observation):
    """Small deterministic simulated wrist roll. No inference model required."""
    positions = observation['positions'][:]
    actions = []
    for i in range(observation['max_actions']):
        target = positions[:]
        t = observation['tick']/200 + i/observation['action_hz']
        target[6] = .12 * math.sin(2*math.pi*t/3)
        actions.append(target)
    return dict(boot_id=observation['boot_id'], tick=observation['tick'],
                action_hz=observation['action_hz'], actions=actions)


@dataclass(frozen=True)
class Plan:
    captured: float
    hz: int
    actions: list

    def at(self, now):
        # Never catch up late commands. A late reply can still have useful future slots.
        age = now - self.captured
        slot = int(age*self.hz)
        if 0 <= age < MAX_HORIZON and slot < len(self.actions):
            return self.actions[slot]
        return None


def validate_reply(reply, boot_id, tick, captured, hz):
    if (not isinstance(reply, dict) or reply.get('boot_id') != boot_id or
            type(reply.get('tick')) is not int or reply['tick'] != tick or
            reply.get('action_hz') != hz):
        raise ValueError('Prediction must match the observation boot, tick and action rate')
    actions = reply.get('actions')
    if not isinstance(actions, list) or not 1 <= len(actions) <= int(hz*MAX_HORIZON):
        raise ValueError('Missing or oversized action chunk')
    return Plan(captured, hz, [validate_positions(q) for q in actions])


def paired_frame(pair, boot_id, latest_tick, now_ms):
    if (not isinstance(pair, dict) or pair.get('boot_id') != boot_id or
            not isinstance(pair.get('positions'), list) or
            type(pair.get('tick')) is not int or not 0 < pair['tick'] or
            type(pair.get('captured_at_ms')) is not int):
        raise ValueError('Missing or mismatched camera metadata')
    age = (now_ms-pair['captured_at_ms'])/1000
    if not -.02 <= age < MAX_HORIZON or not -20 <= latest_tick-pair['tick'] <= 80:
        raise ValueError('Stale or unsynchronised camera pair')
    images = {}
    for name in ('wrist', 'head'):
        value = pair.get(name)
        if not isinstance(value, str):
            raise ValueError('Expected paired base64 JPEGs')
        jpeg = base64.b64decode(value, validate=True)
        if not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
            raise ValueError('Invalid JPEG envelope')
        images[name] = value
    return pair['tick'], validate_positions(pair['positions']), images, max(0., age)


class Feedback:
    """Maintain a single measured pose and the newest, private control challenge."""
    boot_id = session = token = None
    tick = sequence = 0
    owned = False
    sampled = refreshed = -math.inf

    def receive(self, packet, now):
        kind = packet['type']
        if kind == 'error':
            raise RuntimeError('Dora rejected the policy session: ' + packet['message'])
        if kind == 'claimed':
            if packet['session_id'] != self.session:
                raise RuntimeError('Controller session changed')
            self.owned = True
            self.sequence = packet['session_sequence']
            return
        if kind == 'state':
            state = packet['state']
            arm = state['arm']
            if (not state.get('boot_id') or not packet.get('session_id') or
                    state.get('healthy') is not True or state.get('runtime') != 'dora' or
                    arm.get('simulated') is not True or arm.get('model') != 'gem' or
                    [j['name'] for j in arm['joints']] != JOINT_NAMES or
                    (state.get('recording') or {}).get('mode') == 'replaying'):
                raise RuntimeError('Expected healthy, live GEM simulator telemetry')
            if self.boot_id and (state['boot_id'] != self.boot_id or packet['session_id'] != self.session):
                raise RuntimeError('GEM simulator restarted')
            if packet['session_sequence'] <= self.sequence:
                return
            if self.owned and packet['operator']['owned'] is not True:
                raise RuntimeError('Policy lost the operator lease')
            self.boot_id, self.session = state['boot_id'], packet['session_id']
            self.token, self.refreshed = packet['freshness_token'], now
            self.sequence = packet['session_sequence']
            frame = state['observations']['arm/feedback']
            now -= state['topics']['arm/feedback']['age_ms']/1000
        elif kind == 'feedback' and self.boot_id:
            if packet['boot_id'] != self.boot_id:
                raise RuntimeError('GEM boot changed')
            frame = packet['feedback']
        else:
            return
        if (frame['stop_latched'] is not False or frame['replayed'] is not False or
                frame['workspace_limited'] is not False):
            raise RuntimeError('GEM stopped, replaying or at workspace limit')
        if frame['tick'] > self.tick:
            self.positions = validate_positions(frame['positions'])
            self.tick, self.sampled = frame['tick'], now

    def require_fresh(self, now):
        if not (self.token and self.tick and 0 <= now-min(self.sampled, self.refreshed) < MAX_FEEDBACK_GAP):
            raise RuntimeError('Waiting for fresh simulator telemetry timed out')


async def run_policy(client, policy: Policy, *, base='http://127.0.0.1:18088', instruction,
                     camera_pair=None, seconds=5., action_hz=20, infer_hz=10, execute_sim=False):
    """One reader, one outstanding prediction and one fixed-rate scheduler. No retries."""
    if type(execute_sim) is not bool:
        raise ValueError('execute_sim must be a boolean')
    if not (0 < seconds <= 3600 and type(action_hz) is int and type(infer_hz) is int and
            10 <= action_hz <= 50 and 1 <= infer_hz <= action_hz):
        raise ValueError('Use 0–3600 seconds, 10–50 action Hz and 1–action Hz inference')
    base = check_url(base).rstrip('/')
    if camera_pair:
        check_url(camera_pair)
    feedback = Feedback()
    plan = None
    stats = dict(mode='execute-sim' if execute_sim else 'shadow', predictions=0, stale=0,
                 slots=0, holds=0, sent=0, paired=0)
    latencies = []
    clock = time.monotonic

    async def infer():
        nonlocal plan
        previous_tick = 0
        while True:
            started = clock()
            tick, positions, captured = feedback.tick, feedback.positions, feedback.sampled
            images = {}
            if camera_pair:
                async with client.get(camera_pair, allow_redirects=False, timeout=.4) as response:
                    pair = await read_json(response, 8*1024*1024)
                tick, positions, images, age = paired_frame(pair, feedback.boot_id, feedback.tick,
                                                           time.time_ns()//1_000_000)
                captured = clock()-age
            if tick > previous_tick:
                previous_tick = tick
                boot = feedback.boot_id
                observation = dict(version='gem-policy/v1', instruction=instruction,
                                   boot_id=boot, tick=tick, positions=positions[:],
                                   captured_at_ms=round((time.time()-clock()+captured)*1000),
                                   joint_names=JOINT_NAMES[:], images=images,
                                   action_hz=action_hz, max_actions=int(action_hz*MAX_HORIZON))
                stats['paired'] += bool(images)
                async with asyncio.timeout(1.0):
                    reply = await policy(observation)
                candidate = validate_reply(reply, boot, tick, captured, action_hz)
                stats['predictions'] += 1
                latencies.append((clock()-captured)*1000)
                received = clock()
                if candidate.at(received) is None:
                    stats['stale'] += 1
                else:
                    if plan is not None:
                        margin = (plan.captured + len(plan.actions)/plan.hz - received) * 1000
                        stats['min_refill_margin_ms'] = round(min(stats.get('min_refill_margin_ms', margin), margin), 1)
                    plan = candidate
            await asyncio.sleep(max(0, started+1/infer_hz-clock()))

    async def schedule(ws):
        deadline = clock()
        until = deadline + seconds
        moving = False
        while clock() < until:
            now = clock()
            feedback.require_fresh(now)
            target = plan.at(now) if plan else None
            enabled = target is not None
            stats['slots'] += enabled
            if execute_sim and (enabled or moving):
                if not feedback.owned:
                    raise RuntimeError('Missing operator lease')
                stats['sent'] += 1
                stats['holds'] += not enabled
                async with asyncio.timeout(.1):
                    await ws.send_json(dict(type='target', sequence=stats['sent'], enabled=enabled,
                                            positions=target or feedback.positions,
                                            freshness_token=feedback.token))
                moving = enabled
            deadline += 1/action_hz
            if deadline < clock():
                deadline = clock()+1/action_hz
            await asyncio.sleep(max(0, min(deadline, until)-clock()))

    async def receive(ws):
        async for message in ws:
            feedback.receive(message.json(), clock())
        raise ConnectionError('Simulator WebSocket closed')

    async with client.ws_connect(base+'/ws', headers={'Origin': base}, heartbeat=2) as ws:
        async with asyncio.timeout(3):
            while not feedback.tick:
                feedback.receive(await ws.receive_json(), clock())
            feedback.require_fresh(clock())
            if execute_sim:
                await ws.send_json(dict(type='claim'))
                while not feedback.owned:
                    feedback.receive(await ws.receive_json(), clock())
        tasks = [asyncio.create_task(coro) for coro in (receive(ws), infer(), schedule(ws))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if feedback.owned and not ws.closed:
                # Confirm that the simulator invalidated any outstanding target.
                # A socket close also releases ownership server-side.
                async with asyncio.timeout(.5):
                    await ws.send_json(dict(type='release'))
                    while (await ws.receive_json())['type'] != 'released':
                        pass
    if latencies:
        latencies.sort()
        for percentile in (50, 95):
            stats[f'observation_to_reply_p{percentile}_ms'] = round(latencies[math.ceil(len(latencies)*percentile/100)-1], 1)
    return stats
