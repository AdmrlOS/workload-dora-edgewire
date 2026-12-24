"""Full supported release, entirely on in-memory STS and CAN adapters."""
import io
import itertools
import json
import os
import time
import unittest
from unittest.mock import Mock, patch

from dora_arm import mirror
from dora_arm.arm_demo import DemoServos
from dora_arm.serial_port import ArmError
from dora_arm.shoulder import CLOSED_LOOP, IDLE, state_frame


def heartbeat(life, state=IDLE, node=1):
    return node << 5 | 1, bytes([0, 0, 0, 0, state, 128, 0, life])


class Drive:
    def __init__(self):
        self.queue = [heartbeat(1), heartbeat(2)]  # old data from before the request
        self.replies = [heartbeat(3, CLOSED_LOOP), heartbeat(4), heartbeat(5)]
        self.sent = []
        self.closed = False

    def receive(self):
        return self.queue.pop(0) if self.queue else None

    def send(self, frame):
        self.sent.append(frame)
        self.queue.extend(self.replies)

    def close(self):
        self.closed = True


class Wire(DemoServos):
    def __init__(self):
        super().__init__()
        for bank in self.banks.values():
            bank[40] = 1
        self.writes, self.verifications = [], []
        self.lost_ack = self.missing = self.stuck = self.no_readback = None
        self.closed = False

    def exchange(self, request, seconds):
        servo, op, args = request[2], request[4], request[5:-1]
        if servo == self.missing:
            return None
        if op == 3:
            self.writes.append((servo, args))
        elif args == bytes([40, 1]):
            self.verifications.append(servo)
            if servo == self.no_readback:
                return None
        reply = super().exchange(request, seconds)
        if op == 3:
            if servo == self.stuck:
                self.banks[servo][40] = 1
            if servo == self.lost_ack:
                return None
        return reply

    def close(self):
        self.closed = True


class SupportedRelease(unittest.TestCase):
    def setUp(self):
        self.wire, self.drive = Wire(), Drive()
        self.port = self.enterContext(patch.object(mirror, 'ServoPort', return_value=self.wire))
        self.can = self.enterContext(patch.object(mirror, 'CANable', return_value=self.drive))

    def cold(self):
        out = io.StringIO()
        with patch.object(mirror, 'Motors', side_effect=AssertionError('Must not wake or engage')), \
                patch.object(mirror, 'time') as clock:
            clock.monotonic.side_effect = itertools.count(0., .01).__next__
            clock.monotonic_ns.return_value = 1_000_000
            mirror.run('can', 'sts', out=out, release=True)
        frame = json.loads(out.getvalue())
        self.assertEqual(frame['state']['phase'], 'released' if frame['release_all']['ok'] else 'release_incomplete')
        return frame['release_all']

    def test_all_seven_registers_read_off_and_only_an_idle_frame_is_sent(self):
        self.wire.lost_ack = 3
        result = self.cold()
        self.assertEqual(result, dict(ok=True, sts_off=list(range(1, 8)), can_idle=True, errors=[]))
        self.assertCountEqual(self.wire.verifications, mirror.ALL)
        self.assertCountEqual(self.wire.writes, [(i, bytes([40, 0])) for i in mirror.ALL])
        self.assertEqual(self.drive.sent, [state_frame(1, IDLE)])
        self.assertTrue(self.drive.closed and self.wire.closed)

    def test_after_park_only_the_elbow_is_still_on(self):
        for i, bank in self.wire.banks.items():
            bank[40] = int(i == mirror.ELBOW)
        self.assertTrue(self.cold()['ok'])
        self.assertEqual(self.wire.writes, [(mirror.ELBOW, bytes([40, 0]))])
        self.assertCountEqual(self.wire.verifications, mirror.ALL)

    def test_partial_result_distinguishes_bad_identity_no_reply_no_readback_and_stuck_torque(self):
        self.wire.banks[1][5] = 2
        self.wire.missing, self.wire.no_readback, self.wire.stuck = 3, 4, 7
        result = self.cold()
        self.assertFalse(result['ok'])
        self.assertEqual(result['sts_off'], [2, 5, 6])
        self.assertTrue(result['can_idle'])
        self.assertEqual(len(result['errors']), 4)
        self.assertNotIn(1, [i for i, _ in self.wire.writes])
        self.assertEqual(self.wire.banks[7][40], 1)

    def test_stale_idle_or_bad_heartbeats_do_not_confirm_the_shoulder(self):
        for replies in ([], [heartbeat(3)], [heartbeat(3), heartbeat(3)], [heartbeat(4), heartbeat(5, CLOSED_LOOP)],
                        [heartbeat(6, node=2), heartbeat(7, node=2)], [(33, bytes(3))]):
            with self.subTest(replies=replies):
                self.drive.queue = [heartbeat(1), heartbeat(2)]
                self.drive.replies = replies
                result = self.cold()
                self.assertFalse(result['ok'])
                self.assertFalse(result['can_idle'])
                self.assertCountEqual(result['sts_off'], mirror.ALL)
                self.assertIn('J1', result['errors'][0])

    def test_one_missing_bus_does_not_fabricate_an_all_off_confirmation(self):
        self.can.side_effect = ArmError('No CAN adapter.')
        result = self.cold()
        self.assertFalse(result['ok'] or result['can_idle'])
        self.assertCountEqual(result['sts_off'], mirror.ALL)
        self.can.side_effect = None
        self.port.side_effect = ArmError('No servo adapter.')
        result = self.cold()
        self.assertTrue(result['can_idle'])
        self.assertFalse(result['ok'] or result['sts_off'])

    def hot(self, *messages, holding=True, fail=False):
        motors = mirror.DemoMotors()
        motors.send = Mock(wraps=motors.send)
        motors.freeze = Mock()
        motors.release_all = Mock(wraps=motors.release_all,
                                  side_effect=ArmError('Adapter interrupted.') if fail else None)
        read, write = os.pipe()
        with os.fdopen(write, 'w') as tx:
            for message in (*messages, dict(do='release_all')):
                tx.write(json.dumps(message)+'\n')
        out = io.StringIO()
        with os.fdopen(read, 'rb') as rx, patch.object(mirror, 'DemoMotors', return_value=motors):
            mirror.run('demo', 'demo', source=rx.fileno(), out=out, holding=holding)
        frames = [json.loads(line) for line in out.getvalue().splitlines()]
        return motors, frames

    def test_hot_release_is_terminal_even_on_failure_and_never_freezes_or_reengages(self):
        for fail in (False, True):
            motors, frames = self.hot(fail=fail)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0]['release_all']['ok'], not fail)
            self.assertEqual(frames[0]['state']['phase'], 'release_incomplete' if fail else 'released')
            motors.release_all.assert_called_once()
            motors.send.assert_not_called()
            motors.freeze.assert_not_called()

    def test_no_hot_release_during_joining_parking_or_a_live_gesture(self):
        for messages, holding in (([], False), ([dict(do='park')], True),
                                  ([dict(do='begin_manual', gesture='g', until=time.monotonic()+1.)], True)):
            motors, frames = self.hot(*messages, holding=holding)
            self.assertFalse(frames[0]['release_all']['ok'])
            motors.release_all.assert_not_called()
            self.assertTrue(motors.powered)
