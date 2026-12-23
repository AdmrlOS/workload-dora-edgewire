"""Exercise the local packing loop with real images and accelerated servo ticks."""
import asyncio
import math
import random
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from dora_arm import gem
from dora_arm.blocks import BlockWorld, COLORS, JITTER, SLOTS, SLOT_TOLERANCE, STOCK
from dora_arm.control import ControlGate
from dora_arm.fulfilment import RETRIES, _route, plan, stock_layout, tray, tray_layout
from dora_arm.model import ArmController, PERIOD, joint_frames
from dora_arm.session import ControlSession
from dora_arm.simulator_node import Simulator
from dora_arm.telemetry import Store, TOPICS


class RouteTests(unittest.TestCase):
    def test_arbitrary_permutations_only_use_vacant_destinations(self):
        rng = random.Random(87)
        for case in range(256):
            board = list(COLORS) + [None] * 5
            rng.shuffle(board)
            goal = board[:]
            rng.shuffle(goal)
            if case % 2:
                goal = goal[:len(SLOTS)]
            route = _route(board, goal, {})
            # Every displaced cube needs one transfer. At worst each
            # disjoint two-cube cycle needs one extra stock transfer.
            self.assertLessEqual(len(route), len(COLORS) * 3 // 2)
            for source, destination in route:
                self.assertIsNotNone(board[source])
                self.assertIsNone(board[destination])
                board[destination], board[source] = board[source], None
            self.assertEqual(board[:len(goal)], goal)


class FulfilmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Use an epoch independent of the machine's uptime.
        self.now = 100_000_000.
        self.store = Store("boot", clock=lambda: self.now)
        self.gate = ControlGate(clock=lambda: self.now)
        self.sim = Simulator()
        self.sim.last_step = self.now
        self.sim.revision = 5
        self.sim.blocks = BlockWorld(0, self.sim.revision, random.Random(12))
        self.driver = ArmController()
        self.advance()
        self.viewer = ControlSession(self.store, self.gate)
        self.viewer.handle(dict(type="claim"))
        self.skill = gem.Skill(self.store, self.gate, self.advance, None)
        self.skill.socket = None
        # Only replace the motion loop's sleep. Keep the real control session,
        # command sequences, leases, servo limits, physics and camera pipeline.
        clock = SimpleNamespace(**vars(asyncio))
        clock.sleep = self.sleep
        self.enterContext(patch.object(gem, "asyncio", clock))

    def advance(self, ticks=1):
        command = self.gate.latest()
        if command:
            self.driver.accept(command, self.now)
        for _ in range(ticks):
            self.now += PERIOD
            self.driver.feedback_at = self.now
            self.driver.positions = self.sim.arm.positions
            feedback = self.sim.step(self.driver.servo(self.now), self.now)["feedback"]
        for topic in TOPICS:
            self.store.update(topic, feedback if topic == "arm/feedback" else {})

    async def sleep(self, seconds):
        self.advance(max(1, round(seconds / PERIOD)))
        await asyncio.sleep(0)

    async def asyncTearDown(self):
        if self.skill.running and not self.skill.running.done():
            self.skill.running.cancel()
            await asyncio.gather(self.skill.running, return_exceptions=True)

    async def start(self, instruction="one red", **options):
        request = dict(boot="boot", op="pack", session=self.viewer.id,
                       revision=self.sim.revision, instruction=instruction)
        return await self.skill.dispatch({**request, **options})

    async def finish(self, status="complete"):
        await asyncio.wait_for(self.skill.running, 10)
        state = self.skill.state
        self.assertFalse(state["active"])
        self.assertEqual(state["order"]["status"], status, state)
        self.assertFalse(self.gate.status(self.viewer.id)["busy"])
        self.assertFalse(self.gate.latest()["enabled"])
        return state["order"]

    async def test_scene_changes_require_matching_revision_and_acknowledgement(self):
        await self.start(op="scene", action="ball")
        self.assertIsNone(self.sim.blocks)
        self.viewer.handle(dict(type="claim"))
        with self.assertRaises(ValueError):
            await self.start(op="scene", action="shuffle")
        await self.start(op="scene", action="shuffle", revision=None)
        self.assertEqual(self.sim.blocks.revision, 6)
        self.assertEqual(self.sim.blocks.ack, self.skill.seq)
        self.assertFalse(self.skill.state["active"])
        self.assertFalse(self.gate.status(self.viewer.id)["busy"])

    async def test_next_order_respects_used_inventory_and_occupied_slots(self):
        await self.start("one red")
        await self.finish()
        self.viewer.handle(dict(type="claim"))
        with self.assertRaises(ValueError):
            await self.start("two red")
        await self.start("one blue and one red")
        order = await self.finish()
        self.assertEqual(order["slots"], [1, 2])
        self.assertEqual(tray(self.sim.blocks.sample()["items"]), {0: "red", 1: "blue", 2: "red"})

    async def test_order_verified_after_viewer_disconnects(self):
        ready = await self.start("Pack two red, one yellow and one blue")
        self.viewer.close()
        order = await self.finish()
        self.assertEqual(ready["items"], ["red", "red", "yellow", "blue"])
        self.assertEqual((order["packed"], order["scans"], order["retries"]), (4, 5, 0))
        self.assertEqual(order["vision"]["views"], 2)
        self.assertEqual(order["vision"]["device"], "CPU")
        self.assertEqual(tray(self.sim.blocks.sample()["items"]), dict(enumerate(ready["items"])))
        for cube in self.sim.blocks.items:
            self.assertTrue(cube.resting())
            if cube.slot is not None:
                for observed, target in zip(cube.p, SLOTS[cube.slot]):
                    self.assertAlmostEqual(observed, target, delta=SLOT_TOLERANCE)

    async def test_arm_flows_through_waypoints_and_still_places_accurately(self):
        start = self.now
        await self.start("Pack two red, one yellow and one blue")
        order = await self.finish()
        self.assertEqual((order["packed"], order["retries"]), (4, 0))
        # Stopping at every waypoint takes more than 21 simulated seconds.
        self.assertLess(self.now-start, 13)
        for cube in self.sim.blocks.items:
            if cube.slot is not None:
                self.assertLess(math.dist(cube.p[:2], SLOTS[cube.slot]), .004)
                self.assertLess(abs(2*math.atan2(cube.q[2], cube.q[3])), math.radians(2))

    def test_jaws_stay_square_at_every_site(self):
        for site in STOCK + SLOTS:
            for dx, dy in ((-JITTER, JITTER), (JITTER, -JITTER)):
                xy = [site[0]+dx, site[1]+dy]
                for slot in range(len(SLOTS) + len(STOCK)):
                    for goal in plan(xy, slot).values():
                        x, y, z, w = joint_frames(goal)[-1][1]
                        self.assertLess(math.hypot(x, y, z), 1e-5)

    async def test_miss_queued_late_in_the_last_approach_still_happens(self):
        ready = await self.start("one green")
        original = self.skill.move

        async def queue_on_arrival(stage, goal, **options):
            frame = await original(stage, goal, **options)
            if stage.startswith("Approach") and options and not self.skill.state["order"]["retries"]:
                await self.skill.dispatch(dict(boot="boot", op="fault", id=ready["id"], challenge="miss"))
            return frame

        with patch.object(self.skill, "move", queue_on_arrival):
            order = await self.finish()
        self.assertEqual((order["packed"], order["retries"]), (1, 1))

    async def test_miss_rescans(self):
        await self.start(challenge="miss")
        order = await self.finish()
        self.assertEqual((order["packed"], order["retries"], order["scans"]), (1, 1, 3))
        self.assertFalse(self.sim.blocks.miss_pending)

    async def test_nudge_queued_only_once_for_current_run(self):
        ready = await self.start("one green")
        fault = dict(boot="boot", op="fault", id=ready["id"], challenge="nudge")
        with self.assertRaises(ValueError):
            await self.skill.dispatch(dict(fault, id="previous"))
        await self.skill.dispatch(fault)
        with self.assertRaises(ValueError):
            await self.skill.dispatch(fault)
        order = await self.finish()
        self.assertEqual((order["packed"], order["retries"], order["scans"]), (1, 1, 3))
        self.assertEqual(tray(self.sim.blocks.sample()["items"]), {0: "green"})

    async def test_stop_while_processing_images_releases_lease(self):
        scanning = asyncio.Event()

        async def waiting(frame):
            scanning.set()
            await asyncio.Future()

        self.skill.fulfilment.capture = waiting
        ready = await self.start()
        await asyncio.wait_for(scanning.wait(), 2)
        with self.assertRaises(ValueError):
            await self.start()
        self.viewer.handle(dict(type="gem_stop", run_id="old"))
        self.assertFalse(self.skill.running.cancelling())
        self.viewer.handle(dict(type="gem_stop", run_id=ready["id"]))
        order = await self.finish("stopped")
        self.assertEqual(order["packed"], 0)
        self.assertFalse(any(cube.held for cube in self.sim.blocks.items))

    async def test_stale_scene_during_scan_stops_before_grasp(self):
        async def changed(frame):
            self.sim.shuffle(0)
            self.advance()
            return {}

        self.skill.fulfilment.capture = changed
        await self.start()
        order = await self.finish("failed")
        self.assertIn("Scene moved", self.skill.state["stage"])
        self.assertEqual((order["packed"], order["scans"]), (0, 0))

    async def test_physics_alone_cannot_verify_invisible_delivery(self):
        capture = self.skill.fulfilment.capture

        async def obscure_tray(frame):
            result = await capture(frame)
            if tray(frame["blocks"]["items"]):
                result["detections"] = []
            return result

        self.skill.fulfilment.capture = obscure_tray
        await self.start()
        order = await self.finish("failed")
        self.assertEqual(tray(self.sim.blocks.sample()["items"]), {0: "red"})
        self.assertEqual(order["packed"], 0)
        self.assertIn("Tray colours", self.skill.state["stage"])

    async def test_missing_visual_target_exhausts_retry_budget(self):
        self.skill.fulfilment.capture = AsyncMock(return_value=dict(
            detections=[], views=2, device="CPU", ms=1.))
        await self.start()
        order = await self.finish("failed")
        self.assertEqual((order["packed"], order["retries"], order["scans"]), (0, RETRIES, RETRIES + 1))
        self.assertIn("Retry limit", self.skill.state["stage"])

    async def test_invalid_order_does_not_take_control(self):
        for options in (dict(revision=0), dict(boot="stale"), dict(session="other"),
                        dict(challenge="unknown"), dict(instruction="three red")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                await self.start(**options)
            self.assertTrue(self.gate.status(self.viewer.id)["owned"])
            self.assertIsNone(self.gate.latest())
        self.now += .21
        with self.assertRaisesRegex(ValueError, "healthy"):
            await self.start()

    def layouts(self):
        items = self.sim.blocks.sample()["items"]
        return tray_layout(items), stock_layout(items)

    async def goal(self, goal, *, restore=None, challenge="none"):
        self.viewer.handle(dict(type="claim"))
        data = dict(boot="boot", session=self.viewer.id, revision=self.sim.revision, challenge=challenge)
        return await self.skill.fulfilment.start_goal(data, goal, "Edit tray", restore=restore)

    async def test_tray_move_then_unload_returns_to_original_stock_site(self):
        initial = self.layouts()
        await self.start("one green")
        await self.finish()
        stock = self.layouts()[1]
        moved = [None, None, "green", None]
        await self.goal(moved, challenge="miss")
        order = await self.finish()
        self.assertEqual(self.layouts(), (moved, stock))
        self.assertEqual((order["completed"], order["total"], order["retries"]), (1, 1, 1))
        self.assertEqual((order["goal"], order["title"]), (moved, "Edit tray"))
        ready = await self.goal([None]*4, challenge="nudge")
        with self.assertRaises(ValueError):
            await self.skill.dispatch(dict(boot="boot", op="fault", id=ready["id"], challenge="nudge"))
        order = await self.finish()
        self.assertIn("Nudge skipped · tray pickup only", order["log"])
        self.assertEqual((order["completed"], order["total"]), (1, 1))
        self.assertEqual(self.layouts(), initial)

    async def test_full_tray_swap_uses_one_buffer_then_exact_restore(self):
        await self.start("one red one yellow one blue one green")
        await self.finish()
        before, stock = self.layouts()
        after = [before[1], before[0], *before[2:]]
        await self.goal(after, challenge="nudge")
        order = await self.finish()
        self.assertEqual((order["completed"], order["total"], order["scans"]), (3, 3, 5))
        self.assertEqual(order["retries"], 1)
        self.assertEqual(self.layouts()[0], after)
        self.assertTrue(all(c.resting() for c in self.sim.blocks.items))
        await self.goal(before, restore=stock)
        await self.finish()
        self.assertEqual(self.layouts(), (before, stock))

    async def test_exact_stock_cycle_and_noop_are_visually_verified(self):
        goal, stock = self.layouts()
        i = next(i for i,c in enumerate(stock) if c)
        j = next(j for j,c in enumerate(stock) if c and c != stock[i])
        stock[i], stock[j] = stock[j], stock[i]
        await self.goal(goal, restore=stock)
        order = await self.finish()
        self.assertEqual(self.layouts(), (goal, stock))
        self.assertEqual((order["completed"], order["total"]), (3, 3))
        await self.goal(goal, restore=stock)
        order = await self.finish()
        self.assertEqual((order["completed"], order["total"], order["scans"]), (0, 0, 1))

    async def test_pause_mid_carry_releases_only_after_verified_drop_and_resume(self):
        original = self.skill.move

        async def pause_carry(stage, target, **options):
            frame = await original(stage, target, **options)
            if stage.startswith("Carry"):
                self.assertTrue(any(i["held"] for i in frame["blocks"]["items"]))
                self.skill.fulfilment.pause_requested = True
            return frame

        goal = ["green", "blue", "red", None]
        with patch.object(self.skill, "move", pause_carry):
            await self.goal(goal)
            partial = await self.finish("paused")
        self.assertEqual((partial["completed"], partial["total"]), (1, 3))
        self.assertEqual(self.layouts()[0], ["green", None, None, None])
        self.assertTrue(all(c.resting() for c in self.sim.blocks.items))
        await self.goal(goal)
        order = await self.finish()
        self.assertEqual((order["completed"], order["total"]), (2, 2))
        self.assertEqual(self.layouts()[0], goal)

    async def test_unseen_stock_return_is_not_verified(self):
        await self.start("one red")
        await self.finish()
        capture = self.skill.fulfilment.capture

        async def obscure_stock(frame):
            result = await capture(frame)
            if not tray(frame["blocks"]["items"]):
                result["detections"].pop()
            return result

        self.skill.fulfilment.capture = obscure_stock
        await self.goal([None]*4)
        order = await self.finish("failed")
        self.assertEqual(order["completed"], 0)
        self.assertEqual(order["retries"], RETRIES)
        self.assertIn("Stock colours", self.skill.state["stage"])

    async def test_invalid_or_unreachable_layout_does_not_claim(self):
        for target, stock in [([], None), (["purple", None, None, None], None),
                              (["blue"]*4, None), ([None]*4, [None]*9),
                              ([None]*4, ["red"]*8)]:
            with self.assertRaises(ValueError):
                await self.goal(target, restore=stock)
            self.assertTrue(self.gate.status(self.viewer.id)["owned"])
            self.assertIsNone(self.gate.latest())

    async def test_hard_stop_during_lift_requires_scene_recovery(self):
        original = self.skill.move
        lifting = asyncio.Event()

        async def wait_for_stop(stage, goal, **options):
            if stage.startswith("Lift"):
                lifting.set()
                await asyncio.Future()
            return await original(stage, goal, **options)

        goal = ["green", "blue", None, None]
        with patch.object(self.skill, "move", wait_for_stop):
            run = await self.goal(goal)
            await asyncio.wait_for(lifting.wait(), 2)
            self.viewer.handle(dict(type="gem_stop", run_id=run["id"]))
            order = await self.finish("stopped")
        self.assertEqual(order["completed"], 0)
        self.assertTrue(any(c.held for c in self.sim.blocks.items))
        with self.assertRaisesRegex(ValueError, "Shuffle"):
            await self.goal(goal)
        await self.start(op="scene", action="shuffle")
        self.assertFalse(any(c.held for c in self.sim.blocks.items))
