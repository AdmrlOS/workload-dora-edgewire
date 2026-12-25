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

    def motor_setup(self):
        self.sent.clear()
        self.now += .01
        gesture = 'f'*32
        sample = dict(actual=[119.41,-80.33,-78.57,103.11,-45.29,-47.0,19.55], gap_mm=25.6,
                      sampled_ms=12345678890, phase='manual', gesture=gesture, clearance_mm=18,
                      blocked=False, note='', target=[42.]*7, command=[10.]*7,
                      health={i: dict(load=12.2,volts=8.3,temperature=26) for i in range(1,8)})
        mirror = dict(running=True, gesture=gesture, manual=True, power_controls=True,
                      power_action=None, parked=False, release_locked=False, release_all=None,
                      state=sample, note='')
        self.store.gem = dict(active=False, busy=True, scene_camera=True, wrist_camera=False,
                              arm=dict(feedback_ms=12345678901, admiral=True, demo=False, mirror=mirror,
                                       can=dict(present=True,connected=False,units=[]),
                                       sts=dict(present=True,connected=False,units=[])))
        self.store.update('arm/feedback', dict(positions=[.3]*8, tick=36, replayed=False, stop_latched=False,
                                               workspace_limited=False, blocks={'scene':'large'*300}))
        return mirror

    def reassembled(self):
        fragments = [v for v,_ in self.sent if v['type']=='fragment']
        self.assertEqual(len(fragments),fragments[0]['total'])
        return json.loads(b''.join(base64.b64decode(v['data']) for v in fragments))['state']

    def test_motor_pose_survives_lost_fragments_without_refreshing_the_encoder_or_challenge(self):
        mirror = self.motor_setup()
        self.send('hello', motor_ui=True)
        self.assertTrue(all(len(encode(v)) <= MAX_DATAGRAM for v,_ in self.sent))
        checkpoint, packet, first = [v for v,_ in self.sent[:3]]
        self.assertEqual([checkpoint['type'],packet['type'],first['type']], ['session','arm','fragment'])
        self.assertLessEqual(first['total'],7)
        for key in ('boot_id','session_id','session_sequence','healthy','_client'):
            self.assertEqual(packet[key],checkpoint[key])
        self.assertNotIn('freshness_token',packet)
        self.assertTrue(packet['scene_camera'] and packet['busy'])
        self.assertFalse(packet['wrist_camera'] or packet['active'])
        arm = packet['arm']
        self.assertEqual(arm['feedback_ms'],12345678901)
        self.assertEqual(arm['can'],dict(present=True,connected=False))
        self.assertEqual(arm['mirror']['gesture'],mirror['gesture'])
        report = arm['mirror']['state']
        for key in ('actual','gap_mm','phase','gesture','clearance_mm','blocked','sampled_ms'):
            self.assertEqual(report[key],mirror['state'][key])
        self.assertNotIn('health',report)
        compact = self.reassembled()
        self.assertIn('health',compact['gem']['arm']['mirror']['state'])
        self.assertIn('joint_states',compact['topics'])
        self.assertTrue(compact['arm']['simulated'])
        self.assertEqual(len(compact['arm']['joints']),8)
        self.assertIn('geometry',compact['arm'])
        self.assertNotIn('blocks',compact['observations']['arm/feedback'])
        self.assertIn('blocks',self.store.snapshot()['observations']['arm/feedback'])
        self.sent.clear()
        self.store.gem['arm']['feedback_ms'] += 100
        self.now += .1
        self.send('hello', motor_ui=True, arm_feedback=True)
        self.assertEqual([v['type'] for v,_ in self.sent],['session','arm'])
        updated = self.sent[1][0]['arm']
        self.assertGreater(updated['feedback_ms'],arm['feedback_ms'])
        self.assertEqual(updated['mirror']['state']['sampled_ms'],report['sampled_ms'])
        self.assertNotEqual(self.sent[0][0]['freshness_token'],checkpoint['freshness_token'])

    def test_only_acknowledged_motor_viewers_reduce_snapshot_rate(self):
        self.motor_setup()
        for _ in range(2):
            self.send('hello', motor_ui=True)
            self.assertTrue(any(v['type']=='fragment' for v,_ in self.sent))
            self.sent.clear()
            self.now += .1
        self.send('hello', motor_ui=True, arm_feedback=True)
        self.assertEqual([v['type'] for v,_ in self.sent],['session','arm'])
        self.now += .41
        self.sent.clear()
        self.service.send(self.session.state(),self.address)
        self.assertEqual(self.sent[2][0]['type'],'fragment')
        # Old clients still get complete snapshots at the original rate.
        self.sent.clear()
        self.send('hello')
        self.assertIn('blocks',self.reassembled()['observations']['arm/feedback'])
        self.sent.clear()
        self.store.gem['arm'].update(admiral=False,demo=True)
        self.send('hello', motor_ui=True, arm_feedback=True)
        self.assertFalse(any(v['type']=='arm' for v,_ in self.sent))
        self.assertIn('blocks',self.reassembled()['observations']['arm/feedback'])

    def test_release_status_cannot_become_success_by_shortening_an_error(self):
        mirror = self.motor_setup()
        result = dict(ok=False,sts_off=list(range(1,8)),can_idle=True,errors=['Unknown '*200])
        mirror.update(release_locked=True,release_all=result,note='Too long '*128)
        self.send('hello', motor_ui=True)
        packet = self.sent[1][0]
        self.assertEqual(packet['type'],'arm')
        self.assertLessEqual(len(encode(packet)),MAX_DATAGRAM)
        self.assertTrue(packet['arm']['mirror']['release_locked'])
        self.assertIsNone(packet['arm']['mirror']['release_all'])
        self.assertEqual(self.reassembled()['gem']['arm']['mirror']['release_all'],result)
        self.sent.clear()
        mirror['note'] = 'Large diagnostic '*1500
        self.send('hello', motor_ui=True)
        reduced = self.reassembled()
        self.assertTrue(reduced['gem']['arm']['mirror']['release_locked'])
        self.assertIsNone(reduced['gem']['arm']['mirror']['release_all'])
        self.assertIn('geometry',reduced['arm'])
        self.assertEqual(self.store.gem['arm']['mirror']['release_all'],result)
        self.sent.clear()
        mirror.update(running=False, state=None, gesture=None, note='', release_all=dict(result,ok=True,errors=[]))
        self.send('hello', motor_ui=True)
        packet = self.sent[1][0]
        self.assertIsNone(packet['arm']['mirror']['state'])
        self.assertEqual(packet['arm']['mirror']['release_all'],mirror['release_all'])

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
