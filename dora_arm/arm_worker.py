"""Own one arm bus. JSON lines in, JSON snapshots out. Exits on any doubt about the link.

Only the parent chooses the device. Closing stdin ends the process. Neither that
nor an error releases torque: the motors keep their last command.
"""
import json
import os
import select
import sys
import time

from .serial_port import ArmError
from .travel import Travel
from .servo_bus import BAUDS, ServoBus, ServoPort
from .shoulder import CANable, RATES, Shoulder

COMMAND_SECONDS = .18
WARNING = ' Torque may remain on. Check the arm before reconnecting.'


def connect(bus, path, rate):
    if path == 'demo':
        from .arm_demo import DemoDrive, DemoServos
        return Shoulder(DemoDrive()) if bus == 'can' else ServoBus(DemoServos())
    if rate not in (RATES if bus == 'can' else BAUDS):
        raise ArmError('Unsupported bus rate.')
    return Shoulder(CANable(path, rate)) if bus == 'can' else ServoBus(ServoPort(path, rate))


def run(bus, path, rate, lines=sys.stdin.fileno, out=sys.stdout):
    def say(**message):
        out.write(json.dumps(message, allow_nan=False)+'\n')
        out.flush()

    device = None
    try:
        device = connect(bus, path, rate)
        if bus == 'sts':
            device.scan()
        controls = device if path == 'demo' else Travel(bus, device)
        source, buffer, due, report = lines(), b'', 0, 0
        while True:
            now = time.monotonic()
            if now >= due:
                device.poll()
                due = now+device.poll_seconds
                if now >= report:
                    say(state=controls.snapshot())
                    report = now+.1
            if not select.select([source], [], [], max(0, due-time.monotonic()))[0]:
                continue
            chunk = os.read(source, 65536)
            if not chunk:
                return
            *requests, buffer = (buffer+chunk).split(b'\n')
            for line in requests:
                request = json.loads(line)
                allowed = lambda at=request['at']: 0 <= time.monotonic()-at < COMMAND_SECONDS
                error = controls.command(request['action'], request['id'], request, allowed)
                say(reply=request['seq'], error=error, state=controls.snapshot())
    except ArmError as exc:
        moved = isinstance(device, Shoulder) or bool(device and device.units)
        say(failed=str(exc)+(WARNING if moved else ''))
    finally:
        if device:
            device.close()


if __name__ == '__main__':
    run(sys.argv[1], sys.argv[2], int(sys.argv[3]))
