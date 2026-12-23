"""Read-only Foxglove WebSocket v1 server for the simulated Dora arm.

Subscribers receive the latest observations sampled at up to 30 Hz. The 3D
drawing follows the reported joints and active tabletop scene.
"""
import asyncio
import json
import math
import struct
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from .blocks import BLOCK_RGB
from .model import GEOMETRY, joint_frames, transform
from .telemetry import TOPICS

PROTOCOL = 'foxglove.websocket.v1'
SCENE = 'arm/scene'
MAX_VIEWERS = 8
SCHEMA_FILE = Path(__file__).resolve().parent.parent / 'foxglove' / 'SceneUpdate.json'


def vector(x, y, z):
    return dict(x=x, y=y, z=z)


def primitive(position, size, color, orientation=(0., 0., 0., 1.)):
    return dict(pose=dict(position=vector(*position), orientation=dict(zip('xyzw', orientation))),
                size=vector(*size), color=dict(zip('rgba', (*color, 1))))


def cylinder(start, end, diameter, color):
    """Rotate the primitive's Z axis onto the line between its two ends."""
    x, y, z = (b-a for a, b in zip(start, end))
    length = math.hypot(x, y, z)
    norm = math.hypot(x, y, length+z)
    orientation = (-y/norm, x/norm, 0., (length+z)/norm) if norm > 1e-10 else (1., 0., 0., 0.)
    center = [(a+b)/2 for a, b in zip(start, end)]
    return dict(primitive(center, (diameter, diameter, length), color, orientation),
                bottom_scale=1, top_scale=1)


def packing_tray(arm, blocks):
    """Trace the measured slot centres and cube positions, including held cubes."""
    cubes = arm['cubes']
    slots = blocks['slots']
    occupied = {item['slot'] for item in blocks['items'] if item['slot'] is not None}
    xs, ys = zip(*slots)
    centre = ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2, .0002)
    cubes.append(primitive(centre, (max(xs)-min(xs)+.056, max(ys)-min(ys)+.056, .0004),
                           (.18, .23, .30)))
    for i, (x, y) in enumerate(slots):
        rim = (.23, .73, .49) if i in occupied else (.48, .59, .72)
        cubes.append(primitive((x, y, .0007), (.042, .042, .0006), rim))
        cubes.append(primitive((x, y, .0012), (.036, .036, .0004), (.22, .27, .34)))
        arm['texts'].append(dict(
            pose=dict(position=vector(x, y-.033, .006), orientation=dict(x=0, y=0, z=0, w=1)),
            billboard=True, font_size=.011, scale_invariant=False,
            color=dict(r=.92, g=.95, b=1., a=1.), text=str(i+1)))
    for item in blocks['items']:
        if item.get('broken') is not None:  # absent from older takes
            continue
        rgb = [v/255 for v in BLOCK_RGB[item['color']]]
        cubes.append(primitive(item['p'], [blocks['size']]*3, rgb, item.get('q', (0., 0., 0., 1.))))


def scene_update(state, stamp):
    feedback = state['observations']['arm/feedback']
    joints = feedback['positions']
    sec, nsec = divmod(stamp, 1_000_000_000)
    arm = dict(timestamp=dict(sec=sec, nsec=nsec), frame_id='base_link', id='arm-and-tray',
               lifetime=dict(sec=0, nsec=0), frame_locked=True, metadata=[],
               arrows=[], cubes=[], spheres=[], cylinders=[], lines=[], triangles=[], texts=[], models=[])
    white, dark, silver = (.94, .925, .875), (.11, .13, .16), (.67, .72, .76)
    cubes, cylinders = arm['cubes'], arm['cylinders']
    cubes.append(primitive((.12, .10, -.01), (.8, .75, .02), (.075, .095, .19)))
    if feedback.get('blocks') is not None:
        packing_tray(arm, feedback['blocks'])
    else:
        ball = feedback['ball']
        scene = state['arm']['scene']
        x, y, z = scene['drop_zone']
        size = 2 * scene['drop_radius']
        cubes.append(primitive((x, y, z+.002), (size, size, .004),
                               (.23, .65, .43) if ball['placed'] else (.13, .32, .93)))
        arm['spheres'].append(primitive(ball['p'], [2 * ball['r']] * 3, (.957, .482, .145)))

    frames = joint_frames(joints)
    # The printed foot seats the 30 mm extrusion 78 mm above the bench.
    tube, y = GEOMETRY['tube_length'], .005965
    top = (0., y, frames[0][0][2])
    cubes.append(primitive((0., y, .008), (.10, .09, .016), dark))
    cubes.append(primitive((0., y, .053), (.046, .046, .074), white))
    cubes.append(primitive((0., y, .078+tube/2), (.03, .03, tube), silver))
    cubes.append(primitive((0., y, top[2]-.040), (.046, .044, .10), white))
    start = top
    for i, (frame, axis) in enumerate(zip(frames, GEOMETRY['axes'])):
        end, _ = frame
        cylinders.append(cylinder(start, end, .036 if i < 5 else .028, white))
        # Show the axis of each actuator, including the two axial twists.
        ends = [transform(frame, [sign*.023*a for a in axis]) for sign in (-1, 1)]
        cylinders.append(cylinder(*ends, .046 if i < 5 else .038, dark))
        start = end

    wrist = frames[-1]
    tx, _, tz = GEOMETRY['tool_offset']
    cubes.append(primitive(transform(wrist, (tx, 0, -.035)), (.04, .085, .065), white, wrist[1]))
    for side in (-1, 1):
        y = side*(joints[-1]/2+.006)
        cubes.append(primitive(transform(wrist, (tx, y, (tz-.05)/2)), (.02, .012, .09), white, wrist[1]))
        cubes.append(primitive(transform(wrist, (tx, y, tz)), (.023, .012, .03), dark, wrist[1]))

    # Reuse the optical centres from the dashboard. Each barrel ends at
    # the lens, with the remainder of the housing behind the optical plane.
    for name, camera in GEOMETRY['cameras'].items():
        eye, axis = camera['eye'], camera['forward']
        rear = [p - .02 * d / math.hypot(*axis) for p, d in zip(eye, axis)]
        if name == 'wrist':
            rear, eye = transform(wrist, rear), transform(wrist, eye)
            start = wrist[0]
        else:
            start = [*rear[:2], 0.]
        cylinders.append(cylinder(start, rear, .01, silver))
        cylinders.append(cylinder(rear, eye, .03, dark))
    return dict(deletions=[], entities=[arm])


def schema_fields():
    number, integer, text, boolean = ({'type': name} for name in ('number', 'integer', 'string', 'boolean'))
    numbers = dict(type='array', items=number)
    strings = dict(type='array', items=text)
    def fields(**props):
        return dict(type='object', properties=props)
    cube = fields(id=integer, color=text, p=numbers, q=numbers, held=boolean, grip={'type': ['array', 'null'], 'items': number}, slot={'type': ['integer', 'null']}, broken={'type': ['number', 'null']})
    blocks = fields(revision=integer, ack=integer, error={'type': ['string', 'null']},
                    miss_pending=boolean, size=number, slots=dict(type='array', items=numbers),
                    items=dict(type='array', items=cube))
    return {
        'arm/recording': fields(mode=text, samples=integer, duration_ms=integer, loop=integer, position_ms=integer),
        'joint_states': fields(name=strings, position=numbers, velocity=numbers),
        'arm/feedback': fields(positions=numbers, velocities=numbers, tool=numbers, session_id=text,
                               applied_sequence=integer, tick=integer, source_tick=integer, replayed=boolean, mode=text, stop_latched=boolean,
                               workspace_limited=boolean, blocks=blocks,
                               ball=fields(p=numbers, r=number, held=boolean, placed=boolean, reset=integer, randomized=boolean),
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
