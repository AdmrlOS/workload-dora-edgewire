"""Select the scene and wrist USB cameras and read their Linux V4L2 MJPEG.

No image conversion, recording, or connection to the motion controller.
"""
from contextlib import ExitStack
import fcntl
import mmap
import os
from pathlib import Path
import select
import struct
import sys
import time

MAX_JPEG = 2 * 1024 * 1024
WIDTH, HEIGHT = 1280, 720
# Single-planar, 64-bit Linux videodev2.h ABI (Jetson aarch64 and x86_64).
SET_FORMAT, REQUEST_BUFFERS, QUERY_BUFFER = 0xc0d05605, 0xc0145608, 0xc0585609
QUEUE, DEQUEUE, STREAM_ON, STREAM_OFF = 0xc058560f, 0xc0585611, 0x40045612, 0x40045613
CAPTURE, MMAP = 1, 1


def _scene_device():
    selected = os.getenv('GEM_SCENE_CAMERA', 'auto')
    if selected == 'off':
        return None
    if selected != 'auto':
        return Path(selected)
    paths = list(Path('/dev/v4l/by-id').glob('*EMEET_SmartCam_C950*-video-index0'))
    return paths[0] if len(paths) == 1 else None


def device(role='scene'):
    """Prefer stable camera IDs. Never infer a role from /dev/videoN order."""
    if sys.platform != 'linux' or struct.calcsize('P') != 8:
        return None
    if role == 'scene':
        return _scene_device()
    if role != 'wrist':
        raise ValueError('Unknown camera role')
    selected = os.getenv('GEM_WRIST_CAMERA', 'auto')
    if selected == 'off':
        return None
    scene = _scene_device()
    scene_node = scene.resolve() if scene else None
    if selected != 'auto':
        wrist = Path(selected)
        return wrist if wrist.resolve() != scene_node else None

    # The Orin's wrist camera identifies its USB module as DECXIN1.
    # Avoid opening an unrelated webcam merely because it is the only other one.
    devices = [p for p in Path('/dev/v4l/by-id').glob('usb-*-video-index0')
               if ('decxin1' in p.name.lower() or 'ov5693' in p.name.lower())
               and p.resolve() != scene_node]
    return devices[0] if len(devices) == 1 else None


def _buffer(index=0):
    # struct v4l2_buffer has a timeval and a union with pointer alignment.
    buf = bytearray(88)
    struct.pack_into('II', buf, 0, index, CAPTURE)
    struct.pack_into('I', buf, 60, MMAP)
    return buf


def capture(path, stopped):
    """Yield new complete JPEGs only. The caller closes the generator on exit."""
    with ExitStack() as stack:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        stack.callback(os.close, fd)
        fmt = bytearray(208)
        struct.pack_into('I4xII4s', fmt, 0, CAPTURE, WIDTH, HEIGHT, b'MJPG')
        fcntl.ioctl(fd, SET_FORMAT, fmt)
        if fmt[16:20] != b'MJPG':
            raise OSError('Camera does not provide MJPEG')
        request = bytearray(struct.pack('IIIII', 3, CAPTURE, MMAP, 0, 0))
        fcntl.ioctl(fd, REQUEST_BUFFERS, request)
        count, = struct.unpack_from('I', request)
        if not 2 <= count <= 8:
            raise OSError('Camera buffers unavailable')
        maps = []
        for i in range(count):
            buf = _buffer(i)
            fcntl.ioctl(fd, QUERY_BUFFER, buf)
            offset, length = struct.unpack_from('I4xI', buf, 64)
            maps.append(stack.enter_context(mmap.mmap(fd, length, offset=offset)))
            fcntl.ioctl(fd, QUEUE, buf)
        kind = struct.pack('I', CAPTURE)
        fcntl.ioctl(fd, STREAM_ON, kind)
        stack.callback(fcntl.ioctl, fd, STREAM_OFF, kind)
        last = time.monotonic()
        while not stopped.is_set():
            if time.monotonic() - last > 2:
                raise OSError('Camera stopped delivering frames')
            if not select.select([fd], [], [], .2)[0]:
                continue
            buf = _buffer()
            try:
                fcntl.ioctl(fd, DEQUEUE, buf)
            except BlockingIOError:
                continue
            index, _, size, flags = struct.unpack_from('IIII', buf)
            if index >= count:
                raise OSError('Invalid camera buffer')
            # Reject V4L2_BUF_FLAG_ERROR and stale queued frames after a stall.
            sec, usec = struct.unpack_from('qq', buf, 24)
            stale = flags & 0xe000 == 0x2000 and time.monotonic() - (sec + usec/1e6) > .5
            data = b''
            if not stale and not flags & 0x40 and 4 <= size <= min(len(maps[index]), MAX_JPEG):
                data = maps[index][:size]
            fcntl.ioctl(fd, QUEUE, buf)
            # The C950 zero-pads each JPEG to the next eight-byte boundary.
            # Reject missing end markers and non-padding trailers.
            data = data.rstrip(b'\0')
            if data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'):
                last = time.monotonic()
                yield data
