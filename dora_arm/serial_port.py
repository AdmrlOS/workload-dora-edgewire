"""Exclusive raw access to the arm's two USB serial adapters, found by USB identity."""
import errno
import fcntl
import math
import os
from pathlib import Path
import select
import stat
import termios
import time

# CANable 2 running SLCAN firmware b158aa7, and WCH chips as on the Waveshare
# Bus Servo Adapter (A). Many ESP32 boards use the same WCH chips and look identical
# here. Nothing is opened until the operator connects, and never if two match.
ADAPTERS = dict(can=('16d0', '117e', 'CANable2 b158aa7'), sts=('1a86', None, ''))


class ArmError(ValueError):
    """A message the operator can act on."""


def find(bus, sysfs='/sys/class/tty'):
    """Return the /dev paths of the connected adapters for one bus."""
    vendor, product, name = ADAPTERS[bus]
    found = []
    for tty in sorted([*Path(sysfs).glob('ttyACM*'), *Path(sysfs).glob('ttyUSB*')]):
        for folder in (tty/'device').resolve().parents:
            if (folder/'idVendor').is_file():
                read = lambda key: (folder/key).read_text().strip() if (folder/key).is_file() else ''
                if (read('idVendor') == vendor and product in (None, read('idProduct'))
                        and read('product').startswith(name)):
                    found.append('/dev/'+tty.name)
                break
    return found


class Port:
    def __init__(self, path, baud):
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError as exc:
            hint = ' Restart the workload to grant serial access.' if exc.errno == errno.EACCES else ''
            raise ArmError(f'Cannot open {path} ({exc.strerror}).{hint}') from exc
        self.fd = fd
        try:
            if not stat.S_ISCHR(os.fstat(fd).st_mode) or not os.isatty(fd):
                raise ArmError('The adapter is not a serial terminal.')
            speed = getattr(termios, f'B{baud}', None)
            if speed is None:
                raise ArmError('Unsupported serial baud rate.')
            fcntl.ioctl(fd, termios.TIOCEXCL)
            control = termios.tcgetattr(fd)[6]
            control[termios.VMIN], control[termios.VTIME] = 1, 0
            termios.tcsetattr(fd, termios.TCSANOW, [
                0, 0, termios.CS8 | termios.CLOCAL | termios.CREAD, 0, speed, speed, control])
            if termios.tcgetattr(fd)[4:6] != [speed, speed]:
                raise ArmError(f'The adapter did not accept {baud} baud.')
            self.flush()
        except (OSError, termios.error) as exc:
            self.close()
            raise ArmError('Cannot configure the serial adapter.') from exc
        except ArmError:
            self.close()
            raise

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def flush(self):
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def ready(self, event, deadline, immediate=False):
        if self.fd < 0:
            raise ArmError('The serial port is closed.')
        remaining = deadline-time.monotonic()
        if remaining <= 0 and not immediate:
            return False
        poller = select.poll()
        poller.register(self.fd, event)
        events = poller.poll(max(0, math.ceil(remaining*1000)))
        if events and events[0][1] & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
            raise ArmError('USB serial link lost. Check the cable and reconnect.')
        return bool(events)

    def write(self, data, seconds=.1):
        """Send once. A partial write continues from its unsent suffix and is never restarted."""
        deadline = time.monotonic()+seconds
        while data:
            if not self.ready(select.POLLOUT, deadline):
                raise ArmError('Serial write timed out. Delivery is uncertain.')
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                continue
            except OSError as exc:
                raise ArmError('Serial write failed. Delivery is uncertain.') from exc

    def read(self, deadline, immediate=False):
        """Return some bytes, or none at the deadline."""
        while self.ready(select.POLLIN, deadline, immediate):
            try:
                data = os.read(self.fd, 2048)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise ArmError('Serial read failed.') from exc
            if not data:
                raise ArmError('USB serial link closed.')
            return data
        return b''
