"""Exercise the 100 Hz motor loop with lower-rate browser feedback, offline."""
import statistics
import unittest

from dora_arm import body, mirror


class ManualMotion(unittest.TestCase):
    def setUp(self):
        self.motors = mirror.DemoMotors()
        self.worker = mirror.Mirror(self.motors, holding=True)
        self.worker.begin_manual('gesture', .5)
        self.start = self.motors.actual[:]

    def command(self, now, pitch, gap):
        self.worker.manual('gesture', [pitch, *self.start[1:]], gap, now+.25, now)

    def test_normal_wrist_drag_keeps_pace_without_queuing_or_coasting(self):
        # Reproduce a sweep at 50 Hz against 20 Hz quantised feedback.
        # Compare it with the previous viewer on the same simulated wrist.
        def run(lead, period, delay):
            motors = mirror.DemoMotors()
            worker = mirror.Mirror(motors, holding=True)
            worker.begin_manual('roll', .5, axis=6)
            samples, rates = [0.]*(delay+1), []
            for i in range(150):
                now = i*.01
                if i % 5 == 0:
                    measured = round(samples[-delay-1]*mirror.TICKS)/mirror.TICKS
                if i % period == 0:
                    q = [*self.start[:6], min(i*.4, measured+lead)]
                    worker.manual('roll', q, 0., now+.25, now)
                worker.step(.01, now)
                samples.append(motors.actual[6])
                if i >= 50:
                    rates.append(worker.tracker.velocity[6])
                self.assertEqual(motors.actual[:6], self.start[:6])
            self.assertLessEqual(max(rates), body.SPEED[6]*mirror.SLOW+.001)
            brake = worker.tracker._braking(worker.tracker.velocity)[6]
            worker.hold()
            for i in range(150, 220):
                worker.step(.01, i*.01)
                self.assertLessEqual(worker.tracker.pose[6], brake+.001)
            self.assertAlmostEqual(worker.tracker.velocity[6], 0., places=2)
            return statistics.mean(rates), statistics.pstdev(rates)

        for delay in (3, 8):
            before, _ = run(2., 4, delay)
            normal, variation = run(5., 2, delay)
            self.assertGreater(normal, 1.8*before)
            self.assertLess(variation, .08*normal)

    def test_held_jog_is_continuous_between_delayed_encoder_samples(self):
        # A 2 degree and 5 mm jog from a quantised, 80 ms old measurement.
        # Feedback averages 10 Hz. The browser repeats its target at 25 Hz.
        samples = [(self.start[0], 0.)]*9
        rates, grip_rates = [], []
        intervals = (10, 8, 12, 11, 9)
        update = count = 0
        for i in range(180):
            now = i*.01
            if i == update:
                q, gap = samples[-9]
                update += intervals[count % len(intervals)]
                count += 1
            if i % 4 == 0:
                self.command(now, round(q, 2)+2., round(gap, 4)+.005)
            self.worker.step(.01, now)
            if i >= 50:
                rates.append(self.worker.tracker.velocity[0])
                grip_rates.append((self.motors.gap-samples[-1][1])/.01)
            samples.append((self.motors.actual[0], self.motors.gap))
        for speeds, minimum in ((rates, 4.), (grip_rates, .012)):
            self.assertGreater(min(speeds), minimum)
            self.assertLess(statistics.pstdev(speeds), statistics.mean(speeds)*.1)
        self.assertEqual(self.motors.actual[1:], self.start[1:])

    def test_single_axis_preserves_hold_despite_encoder_error(self):
        self.worker.hold()
        self.worker.begin_manual('roll', .5, axis=6)
        q = [v+.4 for v in self.start]
        for i in range(50):
            now = i*.01
            if i % 4 == 0:
                self.worker.manual('roll', q, .002, now+.25, now)
            self.worker.step(.01, now)
        self.assertEqual(self.worker.tracker.pose[:6], self.start[:6])
        self.assertEqual(self.worker.gap, 0)
        self.assertGreater(self.worker.tracker.pose[6], self.start[6]+.35)

    def test_duplicates_do_not_extend_a_ramp_or_predict_past_the_goal(self):
        goal = self.start[0]+2.
        for i in range(100):
            now = i*.01
            if i % 4 == 0:
                self.command(now, goal, .003)
            self.worker.step(.01, now)
            self.assertLessEqual(self.worker.tracker.pose[0], goal)
            self.assertLessEqual(self.motors.gap, .003)
            if i >= 16:
                self.assertEqual(self.motors.gap, .003)
        self.assertAlmostEqual(self.motors.actual[0], goal, places=4)

    def test_reversing_mid_ramp_brakes_immediately(self):
        self.command(0., self.start[0]+4., .005)
        for i in range(8):
            self.worker.step(.01, i*.01)
        speed = self.worker.tracker.velocity[0]
        gap = self.motors.gap
        self.assertGreater(speed, 0.)
        self.command(.08, self.start[0]-4., 0.)
        self.worker.step(.01, .08)
        self.assertLess(self.worker.tracker.velocity[0], speed)
        self.assertLess(self.motors.gap, gap)

    def test_stop_or_expiry_discards_pending_travel_and_a_new_gesture_starts_here(self):
        self.command(0., 145., .06)
        for i in range(8):
            self.worker.step(.01, i*.01)
        tracker = self.worker.tracker
        stop = tracker._braking(tracker.velocity)[0]
        gap = self.motors.gap
        self.worker.hold()
        for i in range(8, 70):
            self.worker.step(.01, i*.01)
            self.assertLessEqual(tracker.pose[0], stop+.001)
            self.assertEqual(self.motors.gap, gap)
        held = tracker.pose[:]
        self.worker.begin_manual('next', 1.)
        self.worker.manual('next', held, gap, .8, .7)
        for i in range(70, 100):
            self.worker.step(.01, i*.01)
            self.assertEqual(tracker.pose, held)
            self.assertEqual(self.motors.gap, gap)
        self.assertEqual(self.worker.phase, 'holding')
        self.assertIsNone(self.worker.gesture)
        self.assertGreaterEqual(body.clearance(held), body.MARGIN)
