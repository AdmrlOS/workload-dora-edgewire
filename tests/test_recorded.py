"""Offline tests of the real motor request path up to worker dispatch."""
import os
import unittest
from unittest.mock import AsyncMock, patch

from dora_arm.control import ControlGate
from dora_arm.gem import Skill
from dora_arm.recorded import OFFSETS, WINDOWS, span, sts_block
from dora_arm.telemetry import Store


class RecordedSteps(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 20.
        self.skill = self.make('orin-hanging-v1')
        self.arm = self.skill.arm
        self.sts, self.can = self.arm.buses['sts'], self.arm.buses['can']
        self.j1 = dict(id=1, model='GIM6010-8', issue=None, torque=False, moving=False, turns=0,
                       estimate_unavailable=True, shadow_count=1136, count_in_cpr=6176)
        self.can.state = dict(nodes=[1], node=1, active=False, reading_counts=True, connected=True, units=[self.j1])
        self.units = [dict(id=i, model='STS3250' if i == 3 else 'STS3095', position=WINDOWS[i]['rest'],
                           issue=None, moving=False, speed=0, torque=False, target=None, low=0, high=4095, offset=0, phase=12)
                      for i in range(1, 4)]
        self.sts.state = dict(connected=True, units=self.units)
        self.can.process, self.sts.process = object(), object()
        self.sts.command = AsyncMock()
        self.skill.camera_ready = lambda: True
        self.command = dict(op='arm', boot='boot', client='a'*32, bus='sts', action='drive', id=1,
                            expected=2190, offset=0, expected_torque=False, target=2201)
        # Patch module clocks, leaving the asyncio event loop untouched.
        for module in ['arm','recorded']:
            clock = patch('dora_arm.'+module+'.time')
            mock = clock.start()
            self.addCleanup(clock.stop)
            mock.monotonic.side_effect = lambda: self.now
            mock.monotonic_ns.side_effect = lambda: int(self.now*1e9)

    def make(self, profile):
        with patch.dict(os.environ,GEM_ARM_ADMIRAL='1',GEM_ARM_DEMO='',GEM_ARM_TOKEN_FILE='/nonexistent',
                        GEM_ARM_RECORDED=profile):
            clock = lambda: self.now
            return Skill(Store('boot','test',clock), ControlGate(clock), None, None, motor_viewer=lambda data: True)

    def tick(self, times=1):
        for _ in range(times):
            self.now += .13
            self.can.updated = self.sts.updated = self.now
            self.arm.publish()
        self.command.update(feedback_ms=self.view['feedback_ms'])
        return self.view['recorded']['1']['block']

    @property
    def view(self):
        return self.arm.state['arm']

    async def test_explicit_profile_and_qualified_admiral_viewer_only(self):
        for profile in ('', '1', 'other'):
            other = self.make(profile)
            self.assertNotIn('recorded', other.state['arm'])
            with self.assertRaisesRegex(ValueError, 'configured'):
                await other.arm.dispatch(dict(self.command, feedback_ms=other.state['arm']['feedback_ms']), via_admiral=True)
        self.assertFalse(self.tick(3))
        for changes in [dict(bus='can'),dict(id=True),dict(feedback_ms=-1),dict(id=4)]:
            with self.assertRaises(ValueError):
                await self.skill.dispatch(dict(self.command,**changes), from_agent=True)
        with self.assertRaisesRegex(ValueError,'Reconnect'):
            await self.skill.dispatch(self.command)
        self.sts.command.assert_not_awaited()

    async def test_requires_camera_idle_and_single_use_freshness(self):
        self.assertFalse(self.tick(3))
        self.skill.camera_ready = lambda: False
        with self.assertRaisesRegex(ValueError,'camera'):
            await self.skill.dispatch(self.command, from_agent=True)
        self.skill.camera_ready = lambda: True
        self.skill.state['active'] = True
        with self.assertRaisesRegex(ValueError,'task'):
            await self.skill.dispatch(self.command, from_agent=True)
        self.skill.state['active'] = False
        await self.skill.dispatch(self.command, from_agent=True)
        with self.assertRaisesRegex(ValueError,'expired'):
            await self.skill.dispatch(self.command, from_agent=True)
        self.sts.command.assert_awaited_once()
        self.assertFalse(self.tick())
        await self.skill.dispatch(self.command, from_agent=True)
        self.assertEqual(self.sts.command.await_count,2)

    async def test_hanging_pose_does_not_rebase_the_sliders(self):
        self.j1.update(shadow_count=1544, count_in_cpr=6584)
        for u, at in zip(self.units, (2221,3111,3892)):
            u.update(position=at-OFFSETS[u['id']],offset=OFFSETS[u['id']])
        self.assertFalse(self.tick(3))
        for key, (position,rest) in enumerate(((2221,2190),(3111,3101),(3892,3921)),1):
            window=self.view['recorded'][str(key)]
            self.assertEqual((window['position'],window['rest']),(position,rest))
            self.assertFalse(window['block'])
        for changes in [dict(offset=0), dict(expected_torque=True), dict(target=4201)]:
            with self.assertRaisesRegex(ValueError,'offset'):
                await self.skill.dispatch({**self.command,'offset':1040,**changes},from_agent=True)
        req = dict(self.command, offset=1040, expected=1181, target=4200)
        await self.skill.dispatch(req,from_agent=True)
        self.sts.command.assert_awaited_once()

    def test_every_recorded_tick_round_trips_and_stays_on_branch(self):
        for u in self.units:
            i = u['id']
            w = WINDOWS[i]
            for offset in {0,OFFSETS[i]}:
                for at in range(w['low'],w['high']+1):
                    pos=(at-offset)%4096
                    r=span(dict(u,position=pos,offset=offset))
                    self.assertEqual(r['position'],at)
                    self.assertTrue(0 <= pos+r['start']-at <= pos+r['end']-at <= 4095)
                    if offset or i==2:
                        self.assertEqual((r['start'],r['end']),(w['low'],w['high']))
        self.assertEqual(span(dict(self.units[0],position=104))['start'],4096)
        self.assertEqual(span(dict(self.units[2],position=4095))['end'],4095)
        self.assertIsNone(span(dict(self.units[2],offset=12)))

    async def test_alignment_requires_an_authorized_explicit_action(self):
        self.tick(3)
        request = dict(self.command,action='align',id=None,expected=[2190,3101,3921])
        with self.assertRaisesRegex(ValueError, 'Reconnect'):
            await self.skill.dispatch(request)
        self.skill.camera_ready = lambda: False
        with self.assertRaisesRegex(ValueError,'camera'):
            await self.skill.dispatch(request,from_agent=True)
        self.skill.camera_ready = lambda: True
        self.units[0].update(torque=True,target=2190)
        with self.assertRaisesRegex(ValueError, 'torque off'):
            await self.skill.dispatch(request,from_agent=True)
        self.units[0].update(torque=False,target=None)
        self.sts.command.assert_not_awaited()
        await self.skill.dispatch(request,from_agent=True)
        self.sts.command.assert_awaited_once()

    async def test_j1_direct_is_relative_and_observation_only(self):
        self.j1.update(shadow_count=17520)
        self.assertTrue(self.tick(3))
        shown = self.view['can']['units'][0]
        self.assertEqual(shown['direct_deg'],45.)
        self.assertEqual(shown['turns'],0)
        self.assertNotIn('direct_deg',self.j1)
        self.j1.update(shadow_count=1136, count_in_cpr=6177)
        self.assertTrue(self.tick(4))
        self.assertNotIn('direct_deg',self.view['can']['units'][0])
        self.j1['count_in_cpr']=6176
        for key, value in dict(torque=True,issue='fault',moving=True,model='Other',shadow_count=None).items():
            old = self.j1[key]
            self.j1[key] = value
            self.assertTrue(self.tick(4))
            self.j1[key] = old
        self.assertFalse(self.tick(3))
        self.j1.update(shadow_count=1236, count_in_cpr=6276)
        self.assertTrue(self.tick())
        self.assertFalse(self.tick(3))
        self.now += .36
        self.arm.publish()
        with self.assertRaises(ValueError):
            await self.skill.dispatch(dict(self.command, feedback_ms=self.view['feedback_ms']), from_agent=True)
        self.sts.command.assert_not_awaited()

    async def test_real_reports_and_both_buses_required(self):
        self.assertTrue(self.tick())
        for _ in range(5):
            self.now += .055
            self.sts.updated = self.now
            self.arm.publish()
        self.assertTrue(self.view['recorded']['1']['block'])
        self.assertFalse(self.tick(4))
        self.can.reply = object()
        with self.assertRaises(ValueError):
            await self.skill.dispatch(self.command,from_agent=True)
        self.sts.command.assert_not_awaited()

    def test_windows_check_configuration_and_companions(self):
        self.assertFalse(self.tick(3))
        for i in WINDOWS:
            self.assertFalse(self.view['recorded'][str(i)]['block'])
        for changes in [dict(model='STS3250'),dict(position=2300),dict(position=0),dict(torque=True,target=None),
                        dict(issue='fault'),dict(limits=dict(negative=3000)),dict(moving=True),dict(phase=140)]:
            other = [self.units[0], dict(self.units[1],**changes),self.units[2]]
            self.assertTrue(sts_block(other,1))
        self.units[1].update(torque=True,position=3091,target=3090)
        self.assertFalse(sts_block(self.units,2))
        self.assertFalse(sts_block(self.units,3))
        self.units[1]['moving'] = True
        self.assertTrue(sts_block(self.units,3))
        self.assertTrue(sts_block(self.units[:-1],2))
