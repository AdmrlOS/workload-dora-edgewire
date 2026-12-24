"""USB camera selection, V4L2 capture and HTTP fan-out without a device."""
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
from dora_arm.control import ControlGate
from dora_arm.telemetry import Store
from dora_arm.web import create_app


CAMERA = Path('/dev/v4l/by-id/usb-Sonix_Technology_Co.__Ltd._EMEET_SmartCam_C950_A260829001805219-video-index0')
WRIST = Path('/dev/v4l/by-id/usb-Generic_DECXIN1___200901010001-video-index0')
SCENE_PATH, WRIST_PATH = '/camera/scene.mjpg', '/camera/wrist.mjpg'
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

    def test_wrist_selection_recognises_decxin1_and_ov5693_only_when_unique(self):
        generic = Path('/dev/v4l/by-id/usb-UVC_1-video-index0')
        other = Path('/dev/v4l/by-id/usb-OV5693_B-video-index0')
        devices = [CAMERA, generic]
        with (patch.object(scene_camera.sys, 'platform', 'linux'),
              patch.dict(os.environ, GEM_SCENE_CAMERA='auto', GEM_WRIST_CAMERA='auto'),
              patch.object(Path, 'glob', side_effect=lambda pattern: [p for p in devices if p.match(pattern)])):
            self.assertEqual(scene_camera.device('scene'), CAMERA)
            self.assertIsNone(scene_camera.device('wrist'))
            devices.append(other)
            self.assertEqual(scene_camera.device('wrist'), other)
            devices.append(WRIST)
            self.assertIsNone(scene_camera.device('wrist'))
            devices[:] = [CAMERA, WRIST, Path(str(WRIST).replace('index0', 'index1'))]
            self.assertEqual(scene_camera.device('wrist'), WRIST)
            self.assertEqual(scene_camera.device('scene'), CAMERA)
            devices[:] = [CAMERA]
            self.assertIsNone(scene_camera.device('wrist'))
            os.environ['GEM_WRIST_CAMERA'] = str(other)
            self.assertEqual(scene_camera.device('wrist'), other)
            os.environ['GEM_WRIST_CAMERA'] = 'off'
            self.assertIsNone(scene_camera.device('wrist'))

    def test_wrist_path_must_not_alias_scene_node(self):
        with (patch.object(scene_camera.sys, 'platform', 'linux'),
              patch.dict(os.environ, GEM_SCENE_CAMERA='/dev/video2', GEM_WRIST_CAMERA=str(CAMERA)),
              patch.object(Path, 'resolve', return_value=Path('/dev/video2'))):
            self.assertIsNone(scene_camera.device('wrist'))
            self.assertEqual(scene_camera.device('scene'), Path('/dev/video2'))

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

    async def start(self, device=CAMERA, wrist=None):
        self.devices = {'scene': device, 'wrist': wrist}
        self.enterContext(patch.object(scene_camera, 'device', side_effect=self.devices.get))
        self.capture = self.enterContext(patch.object(scene_camera, 'capture', side_effect=self.frames))
        self.unplugged, self.closed = threading.Event(), threading.Event()
        app = web.Application()
        self.state = {}
        self.stream = camera_stream.add_camera_route(app, self.state, 'scene')
        self.wrist = camera_stream.add_camera_route(app, self.state, 'wrist')
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.origin = str(self.client.make_url('/')).rstrip('/')
        if device:
            await self.until(lambda: self.state.get('scene_camera'))
        if wrist:
            await self.until(lambda: self.state.get('wrist_camera'))
        self.capture.assert_not_called()

    def frames(self, path, stop):
        try:
            while not stop.wait(.01):
                if self.unplugged.is_set():
                    raise OSError('unplugged')
                yield JPEG
        finally:
            self.closed.set()

    async def get(self, headers=None, path=SCENE_PATH):
        if headers is None:
            headers = {'Origin': self.origin}
        return await self.client.get(path, headers=headers)

    async def test_rejects_foreign_and_unscoped_requests_before_capture(self):
        await self.start()
        for path in (SCENE_PATH, WRIST_PATH):
            for headers in ({}, {'Origin': 'https://unrelated.example'}, {'Sec-Fetch-Site': 'cross-site'},
                            {'Origin': self.origin, 'Sec-Fetch-Site': 'same-site'}):
                self.assertEqual((await self.get(headers, path)).status, 403)
            self.assertEqual((await self.get(path=path+'?device=other')).status, 400)
            self.assertEqual((await self.client.head(path)).status, 405)
        self.capture.assert_not_called()

    async def test_absent_camera_is_not_advertised(self):
        await self.start(None)
        self.assertEqual((await self.get()).status, 404)
        self.assertFalse(self.state.get('scene_camera'))
        self.capture.assert_not_called()

    async def test_wrist_capture_does_not_satisfy_scene_interlock(self):
        await self.start(wrist=WRIST)
        wrist = await self.get(path=WRIST_PATH)
        self.assertEqual(await wrist.content.readexactly(len(PART)), PART)
        self.assertTrue(self.wrist.live())
        self.assertFalse(self.stream.live())
        scene = await self.get()
        self.assertEqual(await scene.content.readexactly(len(PART)), PART)
        self.assertTrue(self.stream.live())
        self.assertEqual([c.args[0] for c in self.capture.call_args_list], [WRIST, CAMERA])
        scene.close()
        await self.until(lambda: self.stream.task is None)
        self.assertFalse(self.stream.live())
        self.assertEqual(await wrist.content.readexactly(len(PART)), PART)
        self.assertTrue(self.wrist.live())
        wrist.close()

    async def test_proxy_dashboard_receives_both_feeds_while_websocket_remains_live(self):
        devices = {'scene': CAMERA, 'wrist': WRIST}
        headers = {'Host': 'arm.proxy.example', 'Origin': 'https://arm.proxy.example'}

        def frames(path, stop):
            while not stop.wait(.01):
                yield JPEG if path == CAMERA else JPEG.replace(b'test', b'hand')

        store, gate = Store('boot', 'test'), ControlGate()
        with (patch.object(scene_camera, 'device', side_effect=devices.get),
              patch.object(scene_camera, 'capture', side_effect=frames),
              patch.dict(os.environ, GEM_ARM_ADMIRAL='', GEM_ARM_DEMO='', GEM_ARM_TOKEN_FILE='/nonexistent')):
            async with TestClient(TestServer(create_app(store, gate))) as client:
                await self.until(lambda: store.gem.get('scene_camera') and store.gem.get('wrist_camera'))
                ws = await client.ws_connect('/ws', headers=headers)
                state = (await ws.receive_json())['state']['gem']
                self.assertTrue(state['scene_camera'] and state['wrist_camera'])
                scene, wrist = await asyncio.gather(*(client.get(path, headers=headers)
                                                      for path in (SCENE_PATH, WRIST_PATH)))
                self.assertEqual(await scene.content.readexactly(len(PART)), PART)
                self.assertEqual(await wrist.content.readexactly(len(PART)), PART.replace(b'test', b'hand'))
                await ws.send_json({'type': 'ping', 'nonce': 123})
                async with asyncio.timeout(2):
                    while (reply := await ws.receive_json())['type'] != 'pong':
                        pass
                self.assertEqual(reply['nonce'], 123)
                self.assertIsNone(gate.latest())
                scene.close()
                wrist.close()
                await ws.close()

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
        self.devices['scene'] = None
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
