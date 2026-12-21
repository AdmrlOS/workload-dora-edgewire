"""Policy contract, freshness and real local WebSocket ownership tests."""
import asyncio
import base64
import math
import time
import unittest

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from dora_arm.control import ControlGate
from dora_arm.model import HOME
from dora_arm.policy import (Feedback, HttpPolicy, check_url, demo_policy, paired_frame,
                             run_policy, validate_reply)
from dora_arm.telemetry import Store, TOPICS
from dora_arm.web import create_app


JPEG = base64.b64encode(b'\xff\xd8test\xff\xd9').decode()


def packet():
    store = Store('boot')
    for topic in TOPICS:
        store.update(topic, {})
    store.update('arm/feedback', dict(tick=5, positions=HOME, stop_latched=False,
                                      replayed=False, workspace_limited=False))
    return dict(type='state', session_id='one', session_sequence=1, freshness_token='private',
                operator={'owned': False}, state=store.snapshot())


class PolicyTests(unittest.TestCase):
    def test_expired_slots_skipped(self):
        steps = [HOME[:], [*HOME[:-1], .04], [*HOME[:-1], .02]]
        plan = validate_reply(dict(boot_id='b', tick=3, action_hz=20, actions=steps), 'b', 3, 5., 20)
        self.assertEqual(plan.at(5.11), steps[2])
        self.assertIsNone(plan.at(5.16))
        self.assertIsNone(plan.at(4.99))

    def test_reject_entire_chunk_for_invalid_slot_or_identity(self):
        valid = dict(boot_id='b', tick=3, action_hz=20, actions=[HOME])
        for delta in [dict(boot_id='a'), dict(tick=2), dict(action_hz=30),
                      dict(actions=[]), dict(actions=[HOME]*9), dict(actions=[[0]*6]),
                      dict(actions=[HOME, [*HOME[:-1], .08]]),
                      *(dict(actions=[[v]*8]) for v in (True, math.inf, math.nan, 8))]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                validate_reply(dict(valid, **delta), 'b', 3, 5., 20)

    def test_matching_paired_frame(self):
        pair = dict(boot_id='boot', tick=42, captured_at_ms=999, positions=HOME, wrist=JPEG, head=JPEG)
        self.assertEqual(paired_frame(pair, 'boot', 46, 1000)[0], 42)
        for delta in (dict(boot_id='old'), dict(tick=1000), dict(captured_at_ms=10),
                      dict(head=None), dict(wrist='xyz'), dict(positions=[0.]*6)):
            with self.assertRaises(ValueError):
                paired_frame(dict(pair, **delta), 'boot', 46, 1000)

    def test_cloud_is_explicit_and_https_only(self):
        for url, allowed in [('https://example.org', False), ('http://example.org', True),
                             ('http://user@localhost', False), ('http://localhost.example.org', False)]:
            with self.assertRaises(ValueError):
                check_url(url, allow_cloud=allowed)
        self.assertTrue(check_url('http://127.0.0.1:9000/predict'))
        self.assertTrue(check_url('https://example.org', allow_cloud=True))

    def test_new_state_token_cannot_refresh_a_frozen_pose_or_restore_lost_lease(self):
        feed = Feedback()
        feed.receive(packet(), 1.)
        feed.receive(dict(packet(), session_sequence=2), 1.2)
        with self.assertRaises(RuntimeError):
            feed.require_fresh(1.27)
        feed.receive(dict(type='claimed', session_id='one', session_sequence=3), 1.28)
        with self.assertRaisesRegex(RuntimeError, 'lease'):
            feed.receive(dict(packet(), session_sequence=4), 1.3)

    def test_refuses_physical_arm_legacy_model_stop_and_replay(self):
        for field, value in [('simulated', False), ('model', 'legacy'), ('stop_latched', True), ('replayed', True)]:
            message = packet()
            state = message['state']
            target = state['arm'] if field in state['arm'] else state['observations']['arm/feedback']
            target[field] = value
            with self.assertRaises(RuntimeError):
                Feedback().receive(message, 1.)


class PolicyIntegrationTests(AioHTTPTestCase):
    async def get_application(self):
        self.gate = ControlGate()
        self.store = Store('boot')
        self.tick = 100
        self.event = asyncio.Event()
        self.observations = []

        async def sample():
            while True:
                self.tick += 1
                for topic in TOPICS:
                    self.store.update(topic, {})
                self.store.update('arm/feedback', dict(tick=self.tick, positions=HOME,
                                  stop_latched=False, replayed=False, workspace_limited=False))
                self.event.set()
                await asyncio.sleep(.01)

        async def frames(request):
            return web.json_response(dict(boot_id='boot', tick=self.tick, positions=HOME,
                                     captured_at_ms=time.time_ns()//1_000_000, wrist=JPEG, head=JPEG))

        async def infer(request):
            observation = await request.json()
            self.observations.append(observation)
            return web.json_response(demo_policy(observation))

        app = create_app(self.store, self.gate, feedback_signal=self.event)
        app.router.add_get('/pair', frames)
        app.router.add_post('/infer', infer)
        self.sample = asyncio.create_task(sample())
        return app

    async def tearDownAsync(self):
        self.sample.cancel()
        await asyncio.gather(self.sample, return_exceptions=True)
        await super().tearDownAsync()

    async def run_demo(self, **kwargs):
        base = str(self.client.make_url('/')).rstrip('/')
        return await run_policy(self.client.session, HttpPolicy(self.client.session, base+'/infer'),
                                instruction='test', base=base, camera_pair=base+'/pair', seconds=.23, **kwargs)

    async def test_shadow_never_claims_or_sends_an_action(self):
        self.gate.claim('human')
        stats = await self.run_demo()
        self.assertTrue(self.gate.status('human')['owned'])
        self.assertIsNone(self.gate.latest())
        self.assertEqual(stats['sent'], 0)
        self.assertGreater(stats['paired'], 0)
        self.assertGreater(stats['slots'], 0)
        self.assertEqual(set(self.observations[0]['images']), {'head', 'wrist'})
        self.assertNotIn('freshness_token', self.observations[0])
        self.assertNotIn('session_id', self.observations[0])

    async def test_explicit_sim_execution_releases_lease(self):
        stats = await self.run_demo(execute_sim=True)
        self.assertGreater(stats['sent'], 0)
        self.assertFalse(self.gate.latest()['enabled'])
        self.assertIsNone(self.gate.owner)

    async def test_late_reply_drops_and_holds_while_feedback_keeps_arriving(self):
        starts = []

        async def worker(observation):
            starts.append(observation['tick'])
            if len(starts) > 1:
                await asyncio.sleep(.15)
            result = demo_policy(observation)
            result['actions'] = result['actions'][:2]
            return result

        base = str(self.client.make_url('/')).rstrip('/')
        stats = await run_policy(self.client.session, worker, base=base, instruction='test',
                                 seconds=.41, execute_sim=True)
        self.assertGreater(stats['stale'], 0)
        self.assertEqual(stats['holds'], 1)
        self.assertGreater(starts[-1]-starts[0], 10)
        self.assertFalse(self.gate.latest()['enabled'])

    async def test_policy_cannot_take_another_operator(self):
        self.gate.claim('human')
        with self.assertRaisesRegex(RuntimeError, 'Another operator'):
            await self.run_demo(execute_sim=True)
        self.assertTrue(self.gate.status('human')['owned'])
        self.assertIsNone(self.gate.latest())
