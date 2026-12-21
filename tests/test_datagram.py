import asyncio
import base64
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dora_arm.datagram import DatagramService, MAX_DATAGRAM, encode
from dora_arm.telemetry import Store, TOPICS
from dora_arm.control import ControlGate

class DatagramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now=1.;self.clock=lambda:self.now
        self.store=Store('boot','test',self.clock);self.gate=ControlGate(self.clock)
        for topic in TOPICS:self.store.update(topic,{})
        self.service=DatagramService(self.store,self.gate,clock=self.clock)
        self.sent=[]
        class Transport:
            sendto=lambda _,data,addr:self.sent.append((json.loads(data),addr))
            close=lambda _:None
        self.service.connection_made(Transport());self.address=('127.0.0.1',30000);self.number=0
        self.send('hello');self.session=self.service.peers[self.address]['session']
        self.token=self.session.challenges[-1][0]
    def send(self,kind,**values):
        self.number+=1
        data=dict(type=kind,_client='a'*32,_packet=self.number,**values)
        if hasattr(self,'session'):data['session_id']=self.session.id
        self.service.datagram_received(encode(data),self.address)
        return data
    def target(self,**values):
        return self.send('target',sequence=values.pop('sequence',1),positions=[.7,.2,0,.9,0,.3,0,.04],enabled=True,freshness_token=self.token,**values)
    def test_old_packet_cannot_replay_a_movement_after_release(self):
        self.send('claim');packet=self.target();self.assertTrue(self.gate.latest()['enabled'])
        self.send('release');self.service.datagram_received(encode(packet),self.address)
        self.assertFalse(self.gate.latest()['enabled'])
    def test_freshness_and_peer_binding_are_checked(self):
        self.send('claim');self.now+=.46;self.target()
        self.assertIsNone(self.gate.latest())
        self.assertEqual(self.sent[-1][0]['type'],'error')
        self.send('target',sequence=2,positions=[0]*8,_unexpected=True)
        self.assertIsNone(self.gate.latest())
        self.service.datagram_received(encode(dict(type='claim',_client='b'*32,_packet=100,session_id=self.session.id)),self.address)
        self.assertEqual(self.service.peers[self.address]['number'],self.number)
    def test_lost_disconnect_expires_peer_and_disables_motion(self):
        self.send('claim');self.target();self.now+=2.1;self.service.expire()
        self.assertFalse(self.gate.latest()['enabled']);self.assertEqual(len(self.service.peers),0)
    def test_fragmented_snapshot_is_bounded_and_round_trips(self):
        fragments=[v for v,_ in self.sent if v['type']=='fragment']
        self.assertGreater(len(fragments),1)
        self.assertTrue(all(len(encode(v))<=MAX_DATAGRAM for v in fragments))
        state=json.loads(b''.join(base64.b64decode(v['data']) for v in sorted(fragments,key=lambda v:v['part'])))
        self.assertEqual(state['state']['boot_id'],'boot');self.assertEqual(state['session_id'],self.session.id)

    def test_control_freshness_survives_loss_of_all_snapshot_fragments(self):
        checkpoints=[v for v,_ in self.sent if v['type']=='session']
        self.assertEqual(len(checkpoints),1)
        self.assertLess(len(encode(checkpoints[0])),MAX_DATAGRAM)
        self.send('claim')
        claim_serial=self.sent[-1][0]['session_sequence']
        self.now+=.2
        self.service.send(self.session.state(),self.address)
        checkpoint=[v for v,_ in self.sent if v['type']=='session'][-1]
        self.assertGreater(checkpoint['session_sequence'],claim_serial)
        self.assertTrue(checkpoint['operator']['owned'])
        # Discard every graph fragment; only the compact challenge reaches the client.
        self.token=checkpoint['freshness_token'];self.target()
        self.assertTrue(self.gate.latest()['enabled'])
        self.assertEqual(self.sent[-1][0]['type'],'accepted')
        self.now+=.46
        for topic in TOPICS:self.store.update(topic,{})
        self.target(sequence=2)
        self.assertEqual(self.sent[-1][0]['type'],'error')
        self.assertIn('stale',self.sent[-1][0]['message'])
    def test_echo_needs_no_dora_tick_and_malformed_packets_do_not_claim(self):
        self.send('ping',nonce=42);self.assertEqual(self.sent[-1][0]['nonce'],42)
        for data in (b'x'*1001,b'[]',b'null',b'\xff',b'{'):
            self.service.datagram_received(data,('127.0.0.1',30001))
        self.assertEqual(len(self.service.peers),1);self.assertIsNone(self.gate.latest())
    async def test_fast_feedback_fits_one_datagram(self):
        self.store.update('arm/feedback',dict(positions=[.123456789]*8,velocities=[.123456789]*8,tool=[.123456789]*3,
            session_id=self.session.id,applied_sequence=9007199254740000,tick=1000000000,source_tick=1000000000,replayed=False,mode='feedback_timeout',
            stop_latched=False,workspace_limited=False,ball=dict(p=[.123456789]*3,r=.024,held=False,placed=False,reset=9007199254740000,randomized=False),pipeline=dict(bridge_to_controller_ms=1.123456789,
            controller_to_driver_ms=2.123456789,device_processing_ms=3.246913578)))
        signal=asyncio.Event();task=asyncio.create_task(self.service.publish_feedback(signal));signal.set()
        await asyncio.sleep(0);task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(self.sent[-1][0]['type'],'feedback')
        self.assertLessEqual(len(encode(self.sent[-1][0])),MAX_DATAGRAM)
