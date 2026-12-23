"""Scene camera selection, V4L2 capture and HTTP fan-out without a device."""
import asyncio
from contextlib import nullcontext
import os
from pathlib import Path
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from dora_arm import camera_stream, scene_camera


CAMERA = Path('/dev/v4l/by-id/usb-EMEET_SmartCam_C950_A-video-index0')
JPEG = b'\xff\xd8test\xff\xd9'
PART = b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 8\r\n\r\n' + JPEG + b'\r\n'


class CameraTests(unittest.TestCase):
    def test_unsupported_hosts_and_disabled_camera_do_not_probe_devices(self):
        with patch.object(Path, 'glob') as glob, patch.dict(os.environ, GEM_SCENE_CAMERA='auto'):
            with patch.object(scene_camera.sys, 'platform', 'darwin'):
                self.assertIsNone(scene_camera.device())
            with patch.object(scene_camera.sys, 'platform', 'linux'):
                with patch.object(scene_camera.struct, 'calcsize', return_value=4):
                    self.assertIsNone(scene_camera.device())
                os.environ['GEM_SCENE_CAMERA'] = 'off'
                self.assertIsNone(scene_camera.device())
            glob.assert_not_called()

    def test_only_one_matching_scene_camera_is_selected_unless_explicit(self):
        with (patch.object(scene_camera.sys, 'platform', 'linux'),
              patch.dict(os.environ, GEM_SCENE_CAMERA='auto'),
              patch.object(Path, 'glob') as glob):
            glob.return_value = []
            self.assertIsNone(scene_camera.device())
            glob.return_value = [CAMERA]
            self.assertEqual(scene_camera.device(), CAMERA)
            glob.assert_called_with('*EMEET_SmartCam_C950*-video-index0')
            glob.return_value = [CAMERA, Path('/dev/second')]
            self.assertIsNone(scene_camera.device())
            os.environ['GEM_SCENE_CAMERA'] = '/dev/video6'
            self.assertEqual(scene_camera.device(), Path('/dev/video6'))

    def test_capture_requeues_invalid_and_stale_buffers_and_always_stops(self):
        cam = scene_camera
        # Simulate driver-owned MMAP storage and V4L2 completion records.
        memory = bytearray(64)
        frames = iter([(JPEG, 0x40, 100), (JPEG, 0x2000, 98),
                       (b'\xff\xd8cut', 0, 100), (JPEG+b'bad', 0, 100),
                       *((JPEG+bytes(padding), 0x2000, 100) for padding in range(8))])
        calls = []

        def ioctl(fd, op, buf):
            calls.append(op)
            if op == cam.QUERY_BUFFER:
                struct.pack_into('I4xI', buf, 64, 0, len(memory))
            elif op == cam.DEQUEUE:
                data, flags, seconds = next(frames)
                memory[:len(data)] = data
                struct.pack_into('IIII', buf, 0, 0, cam.CAPTURE, len(data), flags)
                struct.pack_into('qq', buf, 24, seconds, 0)

        with (patch.object(cam.os, 'open', return_value=123),
              patch.object(cam.os, 'close') as close,
              patch.object(cam.fcntl, 'ioctl', side_effect=ioctl),
              patch.object(cam.mmap, 'mmap', side_effect=lambda *a, **kw: nullcontext(memory)),
              patch.object(cam.select, 'select', return_value=([123], [], [])),
              patch.object(cam, 'time', Mock(monotonic=lambda: 100.0))):
            stopped = threading.Event()
            capture = cam.capture(CAMERA, stopped)
            for _ in range(8):
                self.assertEqual(next(capture), JPEG)
            stopped.set()
            self.assertEqual(list(capture), [])
            self.assertEqual(calls.count(cam.DEQUEUE), 12)
            self.assertEqual(calls.count(cam.QUEUE), 3+12)
            self.assertEqual(calls[-1], cam.STREAM_OFF)
            close.assert_called_once_with(123)


class SceneStreamTests(unittest.IsolatedAsyncioTestCase):
    async def until(self, ready):
        async with asyncio.timeout(2):
            while not ready():
                await asyncio.sleep(.01)

    async def start(self, device=CAMERA):
        self.device = self.enterContext(patch.object(scene_camera, 'device', return_value=device))
        self.capture = self.enterContext(patch.object(scene_camera, 'capture', side_effect=self.frames))
        self.unplugged, self.closed = threading.Event(), threading.Event()
        app = web.Application()
        self.state = {}
        self.stream = camera_stream.add_scene_route(app, self.state)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.origin = str(self.client.make_url('/')).rstrip('/')
        if device:
            await self.until(lambda: self.state.get('scene_camera'))
        self.capture.assert_not_called()

    def frames(self, path, stop):
        try:
            while not stop.wait(.01):
                if self.unplugged.is_set():
                    raise OSError('unplugged')
                yield JPEG
        finally:
            self.closed.set()

    async def get(self, headers=None):
        if headers is None:
            headers = {'Origin': self.origin}
        return await self.client.get(camera_stream.PATH, headers=headers)

    async def test_rejects_foreign_and_unscoped_requests_before_capture(self):
        await self.start()
        for headers in ({}, {'Origin': 'https://unrelated.example'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'Origin': self.origin, 'Sec-Fetch-Site': 'same-site'}):
            self.assertEqual((await self.get(headers)).status, 403)
        response = await self.client.get(camera_stream.PATH+'?device=other', headers={'Origin': self.origin})
        self.assertEqual(response.status, 400)
        self.assertEqual((await self.client.head(camera_stream.PATH)).status, 405)
        self.capture.assert_not_called()

    async def test_absent_camera_is_not_advertised(self):
        await self.start(None)
        self.assertEqual((await self.get()).status, 404)
        self.assertFalse(self.state.get('scene_camera'))
        self.capture.assert_not_called()

    async def test_two_readers_share_capture_until_last_disconnect_and_can_reopen(self):
        await self.start()
        first = await self.get()
        second = await self.get({'Sec-Fetch-Site': 'same-origin'})
        for response in (first, second):
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers['Content-Type'], 'multipart/x-mixed-replace; boundary=frame')
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(response.headers['Cross-Origin-Resource-Policy'], 'same-origin')
            self.assertEqual(await response.content.readexactly(len(PART)), PART)
        stop = self.stream.stop
        self.capture.assert_called_once_with(CAMERA, stop)
        self.assertEqual(self.state, {'scene_camera': True})
        first.close()
        await self.until(lambda: len(self.stream.readers) == 1)
        self.assertFalse(stop.is_set())
        self.assertEqual(await second.content.readexactly(len(PART)), PART)
        second.close()
        await self.until(lambda: self.stream.task is None)
        self.assertTrue(stop.is_set())
        self.assertTrue(self.closed.is_set())
        self.assertFalse(self.stream.readers)
        again = await self.get()
        self.assertEqual(again.status, 200)
        self.assertEqual(self.capture.call_count, 2)
        again.close()

    async def test_unplug_ends_live_feed_and_preserves_physical_selection(self):
        await self.start()
        response = await self.get()
        self.assertEqual(await response.content.readexactly(len(PART)), PART)
        with self.assertLogs(level='WARNING'):
            self.unplugged.set()
            await self.until(lambda: self.stream.task is None)
        # A slow reader may already have complete images in the HTTP buffer.
        await response.read()
        self.assertTrue(response.content.at_eof())
        self.assertTrue(self.closed.is_set())
        self.device.return_value = None
        self.assertEqual((await self.get()).status, 503)
        self.assertTrue(self.state['scene_camera'])

    async def test_camera_failing_before_first_frame_returns_service_unavailable(self):
        await self.start()
        self.unplugged.set()
        with self.assertLogs(level='WARNING'):
            self.assertEqual((await self.get()).status, 503)
        self.assertTrue(self.closed.is_set())
        self.assertFalse(self.stream.readers)
        self.assertIsNone(self.stream.task)
