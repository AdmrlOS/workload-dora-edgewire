import secrets
import unittest

from dora_arm.control import ControlGate
from dora_arm.recording import CaptureControls
from dora_arm.session import ControlSession
from dora_arm.telemetry import Store


class RecordingControlsTest(unittest.TestCase):
    def setUp(self):
        self.clock = 1.0
        clock = lambda: self.clock
        self.controls = CaptureControls()
        self.controls.observe(dict(mode='idle', samples=30))
        self.session = ControlSession(Store('boot', 'test', clock), ControlGate(clock), clock=clock,
                                      captures=self.controls)
        self.freshness = self.session.state()['freshness_token']

    def send(self, action, request_id):
        return self.session.handle(dict(type='recording', action=action, request_id=request_id,
                                        freshness_token=self.freshness))

    def test_duplicate_and_out_of_order_control(self):
        first, second = secrets.token_hex(8), secrets.token_hex(8)
        self.assertEqual(self.send('replay', first)['type'], 'recording_ack')
        self.controls.requests.get_nowait()
        self.assertTrue(self.controls.blocks_motion)
        self.assertEqual(self.send('replay', first)['type'], 'recording_ack')
        self.assertTrue(self.controls.requests.empty())
        self.assertEqual(self.send('record', first)['type'], 'error')
        self.controls.observe(dict(mode='replaying', samples=30, request_id=first))
        self.assertEqual(self.send('stop', second)['type'], 'recording_ack')
        self.controls.requests.get_nowait()
        self.controls.observe(dict(mode='idle', samples=30, request_id=second))
        self.assertFalse(self.controls.blocks_motion)
        self.assertEqual(self.send('replay', first)['type'], 'recording_ack')
        self.assertTrue(self.controls.requests.empty())

    def test_reconnected_viewer_can_stop_but_stale_request_fails(self):
        self.controls.observe(dict(mode='replaying', samples=30))
        self.clock += 1
        request = secrets.token_hex(8)
        self.assertEqual(self.send('stop', request)['request_id'], request)
        self.assertTrue(self.controls.requests.empty())
        self.freshness = self.session.state()['freshness_token']
        self.assertEqual(self.send('stop', request)['type'], 'recording_ack')
        self.assertEqual(self.controls.requests.get_nowait()['capture'], 'stop')
