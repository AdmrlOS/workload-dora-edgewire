import os
import sys
import asyncio
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient,TestServer
from dora_arm.telemetry import Store,TOPICS
from dora_arm.control import ControlGate
from dora_arm.web import create_app


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store=Store('boot','revision');self.gate=ControlGate()
        for topic in TOPICS:self.store.update(topic,{})
        self.signal=asyncio.Event();self.wakeups=0
        def wake():self.wakeups+=1
        self.client=TestClient(TestServer(create_app(self.store,self.gate,Path(__file__).resolve().parents[1]/'www',on_command=wake,feedback_signal=self.signal)))
        await self.client.start_server()
        self.origin=str(self.client.make_url('/')).rstrip('/')

    async def asyncTearDown(self): await self.client.close()

    async def test_viewer_assets_served_by_local_workload(self):
        for asset, types in [('dora-logo.svg', ('image/svg+xml',)),
                             ('teleop.js', ('text/javascript', 'application/javascript')),
                             ('arm-encoders.js', ('text/javascript', 'application/javascript'))]:
            response = await self.client.get('/' + asset)
            self.assertEqual(response.status, 200)
            self.assertIn(response.content_type, types)
            self.assertEqual(await response.read(), (Path(__file__).resolve().parents[1] / 'www' / asset).read_bytes())

    async def test_websocket_rejects_an_unrelated_browser_origin(self):
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/ws',headers={'Origin':'https://unrelated.example'})

    async def test_local_route_does_not_claim_edgewire(self):
        response=await self.client.get('/viewer/transport')
        value=await response.json()
        self.assertEqual(value['mode'],'local')
        self.assertFalse(value['authenticated'])

    async def test_demo_motor_probe_requires_its_live_websocket_without_a_udp_peer(self):
        with patch.dict(os.environ, GEM_ARM_DEMO='1'), patch('dora_arm.web.from_agent',return_value=False):
            app = create_app(Store('boot','test'),ControlGate())
            async with TestClient(TestServer(app)) as client:
                headers = {'Origin': str(client.make_url('/')).rstrip('/')}
                ws = await client.ws_connect('/ws', headers=headers)
                frame = await ws.receive_json()
                request = dict(op='arm',boot='boot',action='probe',session=frame['session_id'])
                self.assertEqual((await client.post('/api/gem',json=request,headers=headers)).status,200)
                stale = dict(request,action='manual',freshness_token='invalid')
                rejected = await client.post('/api/gem',json=stale,headers=headers)
                self.assertIn('Reconnect', (await rejected.json())['error'])
                await ws.close()
                self.assertEqual((await client.post('/api/gem',json=request,headers=headers)).status,400)

    async def test_claim_and_validated_command_enter_dora_handoff(self):
        ws=await self.client.ws_connect('/ws',headers={'Origin':self.origin})
        frame=await ws.receive_json()
        await ws.send_json({'type':'claim'})
        while (await ws.receive_json())['type']!='claimed':pass
        await ws.send_json(dict(type='target',sequence=1,positions=[.7,.2,0,.9,0,.3,0,.04],enabled=True,
            freshness_token=frame['freshness_token']))
        while (response:=await ws.receive_json())['type']!='accepted':pass
        self.assertTrue(self.gate.latest()['enabled'])
        self.assertGreater(self.wakeups,0)
        await ws.close()

    async def test_device_echo_does_not_require_control_or_a_dora_tick(self):
        ws=await self.client.ws_connect('/ws',headers={'Origin':self.origin})
        await ws.receive_json()
        await ws.send_json(dict(type='ping',nonce=7))
        while (frame:=await ws.receive_json())['type']!='pong':pass
        self.assertEqual(frame['nonce'],7)
        self.assertIsNone(self.gate.latest())
        await ws.close()

    async def test_feedback_notification_returns_latest_driver_state(self):
        ws=await self.client.ws_connect('/ws',headers={'Origin':self.origin})
        await ws.receive_json()
        self.store.update('arm/feedback',{'applied_sequence':9,'positions':[.2]*8})
        self.signal.set()
        while (frame:=await ws.receive_json())['type']!='feedback':pass
        self.assertEqual(frame['feedback']['applied_sequence'],9)
        self.assertEqual(frame['feedback']['positions'],[.2]*8)
        await ws.close()
