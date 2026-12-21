import math
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/dora_arm'))
from dora_arm.model import ArmController, ArmPlant, HOME, JOINTS, PERIOD, inverse_kinematics, tool_tip
from dora_arm.physics import BallWorld, BALL_HOME, BALL_RADIUS, DROP_ZONE, PICKUP_AREA, APPROACH_HEIGHT, LIFT_HEIGHT, pickup_min_yaw
from dora_arm.control import ControlGate


class PickPlaceTests(unittest.TestCase):
    def test_spawn_ready_pose_and_entire_pickup_area_are_reachable(self):
        self.assertLess(math.dist(tool_tip(HOME)[:2], BALL_HOME[:2]),1e-9)
        self.assertGreaterEqual(tool_tip(HOME)[2],APPROACH_HEIGHT)
        for r in (PICKUP_AREA['inner_radius'],.16,.190,.200,.210,.250,PICKUP_AREA['outer_radius']):
            for yaw in (pickup_min_yaw(r),0,PICKUP_AREA['max_yaw']):
                for z in (.024,.026,.08,APPROACH_HEIGHT,LIFT_HEIGHT):
                    cx,cy=PICKUP_AREA['center']
                    point=[cx+r*math.cos(yaw),cy+r*math.sin(yaw),z]
                    q=inverse_kinematics(point,HOME)
                    self.assertLess(math.dist(tool_tip(q),point),1e-9)
                    self.assertGreater(min(min(v-j['lower'],j['upper']-v) for v,j in zip(q[:-1],JOINTS[:-1])),.01)

    def test_free_ball_stays_recoverable_after_releases_and_wall_bounces(self):
        for position in ([.826,-.826,.3],[-.8,.8,.2],[0,0,.3],[1,0,.24]):
            world=BallWorld();world.position=position[:];world.velocity=[2,-2,0]
            for _ in range(400):
                world.step(HOME,PERIOD)
                x,y=(p-c for p,c in zip(world.position,PICKUP_AREA['center']))
                radius=math.hypot(x,y);yaw=math.atan2(y,x)
                self.assertGreaterEqual(radius,PICKUP_AREA['inner_radius']-1e-12)
                self.assertLessEqual(radius,PICKUP_AREA['outer_radius']+1e-12)
                self.assertGreaterEqual(yaw,pickup_min_yaw(radius)-1e-12)
                self.assertLessEqual(yaw,PICKUP_AREA['max_yaw']+1e-12)
            for z in (.026,APPROACH_HEIGHT,LIFT_HEIGHT):inverse_kinematics([*world.position[:2],z],HOME)
        world=BallWorld();world.position=[.72,0,BALL_RADIUS];world.velocity=[1,0,0];world.step(HOME,PERIOD)
        self.assertLess(world.velocity[0],0,'Outward velocity bounces off the outer tray boundary')

    def test_ik_matches_target_and_rejects_impossible_targets(self):
        for point in ([.14,.1,.024],[.20,.1,.026],[.25,.1,.15],[.125,.215,LIFT_HEIGHT]):
            q=inverse_kinematics(point,HOME)
            self.assertLess(math.dist(tool_tip(q),point),1e-9)
        for point in ([10,0,.2],[.2,.2,-.1],[float('nan'),0,.2],[True,0,.2],[.37,.1,.026],[.14,-.1,.13],[.15,.1,.25],[.15,.1,.023]):
            with self.assertRaises(ValueError): inverse_kinematics(point,HOME)

    def test_gravity_bounce_and_resting_contact(self):
        world=BallWorld();world.position=[*BALL_HOME[:2],.5]
        q=inverse_kinematics([*BALL_HOME[:2],LIFT_HEIGHT],HOME);q[-1]=.06
        minimum=1.0; bounced=False;previous=0
        for _ in range(600):
            world.step(q,PERIOD);minimum=min(minimum,world.position[2])
            bounced |= previous<0<world.velocity[2];previous=world.velocity[2]
        self.assertGreaterEqual(minimum,BALL_RADIUS)
        self.assertTrue(bounced);self.assertEqual(world.position[2],BALL_RADIUS)
        self.assertEqual(world.velocity,[0.0]*3)

    def test_full_controller_driver_grasp_transport_release_cycle(self):
        control,plant,world=ArmController(),ArmPlant(),BallWorld()
        now=10.0;seq=0
        def move(point=None,gap=None):
            nonlocal now,seq
            for _ in range(600):
                control.positions=plant.positions[:];control.feedback_at=now
                positions=plant.positions[:]
                positions[-1]=gap if gap is not None else positions[-1]
                seq+=1
                control.accept(dict(session_id='operator',sequence=seq,positions=positions,
                    enabled=True,stop=False,reset_stop=False,valid_until_monotonic_s=now+.35,
                    cartesian=point is not None,tool_target=point,tool_pitch=3.0),now)
                plant.step(control.servo(now),now);world.step(plant.positions,PERIOD);now+=PERIOD
            if point:self.assertLess(math.dist(tool_tip(plant.positions),point),.012)
        move(gap=.06)
        move([*BALL_HOME[:2],APPROACH_HEIGHT]);move([*BALL_HOME[:2],.026]);move(gap=.035)
        self.assertTrue(world.grasped)
        move([*BALL_HOME[:2],LIFT_HEIGHT]);self.assertGreater(world.position[2],LIFT_HEIGHT-.02)
        move([*DROP_ZONE[:2],LIFT_HEIGHT]);self.assertTrue(world.grasped)
        move(gap=.06)
        self.assertFalse(world.grasped);self.assertTrue(world.placed)
        self.assertLess(math.dist(world.position[:2],DROP_ZONE[:2]),.025)

    def test_closing_away_from_ball_cannot_grasp(self):
        world=BallWorld();q=HOME[:]
        for gap in (.06,.05,.04,.035):q[-1]=gap;world.step(q,PERIOD)
        self.assertFalse(world.grasped)

    def test_cartesian_uses_ownership_freshness_and_limits(self):
        gate=ControlGate(lambda:10.0)
        data=dict(sequence=1,positions=HOME,enabled=True,cartesian=True,tool_target=[*BALL_HOME[:2],APPROACH_HEIGHT])
        with self.assertRaises(ValueError):gate.submit('viewer',data,10.1)
        gate.claim('operator')
        with self.assertRaises(ValueError):gate.submit('operator',data,9)
        gate.submit('operator',data,10.1)
        self.assertTrue(gate.latest()['cartesian'])
        with self.assertRaises(ValueError):gate.submit('operator',dict(data,sequence=2,tool_target=[3,0,0]),10.1)
        # A rejected drag target must still allow an immediate disabled hold.
        gate.submit('operator',dict(data,sequence=3,tool_target=[3,0,0],enabled=False),10.1)
        self.assertFalse(gate.latest()['enabled']);self.assertFalse(gate.latest()['cartesian'])

    def test_reset_is_explicit_and_cannot_enable_motion(self):
        world=BallWorld();world.grasped=True;world.position=[0,0,.8];world.reset(42)
        self.assertEqual(world.position,BALL_HOME);self.assertFalse(world.grasped)
        self.assertEqual(world.reset_sequence,42)
        gate=ControlGate(lambda:10.0);gate.claim('operator')
        with self.assertRaises(ValueError):gate.submit('operator',dict(sequence=1,positions=HOME,enabled=True,reset_scene=True),10.1)
