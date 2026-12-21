"""Apply servo targets and publish the simulated driver's measurements."""

from collections import deque
import os
import time

from dora import Node

from dora_arm.blocks import BlockWorld
from dora_arm.messages import publish, read
from dora_arm.model import ArmPlant, tool_tip
from dora_arm.physics import BALL_RADIUS, BallWorld


class Simulator:
    def __init__(self):
        self.arm = ArmPlant()
        self.ball = BallWorld()
        self.last_step = time.monotonic()
        self.blocks = None
        self.revision = 0
        self.chaos_session = None
        # At 200 Hz this covers the whole freshness window even if every
        # tick is a distinct action and an earlier servo is repeated.
        self.scene_keys = deque(maxlen=128)
        self.applied_key = None
        self.applied_at = 0.0

    def shuffle(self, sequence):
        self.revision += 1
        self.blocks = BlockWorld(sequence, self.revision)

    def step(self, servo, now):
        dt = max(0.0, now - self.last_step)
        self.last_step = now
        live = now < servo["valid_until_monotonic_s"]
        self.arm.step(servo, now, dt)
        key = (servo["session_id"], servo["sequence"])
        if key != self.applied_key:
            self.applied_key, self.applied_at = key, now
        action = servo.get("block_action")
        if (live and servo["mode"] == "holding" and not servo["stop_latched"]
                and (servo["reset_scene"] or action) and key not in self.scene_keys):
            self.scene_keys.append(key)
            if action == "shuffle":
                self.shuffle(servo["sequence"])
            elif action == "ball" or servo["reset_scene"]:
                self.blocks = None
                self.ball.reset(servo["sequence"], randomize=servo.get("random_ball", False))
            elif self.blocks and action in ("miss", "nudge", "chaos"):
                self.blocks.fault(action, servo["sequence"], servo.get("block_id"))
                self.chaos_session = servo["session_id"] if action == "chaos" else None
        if self.blocks and servo["session_id"] != self.chaos_session:
            self.blocks.chaos = False  # Ends with the task, however that task ended.
        world = self.blocks if self.blocks else self.ball
        world.step(self.arm.positions, dt)

        received = servo["bridge_received_monotonic_s"]
        processed = servo["controller_processed_monotonic_s"]
        pipeline = None
        if received > 0 and processed >= received and self.applied_at >= processed:
            pipeline = {
                "bridge_to_controller_ms": (processed - received) * 1000,
                "controller_to_driver_ms": (self.applied_at - processed) * 1000,
                "device_processing_ms": (self.applied_at - received) * 1000,
            }
        mode = servo["mode"] if live else "driver_timeout"
        if self.arm.workspace_limited:
            mode = "workspace_limit"
        return {
            "monotonic_s": now,
            "feedback": {
                "positions": self.arm.positions,
                "velocities": self.arm.velocities,
                "tool": tool_tip(self.arm.positions),
                "session_id": servo["session_id"],
                "applied_sequence": servo["sequence"],
                "tick": self.arm.tick,
                "mode": mode,
                "stop_latched": servo["stop_latched"],
                "workspace_limited": self.arm.workspace_limited,
                "pipeline": pipeline,
                **({"blocks": self.blocks.sample()} if self.blocks else {}),
                "ball": {
                    "p": self.ball.position,
                    "r": BALL_RADIUS,
                    "held": self.ball.grasped,
                    "placed": self.ball.placed,
                    "reset": self.ball.reset_sequence,
                    "randomized": self.ball.randomized,
                },
            },
            "ball_velocity": self.ball.velocity,
            "controller_status": {
                name: servo[name]
                for name in ("mode", "session_id", "sequence", "stop_latched", "velocities")
            },
        }


def main():
    node = Node()
    simulator = Simulator()
    if os.environ.get("GEM_INITIAL_SCENE") == "blocks":
        simulator.shuffle(0)
    for event in node:
        if event["type"] == "STOP":
            return
        if event["type"] == "INPUT_CLOSED":
            raise RuntimeError(f"Dora input closed: {event['id']}")
        if event["type"] == "INPUT" and event["id"] == "servo":
            publish(node, "measurement", simulator.step(read(event), time.monotonic()))


if __name__ == "__main__":
    main()
