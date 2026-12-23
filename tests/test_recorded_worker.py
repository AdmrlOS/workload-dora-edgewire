"""STS slider requests against in-memory register banks. No ports are opened."""
import unittest

from dora_arm.arm_demo import DemoServos
from dora_arm.recorded import LEAD, OFFSETS, WINDOWS
from dora_arm.serial_port import ArmError
from dora_arm.servo_bus import ServoBus, packet, split
from dora_arm.travel import Travel


class Wire(DemoServos):
    def __init__(self, offsets):
        super().__init__()
        for i, r in self.banks.items():
            offset = offsets.get(i, 0)
            r[:2] = bytes([3,10])
            r[18] = 12
            r[31:33] = bytes(split(offset))
            r[42:44] = r[56:58] = bytes(split((WINDOWS[i]['rest']-offset) % 4096))
        self.writes = []
        self.before_write = self.after_goal = None
        self.live_reads = 0

    def exchange(self, request, seconds):
        i, op, start = request[2], request[4], request[5]
        r = self.banks[i]
        if i == 1 and op == 2 and start == 40:
            self.live_reads += 1
            if self.live_reads == 2 and self.before_write:
                self.before_write(r)
        if op == 3:
            self.writes.append(request)
            if start == 31:
                offset = int.from_bytes(request[6:8],'little')
                r[56:58] = bytes(split((int.from_bytes(r[56:58],'little')-offset)%4096))
            if start == 41 and self.after_goal:
                # Firmware that waits for a separate torque-enable write.
                r[41:48] = request[6:-1]
                self.after_goal(r)
                return packet(i, 0)
        return super().exchange(request, seconds)


def goal(i, at):
    return packet(i, 3, [41, 20, *split(at), 0, 0, 56, 0])


class RecordedWorkerTests(unittest.TestCase):
    def setUp(self):
        self.connect({})

    def connect(self, offsets):
        self.wire = Wire(offsets)
        self.bus = ServoBus(self.wire)
        self.bus.scan((1, 2, 3))
        self.travel = Travel('sts', self.bus)
        self.row = self.wire.banks[1]

    def drive(self, number=1, allowed=lambda: True, **changes):
        data = dict(offset=0, expected=2190, expected_torque=False, target=2201)
        self.wire.live_reads = 0
        return self.travel.command('drive', number, {**data, **changes}, allowed)

    def test_explicit_full_travel_only_writes_known_temporary_offsets(self):
        args = dict(expected=[2190,3101,3921], offset=99, speed=99, target=123)
        self.assertIsNone(self.travel.command('align',None,args,lambda:True))
        self.assertEqual(self.wire.writes, [packet(1,3,[31,*split(1040)]), packet(3,3,[31,*split(854)])])
        self.bus.poll()
        for i, unit in self.bus.units.items():
            self.assertFalse(unit.torque)
            self.assertEqual(unit.registers[55],1)
            self.assertEqual(unit.position+OFFSETS[i],WINDOWS[i]['rest'])
        self.assertTrue(self.travel.command('align',None,args,lambda:True))
        self.assertEqual(len(self.wire.writes),2)

    def test_full_travel_requires_matching_lock_firmware_position_and_unpowered_arm(self):
        args=dict(expected=[2190,3101,3921])
        for idx, value in [(40,1),(55,0),(66,1),(58,1),(56,0)]:
            bank=self.wire.banks[3]
            old=bank[idx]
            bank[idx]=value
            self.assertTrue(self.travel.command('align',None,args,lambda:True))
            bank[idx]=old
        self.assertTrue(self.travel.command('align',None,args,lambda:False))
        self.wire.banks[1][1]=2
        self.bus.scan((1,2,3))
        self.assertTrue(self.travel.command('align',None,args,lambda:True))
        self.assertEqual(self.wire.writes,[])

    def test_rejections_do_not_write(self):
        for key, values in [('number', [True, 1., None, 4]), ('expected_torque', [0, 1, True, None]),
                            ('expected', [True, 2190., None, 2191]),
                            ('offset', [False, 0., None, 1040]),
                            ('target', [True, 2201., None, 1975, 4096, 4201, 0])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertTrue(self.drive(**{key: value}))
        self.assertTrue(self.drive(allowed=lambda: False))
        self.assertTrue(Travel('can', None).command('drive', 1, {}, lambda: True))
        self.travel.points[2, 'STS3095'] = dict(negative=3101)
        self.assertTrue(self.drive())
        self.travel.points.clear()
        self.wire.banks[2][66] = 1
        self.assertTrue(self.drive(), 'The worker re-reads all companions')
        self.assertEqual(self.wire.writes, [])

    def test_snapshot_and_unrecognized_offset(self):
        self.connect({1: 0x8001})
        u = self.bus.snapshot()['units'][0]
        self.assertEqual((u['offset'], u['phase']), (0x8001, 12))
        self.assertTrue(self.drive(expected=u['position'], offset=u['offset']))
        self.assertEqual(self.wire.writes, [])

    def test_unshifted_cannot_drive_through_single_turn_boundary(self):
        for i, high in [(1, 4200), (3, 4499)]:
            for raw, outside, target, expected_goal in [(4090, high, 4095, 4095),
                                                        (3, 4095, 4096, 0)]:
                with self.subTest(i=i, raw=raw):
                    self.connect({})
                    self.wire.banks[i][56:58] = bytes(split(raw))
                    self.assertTrue(self.drive(i, expected=raw, target=outside))
                    self.assertEqual(self.wire.writes, [])
                    self.assertIsNone(self.drive(i, expected=raw, target=target))
                    self.assertEqual(self.wire.writes, [goal(i, expected_goal)])

    def test_verified_offsets_allow_original_tick_4096_without_raw_wrap(self):
        for i in (1, 3):
            with self.subTest(i=i):
                self.connect(OFFSETS)
                offset = OFFSETS[i]
                raw = 4090-offset
                self.wire.banks[i][56:58] = bytes(split(raw))
                self.assertTrue(self.drive(i, expected=raw, target=4104, offset=0))
                self.assertTrue(self.drive(i, expected=4090, target=4104, offset=offset))
                self.assertIsNone(self.drive(i, expected=raw, target=4104, offset=offset))
                self.assertEqual(self.wire.writes, [goal(i, 4104-offset)])
                self.assertIsNone(self.drive(i, expected=4104-offset, target=4089,
                                             expected_torque=True, offset=offset))
                self.assertEqual(self.wire.writes, [goal(i, 4104-offset), goal(i, 4089-offset)])

    def test_clamp_from_fresh_feedback_and_no_implicit_torque(self):
        self.assertIsNone(self.drive(target=2190))
        self.assertEqual(self.wire.writes, [])
        self.assertIsNone(self.drive(target=4000, speed=210, acceleration=254, bounds=[0, 4095], follow={}))
        self.assertEqual(self.wire.writes, [goal(1, 2212)])
        self.assertFalse(self.travel.snapshot()['units'][0]['limits']['ready'])
        self.assertTrue(self.drive(), 'A repeated request has stale position and torque')
        self.row[66] = 1
        self.assertTrue(self.drive(expected=2212-LEAD-1, target=1976, expected_torque=True))
        self.assertIsNone(self.drive(expected=2212-LEAD, target=1976, expected_torque=True))
        self.assertEqual(self.wire.writes, [goal(1, 2212), goal(1, 2190)])
        self.assertIsNone(self.drive(expected=2190, target=2190, expected_torque=True))
        self.assertEqual(len(self.wire.writes), 2)

    def test_requires_known_and_matching_goal_when_powered(self):
        self.row[40] = 1
        self.assertTrue(self.drive(expected_torque=True))
        for prior, actual in [(2190+LEAD+5, 2190+LEAD+5), (2190, 2201)]:
            self.bus.targets[1] = prior
            self.row[42:44] = bytes(split(actual))
            self.assertTrue(self.drive(expected_torque=True))
        self.row[42:44] = bytes(split(2190))
        self.wire.before_write = lambda r: r.__setitem__(42, r[42]+1)
        with self.assertRaises(ArmError):
            self.drive(expected_torque=True)
        self.assertEqual(self.wire.writes, [])

    def test_final_poll_checks_lead_and_power(self):
        self.row[40] = 1
        self.bus.targets[1] = 2190
        for index, val in [(40, 0), (56, self.row[56]-7), (56, self.row[56]+LEAD+1)]:
            with self.subTest(register=index, val=val):
                original = self.row[index]
                self.wire.before_write = lambda r: r.__setitem__(index, val)
                with self.assertRaises(ArmError):
                    self.drive(expected_torque=True, target=2700)
                self.row[index] = original
        self.assertEqual(self.wire.writes, [])

    def test_race_at_final_poll_blocks_the_goal_when_off(self):
        for index in (40, 56, 58, 66):
            with self.subTest(register=index):
                original = self.row[index]
                self.wire.before_write = lambda r: r.__setitem__(index, original+1)
                with self.assertRaises(ArmError):
                    self.drive()
                self.row[index] = original
        self.assertEqual(self.wire.writes, [])

    def test_position_change_after_goal_blocks_explicit_enable(self):
        self.wire.after_goal = lambda r: r.__setitem__(56, r[56]+1)
        with self.assertRaises(ArmError):
            self.drive()
        self.assertEqual(self.wire.writes, [goal(1, 2201)])
        self.assertEqual(self.row[40], 0)
        self.assertFalse(self.bus.targets)

    def test_no_auto_enable_requires_exact_goal_then_torque(self):
        self.wire.after_goal = lambda r: None
        self.assertIsNone(self.drive())
        self.assertEqual(self.wire.writes, [goal(1, 2201), packet(1, 3, [40, 1])])
