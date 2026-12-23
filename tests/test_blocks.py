"""Exercise packing on the actual 30 Hz command / 200 Hz simulated driver path."""
import asyncio
import math
import random
import unittest
from collections import Counter
from unittest.mock import patch

from dora_arm.blocks import BlockWorld, JITTER, SIZE, SLOTS, STOCK, SURVEY
from dora_arm.control import ControlGate
from dora_arm.datagram import DatagramService, MAX_DATAGRAM, encode
from dora_arm.model import ArmController, HOME, PERIOD, TIP_FLOOR, inverse_kinematics, joint_frames, transform
from dora_arm.simulator_node import Simulator, main
from dora_arm.telemetry import Store


def pose(xy, z, gap=.060):
    return inverse_kinematics([*xy, z], HOME[:-1]+[gap])


class Rig:
    def __init__(self):
        self.sequence, self.now = 0, 1.
        self.gate = ControlGate(lambda: self.now)
        self.gate.claim('operator')
        self.arm = ArmController()
        self.sim = Simulator()
        self.sim.last_step = self.now
        self.floor = self.link_height = math.inf
        self.advance(1)

    def command(self, target=None, enabled=False, **options):
        self.sequence += 1
        data = dict(positions=target or self.sim.arm.positions, sequence=self.sequence,
                    enabled=enabled, **options)
        self.gate.submit('operator', data, self.now+.45)
        if not self.arm.accept(self.gate.latest(), self.now):
            raise AssertionError('Controller rejected the command')

    def advance(self, ticks=4):
        for _ in range(ticks):
            self.now += PERIOD
            self.arm.feedback_at, self.arm.positions = self.now, self.sim.arm.positions[:]
            f = self.sim.step(self.arm.servo(self.now), self.now)['feedback']
            if f['workspace_limited']:
                raise AssertionError('Workspace limit')
            self.floor = min(self.floor, f['tool'][2])
            self.link_height = min(self.link_height, min(p[2] for p,_ in joint_frames(f['positions'])))
        self.f = f
        return f.get('blocks')

    def action(self, action, **options):
        self.command(block_action=action, **options)
        blocks = self.advance()
        if blocks and blocks['ack'] != self.sequence:
            raise AssertionError('Missing action acknowledgement')
        return blocks

    def move(self, goal):
        first = self.sequence + 1
        for j in range(150):
            f = self.f
            arrived = (f['applied_sequence'] >= first and max(map(abs, f['velocities'])) < 1e-5
                       and all(abs(a-b) < tol for a,b,tol in zip(f['positions'],goal,[.0032]*7+[.00055])))
            self.command(goal, enabled=not arrived)
            if arrived:
                return self.advance(round(.11/PERIOD))
            self.advance(round((j+1)/30/PERIOD)-round(j/30/PERIOD))
        raise AssertionError(f'Timeout reaching {goal}')

    def pack(self, item, slot):
        xy, drop = item['p'][:2], SLOTS[slot]
        self.move(SURVEY)
        self.move(pose(xy, .100))
        self.move(pose(xy, .026))
        for point, z in ((xy,.026), (xy,.100), (drop,.100), (drop,.035)):
            state = self.move(pose(point,z,.022))
            measured = state['items'][item['id']]
            if not measured['held'] or measured['slot'] is not None:
                raise AssertionError('Missed or lost block')
            if z == .100 and measured['p'][2] < .080:
                raise AssertionError('No lift')
        if self.move(pose(drop,.035))['items'][item['id']]['held']:
            raise AssertionError('No release')
        result = self.move(pose(drop,.100))['items'][item['id']]
        if result['slot'] != slot or result['p'][2] != SIZE/2:
            raise AssertionError(f'Failed to settle in slot {slot}: {result}')
        return result


class BlockTests(unittest.TestCase):
    def test_inventory_clearances_and_reach(self):
        rng = random.Random(113)
        for _ in range(80):
            world = BlockWorld(1,1,rng)
            self.assertEqual(Counter(i.color for i in world.items), {c:2 for c in ('red','blue','yellow','green')})
            for i, cube in enumerate(world.items):
                self.assertEqual(cube.p[2], SIZE/2)
                self.assertLessEqual(min(math.dist(cube.p[:2], s) for s in STOCK), JITTER*math.sqrt(2))
                for other in world.items[:i]:
                    self.assertGreater(math.dist(cube.p, other.p), .058)
        for xy in STOCK + SLOTS:
            for dx in (-JITTER,JITTER):
                for dy in (-JITTER,JITTER):
                    for z in (.026,.035,.100):
                        pose([xy[0]+dx,xy[1]+dy],z)

    def test_startup_scene_and_stable_ball_feedback(self):
        for scene in ('ball', 'blocks'):
            driver = Simulator()
            with patch.dict('os.environ', GEM_INITIAL_SCENE=scene), \
                    patch('dora_arm.simulator_node.Node', return_value=[]), \
                    patch('dora_arm.simulator_node.Simulator', return_value=driver):
                main()
            self.assertEqual(driver.blocks is not None, scene == 'blocks')
        driver.ball.velocity = [.2, .1, .1]
        old = driver.ball.position[:]
        feedback = driver.step(ArmController().servo(1.), driver.last_step+PERIOD)['feedback']
        self.assertEqual(feedback['ball']['p'], old)
        self.assertEqual(feedback['blocks']['ack'], 0)

    def test_falling_and_stacked_cubes_cannot_claim_an_occupied_slot(self):
        world = BlockWorld(1, 1, random.Random(17))
        first, second = world.items[:2]
        first.p, first.slot = [*SLOTS[0], SIZE/2], 0
        second.p = [*SLOTS[0], .090]
        second.velocity[0] = .015
        world.step(SURVEY, PERIOD)
        self.assertLess(second.p[2], .090)
        self.assertIsNone(second.slot)
        for _ in range(200):
            world.step(SURVEY, PERIOD)
        self.assertEqual(first.slot, 0)
        self.assertIsNone(second.slot)
        self.assertAlmostEqual(second.p[2], SIZE*1.5)
        self.assertEqual(second.velocity, [0., 0., 0.])

    def test_ack_repeat_and_return_to_ball(self):
        r=Rig()
        self.assertNotIn('blocks',r.f)
        state = r.action('shuffle')
        self.assertEqual(state, r.advance(12))
        changed = r.action('nudge',block_id=0)
        self.assertEqual(changed['revision'],state['revision'])
        self.assertEqual(changed['items'][1:],state['items'][1:])
        self.assertGreater(math.dist(changed['items'][0]['p'],state['items'][0]['p']), .045)
        self.assertEqual(changed,r.advance())
        self.assertTrue(r.action('miss')['miss_pending'])
        new = r.action('shuffle')
        self.assertGreater(new['revision'],state['revision'])
        self.assertFalse(new['miss_pending'])
        self.assertIsNone(r.action('ball'))
        self.assertEqual(r.f['ball']['reset'],r.sequence)
        r.action('shuffle')
        r.command(reset_scene=True,random_ball=True)
        self.assertIsNone(r.advance())
        self.assertTrue(r.f['ball']['randomized'])

    def test_miss_is_consumed_once_and_stale_pick_cannot_grasp(self):
        r=Rig()
        old = r.action('shuffle')['items'][0]
        xy = old['p'][:2]
        r.move(pose(xy,.10))
        moved = r.action('nudge',block_id=0)['items'][0]
        r.move(pose(xy,.026))
        stale = r.move(pose(xy,.026,.022))
        self.assertFalse(any(i['held'] for i in stale['items']))
        r.move(pose(xy,.100))
        xy=moved['p'][:2]
        r.move(pose(xy,.100))
        r.move(pose(xy,.026))
        self.assertTrue(r.action('miss')['miss_pending'])
        missed = r.move(pose(xy,.026,.022))
        self.assertFalse(missed['miss_pending'])
        self.assertFalse(any(i['held'] for i in missed['items']))
        r.move(pose(xy,.026))
        grabbed = r.move(pose(xy,.026,.022))
        self.assertTrue(grabbed['items'][0]['held'])
        self.assertIsNotNone(r.action('nudge',block_id=0)['error'])

    def test_four_real_pick_lift_release_cycles(self):
        rig = Rig()
        rig.action('shuffle')
        rig.sim.blocks = BlockWorld(rig.sequence,1,random.Random(77))
        items = rig.advance()['items']
        for i in range(4):
            rig.pack(items[i],i)
            state = rig.action('nudge',block_id=i)
            self.assertIsNotNone(state['error'])
            self.assertEqual([item['slot'] for item in state['items'][:i+1]],list(range(i+1)))
        self.assertGreaterEqual(rig.floor,TIP_FLOOR)

    def test_held_cube_is_fixed_in_the_jaws_and_lands_flat(self):
        rig = Rig()
        xy = rig.action('shuffle')['items'][0]['p'][:2]
        rig.move(pose(xy, .100))
        rig.move(pose(xy, .026))
        seen = []
        # The zero-twist arm turns the hand by tens of degrees on the way.
        for point, z in ((xy, .026), (xy, .100), (SLOTS[3], .100), (SLOTS[3], .035)):
            cube = rig.move(pose(point, z, .022))['items'][0]
            self.assertTrue(cube['held'])
            origin, turn = joint_frames(rig.f['positions'])[-1]
            self.assertLess(math.dist(cube['q'], turn), 1e-9)
            x, y, z, w = turn
            seen.append(transform(([0, 0, 0], (-x, -y, -z, w)), [a-b for a, b in zip(cube['p'], origin)]))
        for local in seen[1:]:
            self.assertLess(math.dist(local, seen[0]), 1e-4)  # the bench can lift a grasped cube
        x, y, z, w = cube['q']
        heading = math.atan2(2*(w*z+x*y), 1-2*(y*y+z*z))
        self.assertGreater(abs(heading), math.radians(10))
        rig.move(pose(SLOTS[3], .035))
        cube = rig.move(pose(SLOTS[3], .100))['items'][0]
        self.assertEqual(cube['q'][:2], [0., 0.])
        self.assertAlmostEqual(2*math.atan2(*cube['q'][2:]), heading, delta=math.radians(3))

    def test_action_requires_valid_lease_and_disabled_command(self):
        r=Rig()
        for data in [dict(block_action='arbitrary'), dict(block_id=2), dict(block_action='nudge'),
                     dict(block_action='nudge',block_id=True), dict(block_action='nudge',block_id=8),
                     dict(block_action='miss',block_id=0), dict(block_action='shuffle',enabled=True),
                     dict(block_action='shuffle',stop=True), dict(block_action='shuffle',reset_stop=True),
                     dict(block_action='shuffle',reset_scene=True)]:
            with self.assertRaises(ValueError):
                r.command(**data)
        r.command(block_action='shuffle')
        r.gate.release('operator')
        self.assertNotIn('block_action',r.gate.latest())
        r.now+=.4
        self.assertIsNone(r.advance())
        r.gate.claim('operator')
        r.command(stop=True)
        r.command(block_action='shuffle')
        self.assertIsNone(r.advance())


class BlockDatagramTests(unittest.IsolatedAsyncioTestCase):
    async def test_fast_frames_do_not_remove_blocks_from_snapshots(self):
        r=Rig()
        blocks=r.action('shuffle')
        store=Store('boot','test')
        store.update('arm/feedback',r.f)
        service=DatagramService(store,r.gate)
        service.peers[('127.0.0.1',30000)]={'client':'a'*32}
        sent=[]
        class Transport:
            def sendto(self, data, address):
                sent.append(data)
        service.connection_made(Transport())
        signal=asyncio.Event()
        task=asyncio.create_task(service.publish_feedback(signal))
        signal.set()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(len(sent),1)
        self.assertLessEqual(len(sent[0]), MAX_DATAGRAM)
        self.assertNotIn(b'"blocks"', sent[0])
        self.assertGreater(len(encode(store.feedback_snapshot())),MAX_DATAGRAM)
        self.assertEqual(store.snapshot()['observations']['arm/feedback']['blocks'],blocks)
