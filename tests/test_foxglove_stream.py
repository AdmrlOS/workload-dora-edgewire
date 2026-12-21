"""Exercise the actual Foxglove handshake, subscription and binary scene frame."""
import json
import math
import random
import struct
from aiohttp.test_utils import AioHTTPTestCase

from dora_arm.blocks import BLOCK_RGB, SIZE, SLOTS, BlockWorld
from dora_arm.foxglove import PROTOCOL, create_foxglove_app
from dora_arm.model import HOME, TUBE_LENGTH, tool_tip
from dora_arm.physics import BALL_HOME, BALL_RADIUS
from dora_arm.telemetry import Store


class FoxgloveTests(AioHTTPTestCase):
    async def get_application(self):
        self.store = Store()
        self.store.update('arm/feedback', {
            'positions': HOME, 'ball': {'p': BALL_HOME, 'r': BALL_RADIUS, 'placed': False},
        })
        return create_foxglove_app(self.store)

    async def test_scene_follows_reported_state(self):
        async with self.client.ws_connect('/', protocols=[PROTOCOL]) as ws:
            self.assertEqual((await ws.receive_json())['sessionId'], self.store.boot_id)
            channels = (await ws.receive_json())['channels']
            scene = next(c for c in channels if c['topic'] == '/arm/scene')
            self.assertEqual(scene['schemaName'], 'foxglove.SceneUpdate')
            self.assertEqual(json.loads(scene['schema'])['title'], scene['schemaName'])
            await ws.send_json(dict(op='subscribe', subscriptions=[dict(id=42, channelId=scene['id'])]))
            async def read_scene():
                data = await ws.receive_bytes(timeout=2)
                opcode, sub, timestamp = struct.unpack('<BIQ', data[:13])
                self.assertEqual((opcode, sub), (1, 42))
                self.assertGreater(timestamp, 0)
                return json.loads(data[13:])['entities'][0]
            entity = await read_scene()
            self.assertEqual(entity['frame_id'], 'base_link')
            self.assertGreaterEqual(len(entity['cylinders']), 14)
            for body in entity['cylinders']:
                self.assertAlmostEqual(math.hypot(*body['pose']['orientation'].values()), 1.)
            # PincOpen pads share a local Y axis about the simulated tool point.
            pads = [c['pose']['position'] for c in entity['cubes'] if c['size']['z'] == .03]
            self.assertEqual(len(pads), 2)
            midpoint = [(pads[0][k]+pads[1][k])/2 for k in 'xyz']
            self.assertLess(math.dist(midpoint, tool_tip(HOME)), 1e-9)
            ball = entity['spheres'][0]
            self.assertEqual(ball['size']['x'], 2 * BALL_RADIUS)
            self.assertEqual(ball['pose']['position']['z'], BALL_HOME[2])
            self.store.update('arm/feedback', {'positions': HOME, 'ball': {'p': [.125,.215,.12],
                               'r': BALL_RADIUS, 'placed': False}})
            moved = await read_scene()
            self.assertEqual(moved['spheres'][0]['pose']['position']['z'], .12)
            self.assertEqual(entity['id'], moved['id'])

    async def test_packing_scene_replaces_ball_and_tracks_held_and_packed_cubes(self):
        world = BlockWorld(31, 2, random.Random(8))
        sample = world.sample()
        ball = {'p': BALL_HOME, 'r': BALL_RADIUS, 'placed': False}
        self.store.update('arm/feedback', dict(positions=HOME, ball=ball, blocks=sample))
        async with self.client.ws_connect('/', protocols=[PROTOCOL]) as ws:
            await ws.receive_json()
            channels = {c['topic']: c for c in (await ws.receive_json())['channels']}
            fields = json.loads(channels['/arm/feedback']['schema'])['properties']['blocks']['properties']
            self.assertEqual(set(fields), set(sample))
            self.assertEqual(set(fields['items']['items']['properties']), set(sample['items'][0]))
            await ws.send_json(dict(op='subscribe', subscriptions=[
                dict(id=7, channelId=channels['/arm/scene']['id'])]))

            async def frame():
                data = await ws.receive_bytes(timeout=2)
                self.assertEqual(struct.unpack('<BI', data[:5]), (1, 7))
                return json.loads(data[13:])['entities'][0]

            def cubes(entity):
                return [c for c in entity['cubes'] if set(c['size'].values()) == {SIZE}]

            scene = await frame()
            self.assertEqual(scene['spheres'], [])
            self.assertEqual([t['text'] for t in scene['texts']], ['1', '2', '3', '4'])
            tube = next(c for c in scene['cubes'] if c['size']['z'] == TUBE_LENGTH)
            self.assertAlmostEqual(tube['pose']['position']['z'], .078+TUBE_LENGTH/2)
            rims = [c for c in scene['cubes'] if c['size']['x'] == .042]
            self.assertEqual([[c['pose']['position'][k] for k in 'xy'] for c in rims], SLOTS)
            self.assertEqual(len(cubes(scene)), 8)
            for item, cube in zip(sample['items'], cubes(scene), strict=True):
                self.assertEqual([cube['pose']['position'][k] for k in 'xyz'], item['p'])
                rgb = tuple(round(cube['color'][k]*255) for k in 'rgb')
                self.assertEqual(rgb, BLOCK_RGB[item['color']])

            moved = world.sample()
            moved['items'][0].update(p=[*SLOTS[1], SIZE/2], slot=1)
            moved['items'][1].update(p=[.18, .14, .105], held=True)
            self.store.update('arm/feedback', dict(positions=HOME, ball=ball, blocks=moved))
            packed = await frame()
            self.assertEqual(cubes(packed)[1]['pose']['position']['z'], .105)
            self.assertEqual(cubes(packed)[0]['pose']['position']['x'], SLOTS[1][0])
            new_rims = [c for c in packed['cubes'] if c['size']['x'] == .042]
            self.assertNotEqual(new_rims[1]['color'], rims[1]['color'])

            self.store.update('arm/feedback', dict(positions=HOME, ball=ball))
            restored = await frame()
            self.assertEqual(scene['id'], restored['id'])
            self.assertEqual(cubes(restored), [])
            self.assertEqual(restored['texts'], [])
            self.assertEqual(len(restored['spheres']), 1)

    async def test_wrong_subprotocol_rejected(self):
        response = await self.client.get('/')
        self.assertEqual(response.status, 400)
