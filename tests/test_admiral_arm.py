"""Authorization over the private reliable and realtime services. No hardware."""
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from dora_arm.control import ControlGate
from dora_arm.datagram import DatagramService, encode
from dora_arm.gem import Skill
from dora_arm.telemetry import Store
from dora_arm.web import create_app


class AdmiralMotorAccess(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1.
        self.clock = lambda: self.now
        self.store = Store('boot','test',self.clock)
        self.gate = ControlGate(self.clock)
        self.service = DatagramService(self.store,self.gate,clock=self.clock)
        self.service.connection_made(Mock())
        self.address = ('127.0.0.1',30001)
        self.service.datagram_received(encode(dict(type='hello',_client='a'*32,_packet=1)),self.address)
        self.session = self.service.peers[self.address]['session']
        self.data = dict(op='arm', boot='boot', action='unlock', session=self.session.id,
                         client='a'*32, freshness_token=self.session.challenges[-1][0])
        self.skill = self.make()
        self.bus = self.skill.arm.buses['sts']
        self.bus.command = AsyncMock()

    def make(self, enabled='1', realtime=True):
        with patch.dict(os.environ,GEM_ARM_ADMIRAL=enabled,GEM_ARM_DEMO='',GEM_ARM_TOKEN_FILE='/nonexistent'):
            return Skill(self.store,self.gate,None,None,
                         motor_viewer=self.service.motor_viewer if realtime else None)

    async def test_setup_requires_explicit_opt_in_and_realtime(self):
        self.assertTrue(self.skill.state['arm']['admiral'])
        for skill in (self.make(''),self.make(realtime=False)):
            self.assertIsNone(skill.state['arm'])
            with self.assertRaisesRegex(ValueError,'not enabled'):
                await skill.dispatch(self.data,from_agent=True)

    async def test_motor_panel_needs_live_matching_peers(self):
        ok = await self.skill.dispatch(self.data,from_agent=True)
        self.assertEqual(ok,dict(ok=True))
        self.bus.command.assert_not_awaited()
        for invalid in [dict(client='b'*32),dict(session='other'),dict(session=None)]:
            with self.assertRaisesRegex(ValueError,'Reconnect'):
                await self.skill.dispatch({**self.data,**invalid},from_agent=True)
        with self.assertRaisesRegex(ValueError,'Reconnect'):
            await self.skill.dispatch(dict(self.data,via_admiral=True,from_agent=True))
        self.now += 2
        with self.assertRaisesRegex(ValueError,'Reconnect'):
            await self.skill.dispatch(self.data,from_agent=True)

    async def test_challenge_required_again_for_every_operation(self):
        await self.skill.dispatch(self.data,from_agent=True)
        request = dict(self.data,action='read_counts',bus='can',id=1)
        can = self.skill.arm.buses['can']
        can.command = AsyncMock()
        await self.skill.dispatch(request,from_agent=True)
        can.command.assert_awaited_once()
        for invalid in [dict(freshness_token=None),dict(freshness_token='other'),dict(client='b'*32)]:
            with self.assertRaisesRegex(ValueError,'Reconnect'):
                await self.skill.dispatch({**request,**invalid},from_agent=True)
        self.now += .46
        with self.assertRaisesRegex(ValueError,'Reconnect'):
            await self.skill.dispatch(request,from_agent=True)
        can.command.assert_awaited_once()
        self.session.state()
        self.service.drop(self.address)
        self.assertFalse(self.service.motor_viewer(self.data))

    async def test_raw_network_and_forwarded_headers_cannot_assert_access(self):
        req = Mock()
        req.host = 'gem'
        req.headers = {'Origin':'http://gem','X-Forwarded-For':'127.0.0.1'}
        req.content_type = 'application/json'
        req.clone.return_value.json = AsyncMock(return_value=self.data)
        for peer, local, ok in (('127.0.0.1','127.0.0.1',True),('10.0.0.4','127.0.0.1',False),
                                ('127.0.0.1','10.0.0.3',False)):
            req.transport.get_extra_info.side_effect = dict(peername=(peer,31000),sockname=(local,8080)).get
            result = await self.skill.handle(req)
            self.assertEqual(json.loads(result.body).get('ok',False),ok)
        self.service.peers[('10.0.0.4',31000)] = self.service.peers.pop(self.address)
        self.assertFalse(self.service.motor_viewer(self.data))

    async def test_non_admiral_browser_cannot_bypass_static_secret(self):
        with patch('dora_arm.arm.read_token',return_value='t'*48):
            skill = self.make('')
        with self.assertRaisesRegex(ValueError,'access token'):
            await skill.dispatch(self.data,from_agent=True)
        with patch('dora_arm.arm.read_token',return_value='t'*48):
            skill = self.make()
        with self.assertRaisesRegex(ValueError,'Reconnect'):
            await skill.dispatch(self.data)
        self.assertTrue((await skill.dispatch(self.data,from_agent=True))['ok'])
        self.assertTrue((await skill.dispatch(dict(self.data, token='t'*48)))['ok'])

    async def test_a_dashboard_through_the_admiral_proxy_controls_the_motors(self):
        headers = {'Host':'arm.proxy.example','Origin':'https://arm.proxy.example'}
        for loopback in (True,False):
            store, gate = Store('boot','test'), ControlGate()
            env = dict(GEM_ARM_ADMIRAL='1',GEM_ARM_DEMO='',GEM_ARM_TOKEN_FILE='/nonexistent')
            with patch.dict(os.environ,env):
                app = create_app(store,gate,motor_viewer=DatagramService(store,gate).motor_viewer)
            with patch('dora_arm.web.from_agent',return_value=loopback):
                async with TestClient(TestServer(app)) as client:
                    ws = await client.ws_connect('/ws',headers=headers)
                    frame = await ws.receive_json()

                    async def send(**changes):
                        data = dict(op='arm',boot='boot',action='unlock',client='c'*32,session=frame['session_id'])
                        reply = await client.post('/api/gem',json={**data,**changes},headers=headers)
                        return (await reply.json()).get('error','ok')

                    if not loopback:
                        self.assertIn('Reconnect',await send())
                        continue
                    self.assertEqual(await send(),'ok')
                    self.assertIn('Reconnect',await send(session='other'))
                    # A command passes the access check only with a live challenge.
                    self.assertIn('Reconnect',await send(action='nonsense'))
                    frame = await ws.receive_json()
                    self.assertNotIn('Reconnect',await send(action='nonsense',freshness_token=frame['freshness_token']))
                    await ws.close()
                    self.assertIn('Reconnect',await send())
