"""Verify native looping replay through the viewer and an independent Foxglove client."""
import argparse
import asyncio
import json
import math
import secrets
import struct

from aiohttp import ClientSession, WSMsgType


async def exercise(url):
    async with ClientSession() as http:
        metadata = await (await http.get(url + '/viewer/foxglove')).json()
        async with http.ws_connect(metadata['url'], protocols=['foxglove.websocket.v1']) as fox, \
                   http.ws_connect(url + '/ws', headers={'Origin': url}) as ws:
            state = {}
            measured = {}
            observed = []
            latest = {}
            token = None
            errors = []
            owned = False

            async def collect_web():
                nonlocal state, latest, token, owned
                async for msg in ws:
                    packet = json.loads(msg.data)
                    kind = packet.get('type')
                    if kind == 'state':
                        state, token = packet['state'], packet['freshness_token']
                        owned = packet['operator']['owned']
                    elif kind == 'claimed':
                        owned = True
                    elif kind == 'error':
                        errors.append(packet['message'])
                    elif kind == 'feedback':
                        latest = packet['feedback']
                        if not latest['replayed']:
                            measured[latest['source_tick']] = latest['positions']

            async def collect_foxglove():
                async for msg in fox:
                    if msg.type == WSMsgType.TEXT:
                        data = msg.json()
                        if data['op'] == 'advertise':
                            channel = next(c for c in data['channels'] if c['topic'] == '/arm/feedback')
                            await fox.send_json(dict(op='subscribe', subscriptions=[dict(id=1, channelId=channel['id'])]))
                    elif msg.type == WSMsgType.BINARY:
                        op, sub, _ = struct.unpack_from('<BIQ', msg.data)
                        if op == 1 and sub == 1:
                            feedback = json.loads(msg.data[13:])
                            if feedback.get('replayed'):
                                observed.append(feedback)

            async def wait(predicate):
                async with asyncio.timeout(8):
                    while not predicate():
                        if errors:
                            raise AssertionError(errors[0])
                        await asyncio.sleep(.005)

            async def capture(action, next_mode):
                request_id = secrets.token_hex(8)
                await ws.send_json(dict(type='recording', action=action, request_id=request_id, freshness_token=token))
                await wait(lambda: state.get('recording', {}).get('request_id') == request_id
                           and state['recording']['mode'] == next_mode)

            tasks = [asyncio.create_task(job()) for job in (collect_web, collect_foxglove)]
            try:
                await wait(lambda: state.get('healthy') and latest.get('positions'))
                if state['recording']['mode'] != 'idle':
                    await capture('stop', 'idle')
                await ws.send_json(dict(type='claim', take_idle=True))
                await wait(lambda: owned)
                await capture('record', 'recording')
                joints = list(latest['positions'])
                start = joints[0]
                joints[0] += .20 if start < 2.5 else -.20
                seq = 0
                for _ in range(19):
                    seq += 1
                    await ws.send_json(dict(type='target', sequence=seq, positions=joints,
                                            enabled=True, freshness_token=token))
                    await asyncio.sleep(.025)
                await ws.send_json(dict(type='target', sequence=seq+1, positions=joints, enabled=False, freshness_token=token))
                await capture('stop', 'idle')
                take = state['recording'].copy()
                assert take['samples'] > 30 and take['duration_ms'] > 350, take
                live_end = latest['positions'][0]
                assert abs(live_end - start) > .12, (start, live_end)
                await capture('replay', 'replaying')
                await wait(lambda: len(observed) >= 20 and
                           sum(b['source_tick'] < a['source_tick'] for a, b in zip(observed, observed[1:])) >= 2)
                # Foxglove republishes the recorded measurements under a fresh delivery timestamp.
                matches = [f for f in observed if f['source_tick'] in measured]
                assert len(matches) >= 10, len(matches)
                assert all(math.dist(f['positions'], measured[f['source_tick']]) < 1e-9 for f in matches)
                assert sum(b['source_tick'] < a['source_tick'] for a, b in zip(observed, observed[1:])) >= 2
                assert all(a['tick'] < b['tick'] for a, b in zip(observed, observed[1:]))
                assert max(f['positions'][0] for f in matches) - min(f['positions'][0] for f in matches) > .10
                await capture('stop', 'idle')
                await wait(lambda: not latest['replayed'])
                assert abs(latest['positions'][0] - live_end) < .02
                return dict(samples=take['samples'], duration_ms=take['duration_ms'],
                            matched_foxglove_samples=len(matches), verified_loops=2, live_after_stop=True)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', nargs='?', default='http://127.0.0.1:8080')
    print(json.dumps(asyncio.run(exercise(parser.parse_args().url.rstrip('/'))), indent=2))
