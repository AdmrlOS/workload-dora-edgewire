"""Turn fresh teleoperation commands and measured pose into servo targets."""

import logging
import time

from dora import Node

from dora_arm.messages import publish, read
from dora_arm.model import ArmController


def main():
    node = Node()
    controller = ArmController()
    for event in node:
        if event["type"] == "STOP":
            return
        if event["type"] == "INPUT_CLOSED":
            raise RuntimeError(f"Dora input closed: {event['id']}")
        if event["type"] != "INPUT":
            continue

        now = time.monotonic()
        match event["id"]:
            case "command":
                command = read(event)
                if command is None:
                    controller.command = None
                else:
                    try:
                        controller.accept(command, now)
                    except ValueError as error:
                        logging.warning("Rejected arm target: %s", error)
            case "measurement":
                measurement = read(event)
                controller.positions = measurement["feedback"]["positions"]
                controller.feedback_at = measurement["monotonic_s"]
            case "tick":
                publish(node, "servo", controller.servo(now))


if __name__ == "__main__":
    main()
