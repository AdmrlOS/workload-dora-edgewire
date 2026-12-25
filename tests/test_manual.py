"""Gesture-only control, using an in-memory EdgeWire peer and demo motors."""
import asyncio
import math
import os
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from dora_arm import body, mirror
from dora_arm.control import ControlGate
from dora_arm.datagram import DatagramService, encode
from dora_arm.gem import Skill
from dora_arm.model import HOME
from dora_arm.recording import CaptureControls
from dora_arm.telemetry import Store, TOPICS


class ManualTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, self.gate = Store('boot'), ControlGate()
        self.captures = CaptureControls()
        self.service = DatagramService(self.store, self.gate, captures=self.captures)
        self.service.connection_made(Mock())
        self.address = ('127.0.0.1', 1000)
        self.service.datagram_received(encode(dict(type='hello', _client='a'*32, _packet=1)), self.address)
        self.viewer = self.service.peers[self.address]['session']
        self.viewer.handle(dict(type='claim'))
        self.sequence = 0
        self.install(demo=False)
        # Never discover serial hardware, even on unexpected startup paths.
        self.enterContext(patch('dora_arm.arm.find', side_effect=AssertionError('Unexpected bus access')))

    def install(self, demo):
        env = dict(GEM_ARM_ADMIRAL='1', GEM_ARM_RECORDED='orin-hanging-v1',
                   GEM_ARM_DEMO='1' if demo else '', GEM_ARM_TOKEN_FILE='/nonexistent')
        with patch.dict(os.environ, env):
            self.skill = Skill(self.store, self.gate, None, self.captures, motor_viewer=self.service.motor_viewer)
        self.skill.scene, self.skill.wrist = Mock(), Mock()
        self.skill.scene.live.return_value = self.skill.wrist.live.return_value = True
        self.arm = self.skill.arm
        self.link = self.arm.mirror
        if demo:
            self.addAsyncCleanup(self.link.close)
        else:
            self.link.process = Mock()
            self.link.tell = Mock()
            worker = mirror.Mirror(mirror.DemoMotors(), holding=True)
            worker.step(.01, time.monotonic())
            self.link.state = worker.state()

    def tick(self):
        for topic in TOPICS:
            self.store.update(topic, dict(positions=HOME, velocities=[0.]*8) if topic == 'arm/feedback' else {})
        self.arm.publish()
        return self.viewer.state()['freshness_token']

    def request(self, **updates):
        token = self.tick()
        request = dict(op='arm', action='manual', gesture='b'*32, session=self.viewer.id, boot='boot',
                       feedback_ms=self.arm.state['arm']['feedback_ms'], client='a'*32, freshness_token=token,
                       source='wrist' if updates.get('wrist') else 'head')
        return {**request, **updates}

    async def begin(self, **updates):
        return await self.skill.dispatch(self.request(**updates), from_agent=True)

    def target(self, **changes):
        self.sequence += 1
        values = dict(type='target', manual='b'*32, sequence=self.sequence, positions=HOME,
                      freshness_token=self.tick(), enabled=True)
        return self.viewer.handle({**values, **changes})

    async def test_probe_is_non_claiming_and_manual_requires_a_current_authorized_owner(self):
        request = self.request(action='probe', freshness_token=None)
        self.arm.owner, self.arm.until = 'other', math.inf
        self.assertEqual(await self.skill.dispatch(request, from_agent=True), dict(ok=True))
        self.assertEqual((self.arm.owner, self.arm.until), ('other', math.inf))
        for data in (dict(request, client='x'*32), dict(request, session='stranger')):
            with self.assertRaisesRegex(ValueError, 'Reconnect'):
                await self.skill.dispatch(data, from_agent=True)
        self.arm.owner, self.arm.until = None, 0
        with self.assertRaisesRegex(ValueError, 'Reconnect'):
            await self.skill.dispatch(self.request())
        for bad in (dict(gesture='bad'), dict(gesture=True), dict(wrist=1), dict(boot='old'),
                    dict(feedback_ms=-1), dict(session='other'), dict(client='z'*32), dict(freshness_token=None)):
            with self.assertRaises(ValueError):
                await self.begin(**bad)
        self.gate.release(self.viewer.id)
        with self.assertRaisesRegex(ValueError, 'Take control'):
            await self.begin()
        self.link.tell.assert_not_called()

    async def test_worker_must_be_holding_and_fresh(self):
        for sequence, phase in enumerate(('joining', 'mirroring', 'parking', 'parked')):
            self.link.state['phase'] = phase
            with self.assertRaises(ValueError):
                await self.begin(gesture=f'{sequence:032x}')
        self.link.state.update(phase='holding', sampled_ms=0)
        with self.assertRaisesRegex(ValueError, 'fresh'):
            await self.begin()
        self.link.tell.assert_not_called()

    async def test_stop_while_starting_cannot_be_overridden_by_a_late_reply(self):
        async def interrupted():
            self.skill.stop('arm')
            self.link.process = Mock()

        self.link.process = None
        self.arm._start_worker = AsyncMock(side_effect=interrupted)
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            await self.begin()
        self.assertIsNone(self.arm.gesture)
        self.link.tell.assert_called_once_with(do='hold')

    async def test_release_during_start_and_takeover_cancel_a_pending_grant(self):
        for i, takeover in enumerate((False, True)):
            await asyncio.sleep(.002)
            async def interrupted():
                self.link.process = Mock()
                if takeover:
                    self.gate.release(self.viewer.id)
                    self.gate.claim('other')
                    self.gate.release('other')
                    self.gate.claim(self.viewer.id)
                else:
                    self.viewer.handle(dict(type='gem_stop', run_id='arm'))

            self.link.process = None
            self.arm._start_worker = AsyncMock(side_effect=interrupted)
            with self.assertRaisesRegex(ValueError, 'interrupted'):
                await self.begin(gesture=f'{i:032x}')
            self.assertIsNone(self.gate.manual)
            self.assertIsNone(self.arm.gesture)
        # Release while the reliable start is pending sends Stop. Losing
        # ownership cancels the grant without issuing another motor command.
        self.link.tell.assert_called_once_with(do='hold')

    async def test_managed_arm_rejects_previous_viewers_and_simulator_controls(self):
        self.link.process = None
        self.arm._start_worker = AsyncMock()
        for invalid in (None, 'model', 'wrist', 'virtual'):
            with self.assertRaisesRegex(ValueError, 'dashboard'):
                await self.begin(source=invalid)
        legacy = self.request()
        del legacy['source']
        with self.assertRaisesRegex(ValueError, 'dashboard'):
            await self.skill.dispatch(legacy, from_agent=True)
        with self.assertRaisesRegex(ValueError, 'mirroring is disabled'):
            await self.begin(action='mirror')
        for op in ('scene', 'start', 'pack', 'execute', 'shadow'):
            with self.assertRaisesRegex(ValueError, 'disabled'):
                await self.skill.dispatch(dict(op=op, boot='boot'))
        with self.assertRaisesRegex(ValueError, 'disabled'):
            self.viewer.handle(dict(type='target', positions=HOME, sequence=1,
                                    enabled=True, freshness_token=self.tick()))
        self.assertIsNone(self.gate.latest())
        for action in ('record', 'replay'):
            reply = self.viewer.handle(dict(type='recording', request_id='a'*16, action=action,
                                            freshness_token=self.tick()))
            self.assertIn('disabled', reply['message'])
        self.arm._start_worker.assert_not_awaited()
        self.link.tell.assert_not_called()

    async def test_projection_requires_existing_hold_and_uses_the_scene_interlock(self):
        self.link.process = None
        self.arm._start_worker = AsyncMock()
        with self.assertRaisesRegex(ValueError, 'holding'):
            await self.begin(source='projection')
        self.arm._start_worker.assert_not_awaited()
        self.link.process = Mock()
        for axis in (-1, 7, False, 3.5, '4'):
            with self.assertRaisesRegex(ValueError, 'axis'):
                await self.begin(source='projection', axis=axis)
        self.skill.scene.live.return_value = False
        with self.assertRaisesRegex(ValueError, 'scene'):
            await self.begin(source='projection')
        self.skill.scene.live.return_value = True
        await self.begin(source='projection', axis=3)
        self.assertEqual(self.link.tell.call_args.kwargs['axis'], 3)
        self.skill.scene.live.return_value = False
        self.arm._manual_feed()
        self.link.tell.assert_called_with(do='hold')

    async def test_a_fast_second_gesture_can_start_after_release_but_old_packets_cannot(self):
        await self.begin()
        self.target()
        self.target(enabled=False)
        await self.begin(gesture='c'*32)
        self.assertEqual(self.arm.gesture, 'c'*32)
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.target(sequence=3)
        self.assertIsNone(self.gate.latest())
        self.arm._manual_feed()
        self.link.tell.assert_called_with(do='hold')

    async def test_only_matching_targets_reach_the_worker_and_never_the_simulator(self):
        with self.assertRaises(ValueError):
            self.target()
        result = await self.begin()
        self.assertTrue(result['ok'])
        self.assertEqual(result['state']['actual'], self.link.state['actual'])
        self.assertEqual(self.arm.state['arm']['mirror']['gesture'], 'b'*32)
        self.assertTrue(self.arm.state['arm']['mirror']['manual'])
        self.arm._manual_feed()
        self.assertEqual(self.link.tell.call_count, 1)
        self.target()
        self.target(positions=HOME[:7]+[.025])
        self.arm._manual_feed()
        self.arm._manual_feed()
        self.assertEqual(self.link.tell.call_count, 2)
        sent = self.link.tell.call_args.kwargs
        self.assertEqual(sent['do'], 'manual')
        self.assertEqual(sent['q'], [math.degrees(q) for q in HOME[:7]])
        self.assertEqual(sent['gap'], .025)
        self.assertIsNone(self.gate.latest())
        for op in ('start', 'pack', 'execute', 'shadow', 'real-shadow', 'scene'):
            with self.assertRaisesRegex(ValueError, 'Release manual'):
                await self.skill.dispatch(dict(boot='boot', op=op))
        with self.assertRaisesRegex(ValueError, 'Release manual'):
            await self.begin(action='mirror')
        self.viewer.handle(dict(type='gem_stop', run_id='arm'))
        self.link.tell.assert_called_with(do='hold')
        with self.assertRaises(ValueError):
            self.target()
        with self.assertRaises(ValueError):
            await self.begin()
        self.assertIsNone(self.gate.latest())

    async def test_tagged_release_stops_the_worker_and_never_updates_the_simulator(self):
        await self.begin()
        self.target()
        self.arm._manual_feed()
        self.target(enabled=False)
        self.assertIsNone(self.gate.manual)
        self.assertIsNone(self.gate.latest())
        self.arm._manual_feed()
        self.link.tell.assert_called_with(do='hold')
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.target()

    async def test_invalid_or_replayed_packets_cannot_trigger_or_restart_motion(self):
        for i, bad in enumerate((dict(positions=HOME[:7]), dict(positions=[math.nan]*8),
                                 dict(manual='a'*32), dict(manual=3), dict(cartesian=True),
                                 dict(freshness_token=None), dict(reset_scene=True), dict(sequence=0))):
            gesture = f'{i:032x}'
            await asyncio.sleep(.002)
            await self.begin(gesture=gesture)
            self.link.tell.reset_mock()
            with self.assertRaises(ValueError):
                self.target(**{'manual': gesture, **bad})
            self.arm._manual_feed()
            self.link.tell.assert_called_once_with(do='hold')
            self.assertIsNone(self.gate.latest())
            self.assertIsNone(self.arm.gesture)

    async def test_every_live_guard_ends_the_gesture_and_requires_a_fresh_one(self):
        for i, cause in enumerate(('scene', 'wrist', 'task', 'replay', 'owner', 'feedback', 'worker', 'timeout')):
            self.install(demo=False)
            self.gate.claim(self.viewer.id)
            self.captures.observe(dict(mode='idle'))
            gesture = f'{i:032x}'
            if cause in ('scene', 'wrist'):
                camera = getattr(self.skill, cause)
                camera.live.return_value = False
                with self.assertRaisesRegex(ValueError, 'camera'):
                    await self.begin(gesture=gesture, wrist=True)
                camera.live.return_value = True
            await self.begin(gesture=gesture, wrist=True)
            self.target(manual=gesture)
            if cause in ('scene', 'wrist'):
                camera.live.return_value = False
            elif cause == 'task':
                self.skill.state.update(active=True)
            elif cause == 'replay':
                self.captures.observe(dict(mode='replaying'))
            elif cause == 'owner':
                self.gate.release(self.viewer.id)
            elif cause == 'feedback':
                self.store.update('arm/feedback', dict(stop_latched=True))
            elif cause == 'worker':
                self.link.state['sampled_ms'] = 0
            elif cause == 'timeout':
                self.gate.manual['until'] = 0.
            self.arm._manual_feed()
            self.link.tell.assert_called_with(do='hold')
            self.assertIsNone(self.arm.gesture, cause)
            with self.assertRaises(ValueError):
                self.target(manual=gesture)

    async def test_demo_process_holds_steers_and_stops_without_joining_the_simulator(self):
        self.install(demo=True)
        result = await self.begin()
        start = result['state']
        self.assertEqual(start['phase'], 'holding')
        self.assertEqual(start['actual'], mirror.DemoMotors().actual)
        q = [math.radians(v) for v in start['actual']]+[.03]
        q[0] += .14
        for _ in range(10):
            self.target(positions=q)
            await asyncio.sleep(.03)
        state = self.link.state
        self.assertEqual(state['phase'], 'manual')
        self.assertGreater(state['sampled_ms'], start['sampled_ms'])
        self.assertGreater(state['actual'][0], start['actual'][0]+1)
        self.assertEqual(state['actual'][1:], start['actual'][1:])
        self.assertGreater(state['gap_mm'], 0)
        self.viewer.handle(dict(type='target', enabled=False, positions=HOME, sequence=self.sequence+1,
                                freshness_token=self.tick()))
        for _ in range(8):
            self.tick()
            await asyncio.sleep(.03)
        self.assertIsNone(self.arm.gesture)
        self.assertEqual(self.link.state['phase'], 'holding')
        self.assertNotEqual(self.link.state['actual'], [math.degrees(v) for v in HOME[:7]])
        await self.begin(gesture='c'*32)
        self.viewer.handle(dict(type='gem_stop', run_id='arm'))
        await self.begin(action='mirror')
        await asyncio.sleep(.1)
        self.assertEqual(self.link.state['phase'], 'joining')


class ManualWorkerTests(unittest.TestCase):
    def test_manual_never_rises_and_limits_each_goal_before_tracking_and_braking(self):
        motors = mirror.DemoMotors()
        start = motors.actual[:]
        worker = mirror.Mirror(motors, holding=True)
        worker.pose([90.]*7, [10.]*7, 0., .06)
        worker.begin_manual('gesture', .5)
        for i in range(10):
            worker.step(.01, i*.01)
        self.assertEqual(motors.actual, start)
        self.assertEqual(motors.gap, 0.)
        worker.manual('gesture', [145.]*7, .06, .35, .1)
        self.assertTrue(all(abs(v-a) <= mirror.MANUAL_DEGREES for v, a in zip(worker.target, start)))
        self.assertLessEqual(worker.wanted, mirror.MANUAL_GAP)
        for i in range(10, 60):
            worker.step(.01, i*.01)
            for velocity, speed in zip(worker.tracker.velocity, body.SPEED):
                self.assertLessEqual(abs(velocity), speed*mirror.SLOW+.01)
        self.assertEqual(worker.phase, 'holding')
        worker.manual('gesture', start, 0., 1., .61)
        self.assertEqual(worker.phase, 'holding')
        self.assertIsNone(worker.gesture)
        self.assertTrue(motors.powered)
        held_gap = motors.gap
        with patch.object(mirror, 'RISE', wraps=mirror.RISE) as rise:
            worker.resume()
            rise.assert_called_once()
        self.assertEqual(worker.phase, 'joining')
        worker.step(.01, .62)
        self.assertEqual(motors.gap, held_gap)
