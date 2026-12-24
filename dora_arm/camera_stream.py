"""Share one on-demand capture per camera across a bounded number of HTTP viewers."""
import asyncio
from contextlib import closing
import logging
import threading
import time

from aiohttp import web
from . import scene_camera


class CameraStream:
    def __init__(self, state, role):
        self.state = state
        self.role = role
        self.key = role + '_camera'
        self.readers = set()
        self.task = None
        self.stop = None
        self.last_frame = -float('inf')

    async def discover(self, app):
        # Keep the real panel selected once detected, even on unplug.
        async def detect():
            while not self.state.get(self.key):
                if await asyncio.to_thread(scene_camera.device, self.role) is not None:
                    self.state[self.key] = True
                    return
                await asyncio.sleep(3)
        monitor = asyncio.create_task(detect())
        try:
            yield
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    def live(self):
        return bool(self.readers) and time.monotonic() - self.last_frame < .75

    def _publish(self, frame, acquired=-float('inf')):
        # Slow viewers skip old images. No video bytes enter state/datagrams.
        if frame and time.monotonic()-acquired > .5:
            return
        self.last_frame = acquired
        for reader in self.readers:
            if reader.full():
                reader.get_nowait()
            reader.put_nowait(frame)

    def _run(self, loop, path, stop):
        try:
            with closing(scene_camera.capture(path, stop)) as frames:
                due = 0
                for frame in frames:
                    if time.monotonic() >= due:
                        due = time.monotonic() + .09
                        loop.call_soon_threadsafe(self._publish, frame, time.monotonic())
        except (OSError, ValueError) as exc:
            logging.warning('%s camera unavailable: %s', self.role, exc)
        finally:
            loop.call_soon_threadsafe(self._publish, None)

    def _finished(self, task):
        # The final HTTP handler can itself be cancelled during shutdown.
        if task is self.task and not self.readers:
            self.task = None

    async def shutdown(self, app):
        if self.task:
            self.stop.set()
            await self.task

    async def handle(self, request):
        origin = request.headers.get('Origin')
        site = request.headers.get('Sec-Fetch-Site')
        if ((site and site != 'same-origin') or (not site and not origin)
                or origin and origin not in ('http://'+request.host, 'https://'+request.host)):
            raise web.HTTPForbidden()
        if request.query_string:
            raise web.HTTPBadRequest()
        path = await asyncio.to_thread(scene_camera.device, self.role)
        if not path:
            if self.state.get(self.key):
                raise web.HTTPServiceUnavailable()
            raise web.HTTPNotFound()
        if len(self.readers) >= 4 or self.task and (self.task.done() or self.stop.is_set()):
            raise web.HTTPServiceUnavailable()
        reader = asyncio.Queue(maxsize=1)
        self.readers.add(reader)
        if not self.task:
            self.stop = threading.Event()
            self.task = asyncio.create_task(asyncio.to_thread(self._run, asyncio.get_running_loop(), path, self.stop))
            self.task.add_done_callback(self._finished)
        response = web.StreamResponse(headers={
            'Content-Type': 'multipart/x-mixed-replace; boundary=frame',
            'Cache-Control': 'no-store', 'Cross-Origin-Resource-Policy': 'same-origin',
            'X-Content-Type-Options': 'nosniff'})
        try:
            while True:
                data = await asyncio.wait_for(reader.get(), 3)
                if not data:
                    break
                async with asyncio.timeout(1):
                    if not response.prepared:
                        await response.prepare(request)
                    part = b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n' % len(data)
                    await response.write(part + data + b'\r\n')
        except (TimeoutError, ConnectionError):
            pass
        finally:
            self.readers.discard(reader)
            if not self.readers:
                self.stop.set()
                task = self.task
                await asyncio.shield(task)
                self._finished(task)
        if not response.prepared:
            raise web.HTTPServiceUnavailable()
        return response


def add_camera_route(app, state, role):
    stream = CameraStream(state, role)
    app.router.add_get(f'/camera/{role}.mjpg', stream.handle, allow_head=False)
    app.cleanup_ctx.append(stream.discover)
    app.on_shutdown.append(stream.shutdown)
    return stream
