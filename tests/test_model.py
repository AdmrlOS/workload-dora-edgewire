import math
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/dora_arm'))
from dora_arm.model import ArmController,ArmPlant,HOME,JOINTS,PERIOD,kinematics,validate_positions


def command(sequence=1,**changes):
    return dict(session_id='operator',sequence=sequence,positions=[.7,*HOME[1:]],enabled=True,
                stop=False,reset_stop=False,valid_until_monotonic_s=10.35,**changes)


class ArmTests(unittest.TestCase):
    def test_rejects_nonfinite_wrong_size_and_outside_limits(self):
        for q in ([],[0]*5,[float('nan')]*6,[True]*6,[50]*6):
            with self.assertRaises(ValueError): validate_positions(q)

    def test_forward_kinematics_matches_vertical_arm(self):
        tip=kinematics([0]*6)[-1]
        self.assertAlmostEqual(tip[0],0)
        self.assertAlmostEqual(tip[2],1.18)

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
        servo=dict(velocities=[100]*6,valid_until_monotonic_s=10.1,stop_latched=False)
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
