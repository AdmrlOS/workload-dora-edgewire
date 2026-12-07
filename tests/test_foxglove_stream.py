"""Exercise the actual Foxglove handshake, subscription and binary scene frame."""
import json
import struct
import unittest
from aiohttp.test_utils import AioHTTPTestCase

from dora_arm.foxglove import PROTOCOL, create_foxglove_app
from dora_arm.model import HOME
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
            self.assertEqual(len(entity['cylinders']), 4)
            ball = entity['spheres'][0]
            self.assertEqual(ball['size']['x'], 2 * BALL_RADIUS)
            self.assertEqual(ball['pose']['position']['z'], BALL_HOME[2])
            self.store.update('arm/feedback', {'positions': HOME, 'ball': {'p': [.55,.38,.20],
                               'r': BALL_RADIUS, 'placed': False}})
            moved = await read_scene()
            self.assertEqual(moved['spheres'][0]['pose']['position']['z'], .20)
            self.assertEqual(entity['id'], moved['id'])

    async def test_wrong_subprotocol_rejected(self):
        response = await self.client.get('/')
        self.assertEqual(response.status, 400)
