"""Closed-loop trial checks against an ephemeral, isolated GEM simulator."""
import asyncio
import base64
import math
import time
import unittest

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from dora_arm.control import ControlGate
from dora_arm.model import HOME, ArmController, ArmPlant, inverse_kinematics, tool_tip
from dora_arm.physics import BALL_HOME, DROP_ZONE, LIFT_HEIGHT, BallWorld
from dora_arm.telemetry import Store, TOPICS
from dora_arm.web import create_app
from scripts.smolvla_trial import Score, first_target, run_trial


class TrialTests(unittest.TestCase):
    def test_invalid_chunk_never_yields_a_partial_target(self):
        for result in ([], [HOME]*65, [HOME, [math.nan]*8], [True]*8, [0.]*6,
                       [HOME, [*HOME[:-1], .075]]):
            with self.assertRaises(ValueError):
                first_target(result)
        self.assertEqual(first_target(HOME), HOME)
        self.assertEqual(first_target([HOME, [0.]*8]), HOME)

    def test_existing_placement_and_unlifted_ball_do_not_count(self):
        def frame(tick, held, placed):
            return dict(tick=tick, ball=dict(reset=0, p=BALL_HOME, held=held, placed=placed))
        score = Score(frame(1, False, True))
        score.observe(frame(2, False, True))
        self.assertFalse(score.report()['success'])
        score.observe(frame(3, True, False))
        score.observe(frame(4, False, True))
        self.assertFalse(score.report()['lifted'])
        self.assertFalse(score.report()['success'])


class TrialIntegrationTests(AioHTTPTestCase):
    async def get_application(self):
        self.gate, self.store = ControlGate(), Store('trial')
        self.arm, self.world = ArmPlant(), BallWorld()
        self.event = asyncio.Event()
        self.tick = 0
        self.reset_count = 0
        self.blocks = None
        self.blocked = False
        self.sample_task = asyncio.create_task(self.simulate())
        app = create_app(self.store, self.gate, feedback_signal=self.event)

        async def pair(request):
            return web.json_response(await self.capture(None, None))

        app.router.add_get('/pair', pair)
        return app

    async def simulate(self):
        controller = ArmController()
        last = time.monotonic()
        while True:
            now = time.monotonic()
            controller.positions, controller.feedback_at = self.arm.positions[:], now
            command = self.gate.latest()
            if command and controller.accept(command, now) and command['reset_scene']:
                self.world.reset(command['sequence'])
                self.reset_count += 1
                self.blocks = None
            servo = controller.servo(now)
            self.arm.step(servo, now, now-last)
            self.world.step(self.arm.positions, now-last)
            last = now
            self.tick += 1
            if not self.blocked:
                for topic in TOPICS:
                    self.store.update(topic, {})
                self.store.update('arm/feedback', dict(
                    positions=self.arm.positions[:], tick=self.tick, velocities=self.arm.velocities[:],
                    session_id=servo['session_id'], applied_sequence=servo['sequence'],
                    tool=tool_tip(self.arm.positions), workspace_limited=self.arm.workspace_limited,
                    replayed=False, stop_latched=False, blocks=self.blocks, ball=dict(
                        held=self.world.grasped, placed=self.world.placed,
                        p=self.world.position[:], reset=self.world.reset_sequence)))
                self.event.set()
            await asyncio.sleep(.01)

    async def capture(self, client, base):
        encoded = base64.b64encode(b'\xff\xd8fixture\xff\xd9').decode()
        return dict(boot_id=self.store.boot_id, positions=self.arm.positions[:], tick=self.tick,
                    captured_at_ms=time.time_ns()//1_000_000, wrist=encoded, head=encoded)

    async def tearDownAsync(self):
        self.sample_task.cancel()
        await asyncio.gather(self.sample_task, return_exceptions=True)
        await super().tearDownAsync()

    async def trial(self, predict, **kwargs):
        base = str(self.client.make_url('/')).rstrip('/')
        kwargs.setdefault('camera_pair', base+'/pair')
        return await run_trial(self.client.session, base, predict, **kwargs)

    async def test_shadow_has_no_control_side_effects(self):
        self.gate.claim('person')

        async def predict(positions, images):
            self.assertEqual(set(images), {'head', 'wrist'})
            self.assertEqual(positions, HOME)
            return [*positions[:-1], .04]

        report = await self.trial(predict)
        self.assertEqual(len(report['steps']), 1)
        self.assertEqual(report['steps'][0]['delta'], [0.]*8)
        self.assertIsNone(self.gate.latest())
        self.assertTrue(self.gate.status('person')['owned'])
        with self.assertRaisesRegex(ValueError, 'Reset'):
            await self.trial(predict, reset=True)
        with self.assertRaisesRegex(RuntimeError, 'Another operator'):
            await self.trial(predict, execute_sim=True)
        self.assertIsNone(self.gate.latest())

    async def test_ball_trial_on_blocks_requires_explicit_reset(self):
        async def predict(positions, images):
            return positions

        self.blocks = dict(revision=1)
        await asyncio.sleep(.04)
        with self.assertRaisesRegex(RuntimeError, 'ball scene'):
            await self.trial(predict, execute_sim=True, max_steps=1)
        self.assertIsNone(self.gate.latest())
        await self.trial(predict, execute_sim=True, max_steps=1, reset=True)
        self.assertEqual(self.reset_count, 1)
        self.assertIsNone(self.blocks)

    async def test_idle_dashboard_transfer_never_takes_active_operator(self):
        async def predict(positions, images):
            return positions

        self.gate.claim('human', take_idle=True)
        with self.assertRaisesRegex(RuntimeError, 'Another operator'):
            await self.trial(predict, execute_sim=True, take_idle=True)
        self.assertTrue(self.gate.status('human')['owned'])
        self.gate.release('human')
        self.gate.claim('dashboard')
        result = await self.trial(predict, execute_sim=True, take_idle=True, max_steps=1)
        self.assertEqual(len(result['steps']), 1)
        self.assertIsNone(self.gate.owner)

    async def test_drift_during_inference_discards_prediction(self):
        async def predict(positions, images):
            self.arm.positions[1] += .04
            await asyncio.sleep(.2)
            return HOME

        with self.assertRaisesRegex(RuntimeError, 'moved'):
            await self.trial(predict, execute_sim=True)
        self.assertFalse(self.gate.latest()['enabled'])
        self.assertIsNone(self.gate.owner)

    async def test_stalled_feedback_cancels_inference(self):
        async def predict(positions, images):
            self.blocked = True
            await asyncio.sleep(.7)
            return HOME

        with self.assertRaisesRegex(RuntimeError, 'telemetry'):
            await self.trial(predict, execute_sim=True)
        self.assertFalse(self.gate.latest()['enabled'])
        self.assertIsNone(self.gate.owner)

    async def test_slow_predictor_holds_pose_and_executes_one_target(self):
        async def predict(positions, images):
            before = self.tick
            await asyncio.sleep(1.65)
            self.assertGreater(self.tick, before+10)
            self.assertFalse(self.gate.latest()['enabled'])
            self.assertEqual(self.arm.positions, positions)
            return [[*positions[:-1], .04], HOME]

        report = await self.trial(predict, camera_pair=self.capture, execute_sim=True, max_steps=1)
        self.assertAlmostEqual(report['steps'][0]['delta'][-1], -.02, delta=.001)
        self.assertFalse(report['success'])
        self.assertEqual(self.reset_count, 0)
        self.assertFalse(self.gate.latest()['enabled'])
        self.assertIsNone(self.gate.owner)

    async def test_grasp_lift_release_and_placement_scored_from_measurements(self):
        # Known-good absolute poses are test fixtures only. The harness must
        # request all five predictions and never inject a fallback action.
        def pose(xy, height, gap):
            return inverse_kinematics([*xy[:2], height], [*HOME[:-1], gap])

        targets = iter([pose(BALL_HOME, .026, .06), pose(BALL_HOME, .026, .035),
                        pose(BALL_HOME, LIFT_HEIGHT, .035), pose(DROP_ZONE, LIFT_HEIGHT, .035),
                        pose(DROP_ZONE, LIFT_HEIGHT, .06)])
        observed = []

        async def predict(positions, images):
            self.assertFalse(self.gate.latest()['enabled'])
            return next(targets)

        report = await self.trial(predict, execute_sim=True, reset=True, max_steps=5,
                                  on_step=observed.append)
        self.assertEqual(self.reset_count, 1)
        self.assertEqual(len(observed), 5)
        self.assertTrue(report['success'], report['event_ticks'])
        self.assertTrue(self.world.placed)
        self.assertLess(math.dist(self.world.position[:2], DROP_ZONE[:2]), .02)
        self.assertEqual(list(report['event_ticks']), ['grasped', 'lifted', 'released', 'placed'])
        self.assertFalse(self.gate.latest()['enabled'])
        self.assertIsNone(self.gate.owner)
