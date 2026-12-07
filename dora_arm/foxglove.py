"""Read-only Foxglove WebSocket v1 server for the simulated Dora arm.

Subscribers receive the latest observations sampled at up to 30 Hz. The 3D
drawing uses only joint positions and ball state reported by the Dora plant.
"""
import asyncio
import json
import math
import struct
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from .model import kinematics
from .telemetry import TOPICS

PROTOCOL = 'foxglove.websocket.v1'
SCENE = 'arm/scene'
MAX_VIEWERS = 8
SCHEMA_FILE = Path(__file__).resolve().parent.parent / 'foxglove' / 'SceneUpdate.json'


def vector(x, y, z):
    return dict(x=x, y=y, z=z)


def rotation(yaw, pitch=0.0, roll=0.0):
    # Same Z-Y-Z joint axes as the simulated arm.
    return dict(x=math.sin(pitch / 2) * math.sin((roll - yaw) / 2),
                y=math.sin(pitch / 2) * math.cos((yaw - roll) / 2),
                z=math.cos(pitch / 2) * math.sin((yaw + roll) / 2),
                w=math.cos(pitch / 2) * math.cos((yaw + roll) / 2))


def primitive(position, size, color, orientation=None):
    return dict(pose=dict(position=vector(*position), orientation=orientation or rotation(0)),
                size=vector(*size), color=dict(zip('rgba', (*color, 1))))


def scene_update(state, stamp):
    feedback = state['observations']['arm/feedback']
    joints = feedback['positions']
    ball = feedback['ball']
    sec, nsec = divmod(stamp, 1_000_000_000)
    arm = dict(timestamp=dict(sec=sec, nsec=nsec), frame_id='base_link', id='arm-and-tray',
               lifetime=dict(sec=0, nsec=0), frame_locked=True, metadata=[],
               arrows=[], cubes=[], spheres=[], cylinders=[], lines=[], triangles=[], texts=[], models=[])
    silver, dark = (.76, .82, .84), (.18, .23, .37)
    arm['cubes'].append(primitive((0, 0, -.013), (1.7, 1.7, .02), (.075, .095, .19)))
    x, y, z = state['arm']['scene']['drop_zone']
    arm['cubes'].append(primitive((x, y, z + .003), (.24, .24, .004),
                                  (.23, .65, .43) if ball['placed'] else (.13, .32, .93)))
    arm['spheres'].append(primitive(ball['p'], [2 * ball['r']] * 3, (.957, .482, .145)))
    points = kinematics(joints)
    yaw, pitch = joints[0], 0.0
    for i, (start, end) in enumerate(zip([(0., 0., 0.)] + points[:-1], points)):
        if i:
            pitch += joints[i]
        diameter = [.22, .086, .086, .07][i]
        center = [(a + b) / 2 for a, b in zip(start, end)]
        link = primitive(center, (diameter, diameter, math.dist(start, end)),
                         silver, rotation(yaw, pitch))
        arm['cylinders'].append(dict(link, bottom_scale=1, top_scale=1))
        arm['spheres'].append(primitive(end, (.116, .116, .116), dark))
    wrist = points[-1]
    roll = joints[4]
    tool_axis = [math.sin(pitch)*math.cos(yaw), math.sin(pitch)*math.sin(yaw), math.cos(pitch)]
    gap_axis = [math.cos(yaw)*math.cos(pitch)*math.cos(roll) - math.sin(yaw)*math.sin(roll),
                math.sin(yaw)*math.cos(pitch)*math.cos(roll) + math.cos(yaw)*math.sin(roll),
                -math.sin(pitch)*math.cos(roll)]
    for side in (-1, 1):
        center = [p + .10*t + side*(joints[5]/2 + .015)*g for p, t, g in zip(wrist, tool_axis, gap_axis)]
        arm['cubes'].append(primitive(center, (.018, .025, .14), silver, rotation(yaw, pitch, roll)))
    return dict(deletions=[], entities=[arm])


def schema_fields():
    number, integer, text, boolean = ({'type': name} for name in ('number', 'integer', 'string', 'boolean'))
    numbers = dict(type='array', items=number)
    strings = dict(type='array', items=text)
    def fields(**props):
        return dict(type='object', properties=props)
    return {
        'arm/recording': fields(mode=text, samples=integer, duration_ms=integer, loop=integer, position_ms=integer),
        'joint_states': fields(name=strings, position=numbers, velocity=numbers),
        'arm/feedback': fields(positions=numbers, velocities=numbers, tool=numbers, session_id=text,
                               applied_sequence=integer, tick=integer, source_tick=integer, replayed=boolean, mode=text, stop_latched=boolean,
                               workspace_limited=boolean,
                               ball=fields(p=numbers, r=number, held=boolean, placed=boolean, reset=integer),
                               pipeline={'type': ['object', 'null'], 'properties': {
                                   'bridge_to_controller_ms': number, 'controller_to_driver_ms': number,
                                   'device_processing_ms': number}}),
        'arm/ball_state': fields(position=numbers, velocity=numbers, radius=number,
                                 grasped=boolean, placed=boolean),
        'arm/controller_status': fields(mode=text, session_id=text, sequence=integer, stop_latched=boolean, velocities=numbers),
        'diagnostics': fields(runtime=text, tick=integer, mode=text, workspace_limited=boolean),
        'arm/teleop_metrics': fields(session_id=text, applied_sequence=integer, command_feedback_rtt_ms=number,
                                     p95_rtt_ms=number, sample_count=integer, source=text),
    }


def add_foxglove_route(app, store, path):
    schemas = schema_fields()
    schemas[SCENE] = json.loads(SCHEMA_FILE.read_text())
    channel_names = dict(enumerate(schemas, start=1))
    channels = [dict(id=i, topic='/'+name, encoding='json', schemaEncoding='jsonschema',
                     schemaName='foxglove.SceneUpdate' if name == SCENE else TOPICS[name][0],
                     schema=json.dumps(schemas[name], separators=(',', ':')))
                for i, name in channel_names.items()]
    viewers = set()

    async def stream(request):
        ws = web.WebSocketResponse(protocols=[PROTOCOL], heartbeat=15, compress=False,
                                   max_msg_size=16 * 1024)
        if ws.can_prepare(request).protocol != PROTOCOL:
            raise web.HTTPBadRequest(text='Use Foxglove WebSocket v1.')
        if len(viewers) >= MAX_VIEWERS:
            raise web.HTTPServiceUnavailable(text='Viewer limit reached')
        viewers.add(ws)
        publisher = None
        subscriptions, last_sent = {}, {}

        async def publish():
            while True:
                await asyncio.sleep(1 / 30)
                if not subscriptions:
                    continue
                state = store.snapshot()
                stamp = time.time_ns()
                for sub_id, name in list(subscriptions.items()):
                    output = 'arm/feedback' if name == SCENE else name
                    value = state['observations'].get(output)
                    count = state['topics'][output]['received']
                    if value is None or last_sent.get(sub_id) == count:
                        continue
                    if name == SCENE:
                        value = scene_update(state, stamp)
                    data = json.dumps(value, separators=(',', ':'), allow_nan=False).encode()
                    # Message Data opcode, subscriber-assigned ID, wall time in ns.
                    frame = struct.pack('<BIQ', 1, sub_id, stamp) + data
                    await asyncio.wait_for(ws.send_bytes(frame), timeout=1)
                    last_sent[sub_id] = count

        def sender_done(task):
            if not task.cancelled() and task.exception() is not None:
                asyncio.create_task(ws.close(code=1011, message=b'Observation stream interrupted'))

        try:
            await ws.prepare(request)
            await ws.send_json(dict(op='serverInfo', name='Dora arm', capabilities=[],
                                    supportedEncodings=['json'], metadata={}, sessionId=store.boot_id))
            await ws.send_json(dict(op='advertise', channels=channels))
            publisher = asyncio.create_task(publish())
            publisher.add_done_callback(sender_done)
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    packet = json.loads(message.data)
                    if packet['op'] == 'subscribe':
                        for entry in packet['subscriptions']:
                            sub_id, channel_id = entry['id'], entry['channelId']
                            if (type(sub_id) != int or not 0 <= sub_id < 2**32 or type(channel_id) != int
                                    or channel_id not in channel_names or sub_id in subscriptions
                                    or len(subscriptions) >= 64):
                                raise ValueError('Invalid subscription')
                            subscriptions[sub_id] = channel_names[channel_id]
                    elif packet['op'] == 'unsubscribe':
                        for sub_id in packet['subscriptionIds']:
                            subscriptions.pop(sub_id, None)
                            last_sent.pop(sub_id, None)
                except (ValueError, TypeError, KeyError):
                    await ws.close(code=1002, message=b'Invalid Foxglove request')
                    break
        finally:
            if publisher:
                publisher.cancel()
                await asyncio.gather(publisher, return_exceptions=True)
            viewers.discard(ws)
        return ws

    async def shutdown(app):
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(viewers)))

    app.router.add_get(path, stream)
    app.on_shutdown.append(shutdown)


def create_foxglove_app(store):
    app = web.Application()
    add_foxglove_route(app, store, '/')
    return app
