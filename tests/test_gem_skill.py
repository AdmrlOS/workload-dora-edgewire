import asyncio
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer
import numpy as np

from dora_arm.control import ControlGate
from dora_arm.gem import Skill, SURVEY, waypoints
from dora_arm.model import tool_tip
from dora_arm.session import ControlSession
from dora_arm.telemetry import Store, TOPICS
from dora_arm.web import create_app


class GemTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, self.gate = Store('boot'), ControlGate()
        self.skill = Skill(self.store, self.gate, None, None)
        self.frame = dict(positions=SURVEY, velocities=[0.]*8, tick=13,
                          ball=dict(p=[.15,.025,.024], reset=2, held=False, placed=False))
        for topic in TOPICS:
            self.store.update(topic, self.frame if topic == 'arm/feedback' else {})

    def test_adapter_contract(self):
        path = Path(__file__).resolve().parents[1]/'models/gem-act/ball.npz'
        with np.load(path, allow_pickle=False) as head:
            self.assertEqual(head['weights'].shape, (307200, 2))
            self.assertTrue(np.isfinite(head['weights']).all())
            np.testing.assert_allclose(head['survey'], SURVEY)

    def test_reject_untrusted_pickups(self):
        for point in (None, [True,0], [0,0], [float('nan'),.02], [.1,100], [.13,.21]):
            with self.assertRaises(ValueError):
                waypoints(point)
        poses = dict(waypoints([.175,.07]))
        self.assertEqual(len(poses),8)
        np.testing.assert_allclose(tool_tip(poses['Grasp']),[.175,.07,.027],atol=1e-6)
        np.testing.assert_allclose(tool_tip(poses['Release']),[.125,.215,.04],atol=1e-6)

    async def test_reject_other_origin_and_stale_boot(self):
        async with TestClient(TestServer(create_app(self.store,self.gate))) as client:
            for origin, code in [('https://external.example',403),(str(client.make_url('/')).rstrip('/'),400)]:
                r = await client.post('/api/gem', headers={'Origin':origin},
                                      json={'boot':'stale','op':'start'})
                self.assertEqual(r.status,code)
        self.assertIsNone(self.gate.latest())

    async def test_native_prediction_cannot_activate_motion(self):
        self.skill.socket = 'mock'
        self.skill.infer = AsyncMock(return_value={'target':[90]*8})
        with patch.object(Path,'is_socket',return_value=True):
            prediction = await self.skill.dispatch(dict(boot='boot',op='real-shadow',
                positions=[0]*8,model='xvla',enabled=True))
        self.assertEqual(prediction['target'],[90]*8)
        self.assertIsNone(self.gate.latest())
        self.assertFalse(self.skill.state['active'])

    async def test_lease_and_stop_while_awaiting_pair(self):
        self.skill.socket = 'mock'
        self.skill.state['models'] = ['act']
        self.skill.move = AsyncMock(return_value=self.frame)
        req = dict(boot='boot',op='start',session='dashboard')
        with patch.object(Path,'is_socket',return_value=True):
            with self.assertRaises(ValueError):
                await self.skill.dispatch(req)
            self.gate.claim('dashboard')
            ready = await self.skill.dispatch(req)
            self.assertEqual(ready['tick'],13)
            for changes in (dict(tick=5,id=ready['id']),dict(tick=13,id='old')):
                with self.assertRaises(ValueError):
                    await self.skill.dispatch(dict(boot='boot',op='pair',**changes))
            ControlSession(self.store,self.gate).handle(dict(type='gem_stop',run_id=ready['id']))
            await asyncio.wait_for(self.skill.running,1)
            self.assertEqual(self.skill.state['stage'],'Stopped')
            self.assertFalse(self.gate.status('dashboard')['busy'])

    async def test_moving_scene_rejects_inference(self):
        self.skill.control = ControlSession(self.store,self.gate)
        self.skill.control.handle(dict(type='claim'))
        self.skill.reset = 2
        other = dict(self.frame,ball=dict(self.frame['ball'],p=[.17,.05,.024]))
        with self.assertRaisesRegex(ValueError,'Scene moved'):
            await self.skill.wait_still(asyncio.sleep(1),other)
        self.assertIsNone(self.gate.latest())
