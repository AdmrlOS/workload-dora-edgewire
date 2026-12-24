"""Power controls over a local test peer. All adapter discovery is disabled."""
import asyncio
import os
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from dora_arm.control import ControlGate
from dora_arm.datagram import DatagramService, encode
from dora_arm.gem import Skill
from dora_arm.mirror import DemoMotors, Mirror
from dora_arm.model import HOME
from dora_arm.recording import CaptureControls
from dora_arm.telemetry import Store, TOPICS


class ArmActions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch('dora_arm.arm.find', side_effect=AssertionError('Unexpected bus access')))
        self.store, self.gate = Store('test'), ControlGate()
        self.service = DatagramService(self.store, self.gate)
        self.service.connection_made(Mock())
        addr = ('127.0.0.1', 1000)
        self.service.datagram_received(encode(dict(type='hello', _client='a'*32, _packet=1)), addr)
        self.peer = self.service.peers[addr]
        self.viewer = self.peer['session']
        self.viewer.handle(dict(type='claim'))
        self.install()

    def install(self, demo=False):
        with patch.dict(os.environ, GEM_ARM_ADMIRAL='1', GEM_ARM_RECORDED='orin-hanging-v1',
                        GEM_ARM_DEMO='1' if demo else '', GEM_ARM_TOKEN_FILE='/nonexistent'):
            self.skill = Skill(self.store, self.gate, None, CaptureControls(), motor_viewer=self.service.motor_viewer)
        self.skill.scene = Mock()
        self.skill.scene.live.return_value = True
        self.arm = self.skill.arm
        self.link = self.arm.mirror
        if demo:
            self.addAsyncCleanup(self.link.close)
        else:
            self.link.tell = Mock()
            self.holding()

    def holding(self):
        self.link.process = Mock()
        self.link.state = dict(phase='holding', sampled_ms=time.monotonic_ns()//1_000_000)

    def cold(self):
        self.link.process = self.link.state = None

    def tick(self):
        self.peer['seen'] = time.monotonic()
        for topic in TOPICS:
            self.store.update(topic, dict(positions=HOME, velocities=[0.]*8) if topic == 'arm/feedback' else {})
        self.arm.publish()
        return self.viewer.state()['freshness_token']

    def data(self, action, **overrides):
        token = self.tick()
        return dict(op='arm', action=action, boot='test', client='a'*32, session=self.viewer.id,
                    feedback_ms=self.arm.state['arm']['feedback_ms'], confirmed=True, supported=True,
                    freshness_token=token) | overrides

    async def ask(self, action, **overrides):
        return await self.skill.dispatch(self.data(action, **overrides), from_agent=True)

    async def test_actions_require_a_confirmed_fresh_owner_on_the_measured_profile(self):
        for action in ('park', 'release_all', 'resume_control'):
            for override in (dict(confirmed=False), dict(confirmed=1), dict(client='z'*32),
                             dict(session='wrong'), dict(boot='old'), dict(feedback_ms=-1),
                             dict(freshness_token='expired')):
                with self.assertRaises(ValueError):
                    await self.ask(action, **override)
            with self.assertRaises(ValueError):
                await self.skill.dispatch(self.data(action))
            self.arm.can_mirror = False
            with self.assertRaisesRegex(ValueError, 'measured'):
                await self.ask(action)
            self.arm.can_mirror = True
        for supported in (False, 1, None):
            with self.assertRaisesRegex(ValueError, 'Support'):
                await self.ask('release_all', supported=supported)
        self.gate.release(self.viewer.id)
        for action in ('park', 'release_all'):
            with self.assertRaisesRegex(ValueError, 'Take control'):
                await self.ask(action)
        self.link.tell.assert_not_called()

    async def test_motion_replay_and_stale_worker_block_power_actions(self):
        for action in ('park', 'release_all'):
            for phase in ('joining', 'mirroring', 'manual', 'parking'):
                self.link.state['phase'] = phase
                with self.assertRaisesRegex(ValueError, 'hold'):
                    await self.ask(action)
            self.holding()
            self.link.state['sampled_ms'] = 1
            with self.assertRaisesRegex(ValueError, 'fresh'):
                await self.ask(action)
            self.holding()
            self.gate.reserve_manual(self.viewer.id, 'b'*32)
            with self.assertRaisesRegex(ValueError, 'manual'):
                await self.ask(action)
            self.gate.end_manual(self.viewer.id)
            for key in ('active', 'busy'):
                self.skill.state[key] = True
                with self.assertRaisesRegex(ValueError, 'task'):
                    await self.ask(action)
                self.skill.state[key] = False
            self.skill.captures.observe(dict(mode='replaying'))
            with self.assertRaisesRegex(ValueError, 'replay'):
                await self.ask(action)
            self.skill.captures.observe(dict(mode='idle'))
        self.link.tell.assert_not_called()

    async def test_cold_park_rechecks_stop_and_video_after_initialisation(self):
        for reason in ('stop', 'camera', 'owner'):
            self.install()
            self.cold()
            self.skill.scene.live.return_value = False
            with self.assertRaisesRegex(ValueError, 'camera'):
                await self.ask('park')
            self.skill.scene.live.return_value = True

            async def interrupted():
                self.holding()
                if reason == 'stop':
                    self.skill.stop('arm')
                elif reason == 'owner':
                    self.gate.release(self.viewer.id)
                else:
                    self.skill.scene.live.return_value = False

            self.arm._start_worker = AsyncMock(side_effect=interrupted)
            with self.assertRaises(ValueError):
                await self.ask('park')
            self.assertTrue(self.link.direct)
            self.assertIsNone(self.arm.power_action)
            self.assertFalse(any(call.kwargs['do'] == 'park' for call in self.link.tell.call_args_list))
            await asyncio.sleep(.002)

    async def test_park_brakes_and_does_not_resume_when_owner_or_camera_returns(self):
        for reason in ('camera', 'owner', 'stop'):
            self.install()
            self.gate.claim(self.viewer.id)
            request = self.data('park')
            await self.skill.dispatch(request, from_agent=True)
            self.assertEqual(self.link.tell.call_args.kwargs['do'], 'park')
            self.assertGreater(self.link.tell.call_args.kwargs['until'], time.monotonic())
            self.link.state['phase'] = 'parking'
            with self.assertRaises(ValueError):
                await self.ask('mirror')
            with self.assertRaises(ValueError):
                await self.skill.dispatch(dict(op='start', boot='test'))
            if reason == 'camera':
                self.skill.scene.live.return_value = False
            elif reason == 'owner':
                self.gate.release(self.viewer.id)
            else:
                self.skill.stop('arm')
            self.arm._manual_feed()
            self.skill.scene.live.return_value = True
            self.gate.claim(self.viewer.id)
            self.arm._manual_feed()
            self.link.tell.assert_called_with(do='hold')
            self.assertIsNone(self.arm.power_action)
            with self.assertRaisesRegex(ValueError, 'expired'):
                await self.skill.dispatch(request, from_agent=True)

    def test_park_worker_brakes_on_missing_heartbeat_and_ignores_delayed_updates(self):
        worker = Mirror(DemoMotors(), holding=True)
        worker.park(until=1.)
        worker.park_heartbeat(1.2, now=.95)
        worker.step(.01, 1.05)
        self.assertEqual(worker.phase, 'parking')
        worker.park_heartbeat(1.4, now=1.21)
        worker.step(.01, 1.22)
        self.assertEqual(worker.phase, 'holding')
        worker.park_heartbeat(1.6, now=1.25)
        worker.step(.01, 1.26)
        self.assertEqual(worker.phase, 'holding')

    async def test_partial_release_stays_locked_until_new_confirmed_acknowledgement(self):
        self.skill.scene.live.return_value = False
        partial = dict(ok=False, sts_off=[1, 2], can_idle=False, errors=['No reply'])
        self.link.release_all = AsyncMock(return_value=partial)
        stale = self.data('resume_control')
        result = await self.ask('release_all')
        self.assertEqual(result, dict(ok=False, release_all=partial))
        self.assertTrue(self.arm.release_locked)
        self.link.release_all.assert_awaited_once_with(None)
        await asyncio.sleep(.002)
        with self.assertRaisesRegex(ValueError, 'expired'):
            await self.skill.dispatch(stale, from_agent=True)
        with self.assertRaises(ValueError):
            await self.ask('resume_control', confirmed=False)
        self.skill.scene.live.return_value = True
        for action in ('manual', 'move', 'hold', 'mirror', 'park'):
            with self.assertRaisesRegex(ValueError, 'resuming'):
                await self.ask(action)
        self.assertTrue((await self.ask('resume_control'))['ok'])
        self.assertFalse(self.arm.release_locked)
        self.link.tell.assert_not_called()

    async def test_demo_park_then_unpowered_release_and_warm_release(self):
        for warm in (False, True):
            self.install(demo=True)
            self.gate.claim(self.viewer.id)
            if warm:
                self.link.direct = True
                await self.arm._start_worker()
            else:
                self.assertTrue((await self.ask('park'))['ok'])
                async with asyncio.timeout(25):
                    while self.link.running:
                        self.tick()
                        self.gate.claim(self.viewer.id)
                        await asyncio.sleep(.04)
                self.assertTrue(self.arm.parked, self.link.note)
                await asyncio.sleep(.003)
            result = await self.ask('release_all')
            self.assertEqual(result['release_all'], dict(ok=True, can_idle=True, sts_off=list(range(1, 8)), errors=[]))
            status = self.skill.state['arm']['mirror']
            self.assertFalse(status['running'] or status['parked'])
            self.assertTrue(status['release_locked'] and status['power_controls'])
            self.assertIsNone(status['power_action'])
            self.assertEqual(status['release_all'], result['release_all'])
            await asyncio.sleep(.003)
            await self.ask('resume_control')
            self.assertFalse(self.link.running)
