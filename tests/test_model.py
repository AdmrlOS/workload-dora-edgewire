import math
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/dora_arm'))
from dora_arm.model import BENCH_PACE,ArmController,ArmPlant,HOME,JOINTS,PERIOD,kinematics,validate_positions,tool_tip,inverse_kinematics


def command(sequence=1,**changes):
    return dict(session_id='operator',sequence=sequence,positions=[HOME[0]+.2,*HOME[1:]],enabled=True,
                stop=False,reset_stop=False,valid_until_monotonic_s=10.35,**changes)


class ArmTests(unittest.TestCase):
    def test_rejects_nonfinite_wrong_size_and_outside_limits(self):
        for q in ([],[0]*6,[0]*7,[float('nan')]*8,[True]*8,[50]*8):
            with self.assertRaises(ValueError): validate_positions(q)

    def test_forward_kinematics_matches_hanging_arm(self):
        # All origins add directly at zero. This pose extends beneath the
        # demo bench, so it is a kinematic reference and not the home pose.
        zero = [0.]*8
        frames = kinematics(zero)
        self.assertEqual(len(frames), 7)
        self.assertLess(math.dist(frames[0], [0., .0295, .475648]), 1e-10)
        self.assertLess(math.dist(frames[-1], [.019775, .09976, .020822]), 1e-10)
        self.assertLess(math.dist(tool_tip(zero), [.007875, .09976, -.106178]), 1e-10)

    def test_twists_affect_only_downstream_links_and_gap_preserves_center(self):
        for i in (2, 4):
            q = HOME[:]
            q[i] = .6
            self.assertEqual(kinematics(q)[:i+1], kinematics(HOME)[:i+1])
            self.assertGreater(math.dist(tool_tip(q), tool_tip(HOME)), .02)
        q = HOME[:]
        q[-1] = 0
        self.assertEqual(tool_tip(q), tool_tip(HOME))

    def test_ik_maintains_tool_direction_and_gripper_gap(self):
        seed = [*HOME[:-1], .035]
        point = [.125, .215, .090]
        for pitch in (2.95, 3., math.pi):
            q = inverse_kinematics(point, seed, pitch)
            self.assertEqual((q[2], q[4], q[-1]), (0., 0., .035))
            self.assertLess(math.dist(tool_tip(q), point), 1e-8)
            # The palm's local -Z axis aims at the bench.
            from dora_arm.model import joint_frames, transform
            frame = joint_frames(q)[-1]
            axis = [v-o for v, o in zip(transform(frame, [0, 0, -1]), frame[0])]
            self.assertLess(math.dist(axis, [math.sin(pitch), 0., math.cos(pitch)]), 1e-9)

    def test_partial_velocity_frame_cannot_truncate_joints(self):
        p = ArmPlant()
        p.step(dict(velocities=[1.]*6, valid_until_monotonic_s=10.1, stop_latched=False), 10)
        self.assertEqual(p.positions, HOME)
        self.assertEqual(p.velocities, [0.]*8)

    def test_deadman_and_feedback_timeout_stop_velocities(self):
        c=ArmController();c.feedback_at=10
        c.accept(command(),10)
        self.assertGreater(c.servo(10.01)['velocities'][0],0)
        c.feedback_at=10.4
        self.assertEqual(c.servo(10.4)['mode'],'command_timeout')
        self.assertFalse(any(c.servo(10.4)['velocities']))
        self.assertEqual(c.servo(11)['mode'],'feedback_timeout')

    def test_old_sequences_and_expired_commands_cannot_renew_motion(self):
        c=ArmController()
        self.assertTrue(c.accept(command(),10))
        self.assertFalse(c.accept(command(),10.1))
        cmd=command(2);cmd['valid_until_monotonic_s']=9
        self.assertFalse(c.accept(cmd,10))

    def test_stop_latches_until_explicit_disabled_reset(self):
        c=ArmController();c.feedback_at=10
        cmd=command();cmd['stop']=True;c.accept(cmd,10)
        self.assertEqual(c.servo(10)['mode'],'stop_latched')
        c.accept(command(2),10.01)
        self.assertFalse(any(c.servo(10.01)['velocities']))
        cmd=command(3);cmd.update(reset_stop=True,enabled=False)
        c.accept(cmd,10.02)
        self.assertFalse(c.stop_latched)
        self.assertFalse(any(c.servo(10.02)['velocities']))

    def test_driver_has_independent_deadline_and_rate_limits(self):
        p=ArmPlant()
        servo=dict(velocities=[100]*8,valid_until_monotonic_s=10.1,stop_latched=False)
        p.step(servo,10)
        for q,h,j in zip(p.positions,HOME,JOINTS): self.assertLessEqual(abs(q-h),j['speed']*PERIOD+1e-10)
        q=p.positions[:];p.step(servo,11)
        self.assertEqual(p.positions,q)
        self.assertFalse(any(p.velocities))

    def test_simulated_step_response_tracks_a_target_without_overshoot(self):
        c=ArmController();p=ArmPlant();target=HOME[0]+.55;now=10.0
        for tick in range(70):
            c.positions=p.positions[:];c.feedback_at=now
            cmd=command(tick+1);cmd['positions'][0]=target;cmd['valid_until_monotonic_s']=now+.35
            c.accept(cmd,now);p.step(c.servo(now),now)
            self.assertLessEqual(p.positions[0],target)
            now+=PERIOD
        self.assertLess(abs(p.positions[0]-target),.03)


class PaceTests(unittest.TestCase):
    def run_to(self, goal, paced):
        control, plant, now, sequence, speeds = ArmController(), ArmPlant(), 1., 0, [[0.]*8]
        while max(abs(a-b) for a, b in zip(plant.positions, goal)) > .004:
            now, sequence = now+PERIOD, sequence+1
            control.positions, control.feedback_at = plant.positions[:], now
            control.accept(dict(session_id='a', sequence=sequence, positions=goal, enabled=True, stop=False,
                                reset_stop=False, valid_until_monotonic_s=now+.3, paced=paced), now)
            plant.step(control.servo(now), now)
            speeds.append(plant.velocities)
            self.assertLess(now, 5)
        return speeds, now

    def test_a_paced_arm_stays_within_what_the_bench_motors_can_do(self):
        speeds, _ = self.run_to([HOME[0]-.5, HOME[1]-.4, .5, HOME[3]-.4, *HOME[4:]], True)
        for i, (top, ramp) in enumerate(BENCH_PACE):
            self.assertLessEqual(max(abs(v[i]) for v in speeds), top+1e-9)
            for a, b in zip(speeds, speeds[1:]):
                self.assertLessEqual(max(0, abs(b[i])-abs(a[i])), ramp*PERIOD+1e-6)

    def test_the_simulator_keeps_its_own_speed_otherwise(self):
        goal = [HOME[0]-.5, *HOME[1:]]
        speeds, quick = self.run_to(goal, False)
        self.assertAlmostEqual(max(abs(v[0]) for v in speeds), 2.2)
        self.assertGreater(self.run_to(goal, True)[1], quick)
