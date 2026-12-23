"""Physical motor control, against simulated motors and pseudo-terminals. No adapter is opened."""
import asyncio
import math
import os
from pathlib import Path
import pty
import struct
import tempfile
import threading
import time
import tty
import unittest
from unittest.mock import AsyncMock, patch

from dora_arm import arm, serial_port, shoulder
from dora_arm.arm_demo import DemoDrive, DemoServos
from dora_arm.control import ControlGate
from dora_arm.serial_port import ArmError
from dora_arm.servo_bus import ServoBus, ServoPort, packet
from dora_arm.session import ControlSession
from dora_arm.shoulder import CANable, Shoulder
from dora_arm.telemetry import Store

yes = lambda: True
MOVE = dict(target=2100, speed=30, acceleration=20)


class Recorder(DemoServos):
    """Remember every request. Optionally lose the reply to a write."""
    def __init__(self):
        super().__init__()
        self.sent, self.deaf = [], False

    def exchange(self, request, seconds):
        self.sent.append(request)
        reply = super().exchange(request, seconds)
        return None if self.deaf and request[4] == 3 else reply

    writes = property(lambda self: [r for r in self.sent if r[4] == 3])


class ServoTests(unittest.TestCase):
    def setUp(self):
        self.wire = Recorder()
        self.bus = ServoBus(self.wire)
        self.bus.scan()

    def test_scan_only_reads_and_names_the_joints(self):
        self.assertEqual(self.wire.writes, [])
        self.assertEqual([(u['id'], u['model'], u['name']) for u in self.bus.snapshot()['units']],
                         [(1, 'STS3095', 'Shoulder'), (2, 'STS3095', 'Forearm'), (3, 'STS3250', 'Forearm rotation')])

    def test_move_confirms_the_goal_and_release_confirms_torque_off(self):
        self.assertIsNone(self.bus.command('move', 1, MOVE, yes))
        unit = self.bus.units[1]
        self.assertEqual((unit.position, unit.torque), (2100, 1))
        self.assertIsNone(self.bus.command('release', 1, {}, yes))
        self.assertEqual(self.bus.units[1].torque, 0)

    def test_refused_commands_send_no_write(self):
        cases = [(1, dict(MOVE, target=4096)), (1, dict(MOVE, target=True)), (1, dict(MOVE, target=2100.)),
                 (1, dict(MOVE, speed=0)), (1, dict(MOVE, speed=211)), (1, dict(MOVE, acceleration=255)), (9, MOVE),
                 (True, MOVE), (1., MOVE), ([1], MOVE)]
        for servo, data in cases:
            with self.subTest(data=data):
                self.assertTrue(self.bus.command('move', servo, data, yes))
        self.assertEqual(self.bus.command('move', 1, MOVE, lambda: False), 'Command expired.')
        # The current position as a target must not switch torque on.
        self.assertIsNone(self.bus.command('move', 1, dict(MOVE, target=1964), yes))
        self.assertEqual(self.wire.writes, [])

    def test_follow_rechecks_torque_and_lead_at_the_servo(self):
        for torque, target, reason in [(True, 1980, 'torque'), (False, 2000, 'step')]:
            request = dict(MOVE, target=target, follow=dict(torque=torque, step=34))
            with self.assertRaisesRegex(ArmError, reason):
                self.bus.command('move', 1, request, yes)
        self.assertEqual(self.wire.writes, [])

    def test_a_lost_acknowledgement_ends_the_session_without_a_retry(self):
        self.wire.deaf = True
        with self.assertRaisesRegex(ArmError, 'may have run'):
            self.bus.command('move', 1, MOVE, yes)
        self.assertEqual(len(self.wire.writes), 1)

    def test_faults_and_changed_settings_block_motion(self):
        self.wire.banks[1][63] = 60
        self.bus.poll()
        self.assertIn('temperature', self.bus.command('move', 1, MOVE, yes))
        self.wire.banks[2][11] = 1
        with self.assertRaisesRegex(ArmError, 'configuration changed'):
            self.bus.poll()
        self.assertEqual(self.wire.writes, [])


class ShoulderTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        clock = lambda: self.now
        self.drive = DemoDrive(clock)
        self.sent = []
        send = self.drive.send
        self.drive.send = lambda frame: (self.sent.append(frame), send(frame))
        self.joint = Shoulder(self.drive, clock, lambda seconds: None)
        self.run_for(.3)

    def run_for(self, seconds):
        for _ in range(round(seconds/.03)):
            self.now += .03
            self.joint.poll()

    def hold(self):
        self.assertIsNone(self.joint.command('hold', 0, dict(speed=15, acceleration=60), yes))
        self.run_for(.2)
        self.assertTrue(self.joint.active)

    def test_hold_move_idle(self):
        self.assertEqual(self.sent, [])
        self.hold()
        # Limits and mode are set, and the goal is the current pose, before torque.
        self.assertEqual([frame[0] & 31 for frame in self.sent], [0x11, 0x12, 0x0B, 0x0C, 0x07])
        self.assertEqual(struct.unpack('<f', self.sent[3][1][:4])[0], 1.25)
        self.assertIsNone(self.joint.command('move', 0, dict(target=150, speed=15, acceleration=60), yes))
        self.run_for(3)
        self.assertEqual(self.joint.snapshot()['units'][0]['position'], 150)
        self.assertIsNone(self.joint.command('idle', 0, {}, yes))
        self.run_for(.2)
        self.assertFalse(self.joint.active)
        self.assertTrue(self.joint.can_hold)

    def test_refused_commands_send_nothing(self):
        limits = dict(speed=15, acceleration=60)
        self.assertTrue(self.joint.command('move', 0, dict(limits, target=10), yes))
        self.assertTrue(self.joint.command('hold', 0, dict(limits, speed=721), yes))
        self.assertTrue(self.joint.command('hold', 1, limits, yes))
        self.assertEqual(self.joint.command('hold', 0, limits, lambda: False), 'Command expired.')
        self.assertEqual(self.sent, [])
        self.hold()
        count = len(self.sent)
        self.assertTrue(self.joint.command('move', 0, dict(limits, target=1801), yes))
        self.assertEqual(len(self.sent), count)

    def test_fault_silence_or_stall_ends_control(self):
        for failure in ('fault', 'silence', 'stall'):
            with self.subTest(failure=failure):
                self.setUp()
                self.hold()
                if failure == 'fault':
                    self.drive.fault = 1
                elif failure == 'silence':
                    self.drive.paused = True
                else:
                    self.now += .3
                self.run_for(.03 if failure == 'stall' else .3)
                count = len(self.sent)
                self.assertFalse(self.joint.active)
                self.assertTrue(self.joint.command('move', 0, dict(target=10, speed=15, acceleration=60), yes))
                self.assertEqual(len(self.sent), count)

    def test_control_does_not_resume_when_a_brief_fault_clears(self):
        self.hold()
        self.drive.fault = 1
        self.run_for(.06)
        self.drive.fault = 0
        self.run_for(.3)
        self.assertTrue(self.joint.fresh)
        self.assertFalse(self.joint.active)

    def test_malformed_feedback_never_counts_as_fresh(self):
        feedback = shoulder.Feedback(0)
        for code, data in [(1, bytes(8)), (1, bytes(7)), (9, struct.pack('<ff', float('nan'), 0)),
                           (9, struct.pack('<ff', 2e6, 0)), (0x17, struct.pack('<ff', -1, 0))]:
            self.assertFalse(feedback.ingest(code, data, 1.))
        self.assertFalse(feedback.fresh(1.))


class SerialTests(unittest.TestCase):
    def setUp(self):
        self.master, slave = pty.openpty()
        tty.setraw(slave)
        self.path = os.ttyname(slave)
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, slave)

    def answer(self, replies):
        """Answer each request read from the terminal with the next bytes."""
        self.requests = []

        def serve():
            for reply in replies:
                self.requests.append(os.read(self.master, 256))
                os.write(self.master, reply)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)

    def test_servo_reply_is_found_behind_an_echo_and_a_corrupt_header(self):
        request, reply = packet(1, 2, [3, 2]), packet(1, 0, [9, 10])
        self.answer([request+b'\xff\xff\x01\xf0'+reply])
        port = ServoPort(self.path, 115_200)
        self.addCleanup(port.close)
        self.assertEqual(port.exchange(request, 1), reply)
        self.assertIsNone(port.exchange(request, .02))

    def test_can_adapter_joins_the_bus_only_with_the_known_firmware(self):
        self.answer([b'\r\r'+shoulder.VERSIONS[1]+b'\r'])
        link = CANable(self.path, 500_000)
        self.assertEqual(self.requests, [b'C\rS6\rM0\rA0\rV\r'])
        self.assertEqual(os.read(self.master, 64), b'O\r')
        link.send(shoulder.state_frame(0, shoulder.IDLE))
        self.assertEqual(os.read(self.master, 64), b't00780100000000000000\r')
        os.write(self.master, b't00180000000001\rT0000000180\rt0098'+bytes(8).hex().encode()+b'\r')
        self.assertEqual(link.receive(), (9, bytes(8)))
        link.close()

    def test_can_adapter_with_other_firmware_never_joins_the_bus(self):
        self.answer([b'other firmware\r'])
        with self.assertRaisesRegex(ArmError, 'firmware'):
            CANable(self.path, 500_000)
        os.set_blocking(self.master, False)
        with self.assertRaises(OSError):
            os.read(self.master, 64)

    def test_only_the_expected_usb_adapters_are_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            for tty_name, vendor, product, name in [
                    ('ttyACM0', '1a86', '55d3', 'USB Single Serial'), ('ttyACM1', '16d0', '117e', 'CANable2 b158aa7 github'),
                    ('ttyACM2', '16d0', '117e', 'CANable2 other'), ('ttyUSB0', '10c4', 'ea60', 'CP2102')]:
                usb = Path(tmp, 'devices', tty_name)
                (usb/'if0').mkdir(parents=True)
                for key, value in dict(idVendor=vendor, idProduct=product, product=name).items():
                    (usb/key).write_text(value+'\n')
                node = Path(tmp, 'class', tty_name)
                node.mkdir(parents=True)
                (node/'device').symlink_to(usb/'if0')
            self.assertEqual(serial_port.find('sts', Path(tmp, 'class')), ['/dev/ttyACM0'])
            self.assertEqual(serial_port.find('can', Path(tmp, 'class')), ['/dev/ttyACM1'])


class BusSnapshotTests(unittest.TestCase):
    def test_stale_worker_and_recovery(self):
        for name in ('sts', 'can'):
            with self.subTest(bus=name), patch.object(arm.time, 'monotonic', return_value=10):
                bus = arm.Bus(name, False)
                self.assertFalse(bus.snapshot().get('stale'))
                bus.state.update(connected=True, units=[dict(id=1)])
                self.assertTrue(bus.snapshot()['stale'])
                for stamp in (10-arm.FEEDBACK_SECONDS, 11, math.nan):
                    bus.updated = stamp
                    self.assertTrue(bus.snapshot()['stale'])
                    self.assertNotIn('stale', bus.state)
                    with self.assertRaisesRegex(ValueError, 'expired'):
                        bus.require_fresh()
                bus.updated = 10
                self.assertFalse(bus.snapshot().get('stale'))
                bus.require_fresh()


class FollowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        servos = ServoBus(DemoServos())
        servos.scan()
        self.bus = arm.Bus('sts', True)
        self.bus.updated = time.monotonic()
        self.bus.state = dict(servos.snapshot(), connected=True, present=True)
        self.bus.command = AsyncMock()
        self.units = self.bus.state['units']
        self.pose = [0.]*8

    def follow(self, travel=5):
        return arm.Follower({'sts': self.bus}, lambda: dict(positions=self.pose), yes, travel, [])

    def test_twist_uses_upper_arm_on_hardware_and_forearm_in_demo(self):
        for unit in self.units:
            unit['limits'] = dict(ready=True, negative=1000, positive=3000)
        for demo, joint, unused in ((False, 2, 4), (True, 4, 2)):
            with self.subTest(demo=demo):
                self.bus.demo = demo
                self.pose[:] = [0.]*8
                following = self.follow()
                at = self.units[2]['position']
                self.pose[unused] = .2
                self.assertEqual(following.goals()['sts:3'], at)
                self.pose[joint] = .2
                self.assertGreater(following.goals()['sts:3'], at)
                self.bus.command.assert_not_awaited()

    def test_only_settled_motors_can_start_and_the_origin_is_measured(self):
        first = self.units[0]
        first['target'] = first['position']+6
        with self.assertRaisesRegex(ValueError, 'settle'):
            self.follow()
        first.update(target=first['position']+5, moving=True)
        with self.assertRaisesRegex(ValueError, 'settle'):
            self.follow()
        first['moving'] = False
        following = self.follow()
        self.assertEqual(following.motors['sts:1']['start'], first['position'])

    def test_jump_cannot_leave_a_long_goal_or_exceed_selected_travel(self):
        following = self.follow()
        at = self.units[0]['position']
        self.pose[1] = .5
        goal = following.goals()['sts:1']
        self.assertEqual(goal-at, 34)
        following.motors['sts:1']['sent'] = goal
        self.assertEqual(following.goals()['sts:1'], goal, 'A stalled servo cannot accumulate travel')
        self.units[0]['position'] = goal
        self.assertEqual(following.goals()['sts:1']-at, 56, 'Round 5° inward')

    async def test_preflight_includes_later_motors_and_bad_simulator_data(self):
        for reason in ('torque', 'feedback expired', 'finite', 'fault'):
            with self.subTest(reason=reason):
                self.setUp()
                self.units[2]['torque'] = True
                following = self.follow()
                self.pose[1] = .5
                if reason == 'torque':
                    self.units[2]['torque'] = False
                elif reason == 'feedback expired':
                    self.bus.updated -= 1
                elif reason == 'finite':
                    self.pose[3] = float('nan')
                else:
                    self.units[2]['issue'] = 'fault'
                self.assertIn(reason, await following.run())
                self.bus.command.assert_not_awaited()

    async def test_halt_mid_tick_does_not_send_to_the_remaining_motors(self):
        following = self.follow(90)
        self.pose[1] = self.pose[3] = self.pose[4] = .5
        self.bus.command.side_effect = lambda *a, **kw: setattr(following, 'stopping', True)
        self.assertIn('stopped', await following.run())
        self.bus.command.assert_awaited_once()
        self.assertEqual(self.bus.command.await_args.args[0]['target'], self.units[0]['position']+34)


class AccessTests(unittest.IsolatedAsyncioTestCase):
    CLIENT = 'a'*32
    viewer = 'v'
    pose = [0.]*8

    def make(self, **env):
        env = dict(dict(GEM_ARM_DEMO='', GEM_ARM_TOKEN_FILE='/nonexistent'), **env)
        with patch.dict(os.environ, env):
            return arm.Arm({}, lambda: dict(positions=self.pose), lambda session: session == self.viewer)

    async def ask(self, control, action, bus=None, client=CLIENT, **fields):
        return await control.dispatch(dict(op='arm', action=action, bus=bus, client=client, **fields))

    async def test_off_without_a_token_and_locked_with_one(self):
        control = self.make()
        self.assertIsNone(control.state['arm'])
        with self.assertRaisesRegex(ValueError, 'not enabled'):
            await self.ask(control, 'connect', 'sts')
        with tempfile.NamedTemporaryFile('w') as file:
            for text, enabled in [('short', False), ('x'*32, True)]:
                Path(file.name).write_text(text)
                self.assertEqual(self.make(GEM_ARM_TOKEN_FILE=file.name).enabled, enabled)
            control = self.make(GEM_ARM_TOKEN_FILE=file.name)
        for token in (None, '', 'y'*32, 7, 'é'*32):
            with self.assertRaisesRegex(ValueError, 'access token'):
                await self.ask(control, 'unlock', token=token)
        await self.ask(control, 'unlock', token='x'*32)
        self.assertNotIn('x'*32, str(control.state))
        with patch.object(arm, 'find', return_value=[]), self.assertRaisesRegex(ValueError, 'No Waveshare'):
            await self.ask(control, 'connect', 'sts', token='x'*32)

    async def test_one_operator_at_a_time(self):
        control = self.make(GEM_ARM_DEMO='1')
        await self.ask(control, 'unlock')
        with self.assertRaisesRegex(ValueError, 'Another operator'):
            await self.ask(control, 'unlock', client='b'*32)
        control.until = 0
        await self.ask(control, 'unlock', client='b'*32)

    async def test_hardware_rejects_old_missing_and_unissued_feedback_samples(self):
        control = self.make(GEM_ARM_DEMO='1')
        control.demo = False  # No adapter is connected.
        with patch.object(arm.time, 'monotonic_ns', return_value=10_000_000_000):
            control.publish()
            stamp = control.state['arm']['feedback_ms']
            with self.assertRaisesRegex(ValueError, 'Connect the bus'):
                await self.ask(control, 'move', 'sts', feedback_ms=stamp)
            for invalid in (None, True, stamp-1, stamp+1):
                with self.assertRaisesRegex(ValueError, 'expired'):
                    await self.ask(control, 'move', 'sts', feedback_ms=invalid)
        with patch.object(arm.time, 'monotonic_ns', return_value=10_500_000_000):
            for action in ('move', 'hold', 'follow'):
                with self.assertRaisesRegex(ValueError, 'expired'):
                    await self.ask(control, action, 'sts', feedback_ms=stamp)
            with self.assertRaisesRegex(ValueError, 'Connect the bus'):
                await self.ask(control, 'release', 'sts')

    async def test_motor_process_connects_moves_and_disconnects(self):
        control = self.make(GEM_ARM_DEMO='1')
        bus = control.buses['sts']
        self.addAsyncCleanup(bus.disconnect)
        with self.assertRaisesRegex(ValueError, 'Connect the bus'):
            await self.ask(control, 'move', 'sts', id=1, **MOVE)
        await self.ask(control, 'connect', 'sts')
        with self.assertRaisesRegex(ValueError, 'Disconnect before'):
            await self.ask(control, 'connect', 'sts')
        moved = await self.ask(control, 'move', 'sts', id=1, **MOVE)
        self.assertEqual(moved['state']['units'][0]['position'], 2100)
        with self.assertRaisesRegex(ValueError, 'Unknown servo'):
            await self.ask(control, 'move', 'sts', id=8, **MOVE)
        process = bus.process
        await self.ask(control, 'disconnect', 'sts')
        self.assertIsNotNone(process.returncode)
        self.assertFalse(control.state['arm']['sts']['connected'])

    async def following(self, travel=15, **fields):
        control = self.make(GEM_ARM_DEMO='1')
        self.addAsyncCleanup(control.buses['sts'].disconnect)
        self.addAsyncCleanup(control.unfollow)
        self.pose = [0.]*8
        await self.ask(control, 'connect', 'sts')
        self.start = self.positions(control)
        await self.ask(control, 'follow', travel=travel, session='v', **fields)
        return control

    def positions(self, control):
        return [u['position'] for u in control.buses['sts'].state['units']]

    def moved(self, control):
        return [round((b-a)*360/4096) for a, b in zip(self.start, self.positions(control))]

    async def test_motors_follow_the_simulator_within_the_travel_limit(self):
        control = await self.following(reverse=['sts:2'])
        await asyncio.sleep(.2)
        self.assertFalse(any(u['torque'] for u in control.buses['sts'].state['units']))
        ten = math.radians(10)
        self.pose = [0, ten, 0, ten, 1, 0, 0, 0]
        await asyncio.sleep(.8)
        self.assertEqual(self.moved(control), [10, -10, 15])
        with self.assertRaisesRegex(ValueError, 'Stop following'):
            await self.ask(control, 'move', 'sts', id=1, **MOVE)
        await self.ask(control, 'unfollow')
        self.pose = [0.]*8
        await asyncio.sleep(.3)
        self.assertEqual(self.moved(control), [10, -10, 15])

    async def test_following_ends_when_the_link_the_simulator_or_a_motor_is_lost(self):
        def no_feedback():
            raise ValueError('Simulator lost')
        for reason, breaks in [
                ('dashboard disconnected', lambda c: setattr(self, 'viewer', None)),
                ('Simulator lost', lambda c: setattr(c.follower, 'frame', no_feedback)),
                ('stopped', lambda c: c.buses['sts'].process.kill()),
                ('Motors hold', lambda c: c.halt())]:
            with self.subTest(reason=reason):
                self.viewer = 'v'
                control = await self.following()
                breaks(control)
                self.pose = [.5]*7+[0.]
                async with asyncio.timeout(3):
                    await control.following
                self.assertIn(reason, control.note)
                self.assertIsNone(control.state['arm']['following'])
                if control.buses['sts'].process:
                    self.assertEqual(self.moved(control), [0, 0, 0])

    async def test_release_ends_following_first(self):
        control = await self.following()
        self.pose = [.1]*7+[0.]
        await asyncio.sleep(.3)
        await self.ask(control, 'release', 'sts', id=1)
        self.pose = [.2]*7+[0.]
        await asyncio.sleep(.3)
        self.assertIsNone(control.follower)
        self.assertFalse(control.buses['sts'].state['units'][0]['torque'])

    async def test_following_refuses_bad_limits_and_no_motors(self):
        control = self.make(GEM_ARM_DEMO='1')
        for travel in (0, 91, 15., True, None):
            with self.assertRaisesRegex(ValueError, 'travel'):
                await self.ask(control, 'follow', travel=travel, session='v')
        with self.assertRaisesRegex(ValueError, 'Reconnect'):
            await self.ask(control, 'follow', travel=5, session='other')
        with self.assertRaisesRegex(ValueError, 'Connect a servo'):
            await self.ask(control, 'follow', travel=5, session='v')

    async def test_only_a_live_session_counts_as_watching(self):
        now = [10.]
        store = Store('boot', 'test', lambda: now[0])
        session = ControlSession(store, ControlGate(lambda: now[0]))
        self.assertFalse(store.watched(session.id))
        session.state()
        self.assertTrue(store.watched(session.id))
        now[0] += 1.1
        self.assertFalse(store.watched(session.id))
        session.state()
        session.close()
        self.assertFalse(store.watched(session.id))

    async def test_a_dead_motor_process_is_reported_and_never_restarted(self):
        control = self.make(GEM_ARM_DEMO='1')
        bus = control.buses['can']
        await self.ask(control, 'connect', 'can')
        bus.process.kill()
        await bus.reader
        self.assertFalse(bus.state['connected'])
        self.assertIn('Torque may remain on', bus.state['message'])
        self.assertIsNone(bus.process)

    async def test_a_late_report_cannot_revive_a_disconnected_bus(self):
        bus = arm.Bus('sts', True)

        class Late:
            stdin = type('In', (), dict(close=lambda self: None))()
            wait = AsyncMock()

            class stdout:
                def __aiter__(self):
                    return self.lines()

                async def lines(self):
                    yield b'{"state": {"message": "Online", "units": []}}'
            stdout = stdout()
        await bus.read(Late())
        self.assertFalse(bus.state['connected'])


if __name__ == '__main__':
    unittest.main()
