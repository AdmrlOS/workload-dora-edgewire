"""Same-origin WebSocket controls and feedback; one bounded live state per viewer."""
import asyncio
import json
import os
from urllib.parse import urlencode
from .foxglove import add_foxglove_route
from pathlib import Path
from aiohttp import web, WSMsgType
from .session import ControlSession
from .gem import Skill, from_agent
from .camera_stream import add_camera_route


def create_app(store, gate, web_root='/opt/demo/www', on_metrics=None, on_command=None, feedback_signal=None, captures=None, motor_viewer=None):
    peers, proxied = set(), set()

    def viewer(data):
        # The Admiral HTTP proxy signs its visitors in and forwards to loopback.
        # Its live WebSocket stands in for the realtime peer of the EdgeWire viewer.
        return (motor_viewer and motor_viewer(data)) or any(session.vouches(data) for session in proxied)

    @web.middleware
    async def headers(request, handler):
        response = await handler(request)
        if not response.prepared:
            response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Security-Policy':"default-src 'self'; img-src 'self' http://127.0.0.1:* http://localhost:*; media-src 'self' blob:; connect-src 'self' ws: wss:; object-src 'none'; frame-ancestors 'none'"})
        return response

    app = web.Application(client_max_size=16384, middlewares=[headers])
    # A simulated motor worker can validate its local WebSocket challenge
    # without the EdgeWire UDP service. Physical access still needs that service.
    check_viewer = viewer if motor_viewer or os.getenv('GEM_ARM_DEMO') else None
    skill = Skill(store, gate, on_command, captures, motor_viewer=check_viewer)
    # A live wrist feed can't substitute for a view of the whole workspace.
    skill.scene = add_camera_route(app, skill.state, 'scene')
    skill.wrist = add_camera_route(app, skill.state, 'wrist')
    app.router.add_post('/api/gem',skill.handle)
    app.on_shutdown.append(skill.shutdown)
    app.cleanup_ctx.append(skill.monitor)
    async def state(request):
        value = store.snapshot()
        return web.json_response(value, status=503 if request.path=='/healthz' and not value['healthy'] else 200)

    async def foxglove_links(request):
        url = ('wss://' if request.secure else 'ws://') + request.host + '/foxglove-ws'
        query = urlencode({'ds': 'foxglove-websocket', 'ds.url': url})
        return web.json_response(dict(local=True, available=True, authenticated=False, url=url,
            desktop_url='foxglove://open?' + query, web_url='https://app.foxglove.dev/~/view?' + query,
            message='Open Foxglove to watch this Dora simulation or its recording.'))

    async def transport(request):
        return web.json_response(dict(mode='local', authenticated=False, device_id=None,
            path='Local HTTP/WebSocket', message='Local preview — EdgeWire is not connected',
            source='Workload endpoint; use make run for a verified EdgeWire route'))

    async def asset(request):
        names = {'/':'index.html','/app.js':'app.js','/recording.js':'recording.js','/datagram-transport.js':'datagram-transport.js','/auth-ui.js':'auth-ui.js','/foxglove-client.js':'foxglove-client.js','/fulfilment.js':'fulfilment.js','/gem-policy.js':'gem-policy.js','/teleop.js':'teleop.js','/arm-motors.js':'arm-motors.js','/arm-encoders.js':'arm-encoders.js','/gem-handoff.js':'gem-handoff.js','/cameras.js':'cameras.js','/gem.bin':'gem.bin','/gem-credits.txt':'gem-credits.txt','/arm-gl.js':'arm-gl.js','/style.css':'style.css','/foxglove.html':'foxglove.html','/dora-logo.svg':'dora-logo.svg','/admiral-logo-ink.svg':'admiral-logo-ink.svg','/admiral-icon.svg':'admiral-icon.svg','/Archivo.woff2':'Archivo.woff2','/IBMPlexMono-Regular.woff2':'IBMPlexMono-Regular.woff2','/paper-tile.webp':'paper-tile.webp'}
        return web.FileResponse(Path(web_root)/names[request.path])

    async def layout(request):
        return web.FileResponse(Path(web_root).parent/'foxglove'/'arm-observability.json',
            headers={'Content-Disposition':'attachment; filename=dora-arm-foxglove.json'})

    async def socket(request):
        origin = request.headers.get('Origin')
        if origin != 'http://'+request.host and origin != 'https://'+request.host:
            raise web.HTTPForbidden(text='A same-origin browser connection is required')
        if len(peers)>=8: raise web.HTTPServiceUnavailable(text='Viewer limit reached')
        ws = web.WebSocketResponse(heartbeat=2, max_msg_size=16384, compress=False)
        await ws.prepare(request)
        peers.add(ws)
        session = ControlSession(store, gate, on_command, on_metrics, captures=captures)
        if skill.arm.demo or from_agent(request): proxied.add(session)

        async def publish():
            while not ws.closed:
                frame = session.state()
                await asyncio.wait_for(ws.send_str(json.dumps(frame,allow_nan=False,separators=(',',':'))),timeout=0.4)
                await asyncio.sleep(0.1)

        async def publish_feedback():
            while not ws.closed:
                await feedback_signal.wait()
                feedback_signal.clear()
                frame = store.feedback_snapshot()
                if frame['feedback']:
                    await asyncio.wait_for(ws.send_json(frame,dumps=lambda v:json.dumps(v,allow_nan=False,separators=(',',':'))),timeout=0.2)

        sender = asyncio.create_task(publish())
        fast_sender = asyncio.create_task(publish_feedback()) if feedback_signal is not None else None
        # A blocked sender closes its socket so its operator lease cannot stay live.
        def sender_done(task):
            if not task.cancelled() and task.exception() is not None:
                asyncio.create_task(ws.close(code=1013,message=b'Feedback stalled'))
        sender.add_done_callback(sender_done)
        if fast_sender: fast_sender.add_done_callback(sender_done)
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT: continue
                data = None
                try:
                    data = json.loads(message.data)
                    response = session.handle(data)
                    if response is not None: await ws.send_json(response)
                except (ValueError,TypeError,OverflowError) as error:
                    await ws.send_json(dict(type='error',message=str(error),sequence=data.get('sequence') if isinstance(data,dict) else None))
        finally:
            proxied.discard(session)
            session.close()
            tasks=[sender]+([fast_sender] if fast_sender else [])
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            peers.discard(ws)
        return ws

    async def close(app):
        await asyncio.gather(*(ws.close(code=1001,message=b'Workload shutting down') for ws in list(peers)))
    app.on_shutdown.append(close)
    app.router.add_get('/foxglove-layout.json',layout)
    app.router.add_get('/ws',socket)
    app.router.add_get('/viewer/transport',transport)
    app.router.add_get('/viewer/foxglove',foxglove_links)
    add_foxglove_route(app, store, '/foxglove-ws')
    for path in ('/api/state','/healthz'): app.router.add_get(path,state)
    for path in ('/','/app.js','/recording.js','/datagram-transport.js','/auth-ui.js','/foxglove-client.js','/fulfilment.js','/gem-policy.js','/teleop.js','/arm-motors.js','/arm-encoders.js','/gem-handoff.js','/cameras.js','/arm-gl.js','/gem.bin','/gem-credits.txt','/style.css','/foxglove.html','/dora-logo.svg','/admiral-logo-ink.svg','/admiral-icon.svg','/Archivo.woff2','/IBMPlexMono-Regular.woff2','/paper-tile.webp'): app.router.add_get(path,asset)
    return app
