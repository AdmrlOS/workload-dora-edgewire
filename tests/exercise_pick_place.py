#!/usr/bin/env python3
"""Exercise real Dora tool IK, gripper contact and ball physics through the viewer."""
import asyncio
import json
import math
import sys
import time
from aiohttp import ClientSession


async def exercise(url, *, prepare_only=False):
    latest={};scene={};token=None;session=None;sequence=0;frames=0;error=None
    async with ClientSession() as client:
        async with client.ws_connect(url.rstrip('/')+'/ws',headers={'Origin':url.rstrip('/')}) as ws:
            async def read():
                nonlocal latest,scene,token,session,frames,error
                async for message in ws:
                    value=json.loads(message.data)
                    if value['type']=='state':
                        token=value['freshness_token'];session=value['session_id']
                        if value['state']['arm'].get('simulated') is not True:
                            error = 'A simulated arm is required'
                            return
                        scene=value['state']['arm']['scene']
                        latest=value['state']['observations'].get('arm/feedback',latest)
                    elif value['type']=='feedback':latest=value['feedback'];frames+=1
                    elif value['type']=='error':error=value['message']
            reader=asyncio.create_task(read())
            async def wait(predicate,timeout=8):
                until=time.monotonic()+timeout
                while time.monotonic()<until:
                    if error:raise AssertionError(error)
                    if predicate():return
                    await asyncio.sleep(.01)
                raise AssertionError('Feedback condition timed out: '+str(latest))
            async def command(enabled=True,point=None,gap=None,**flags):
                nonlocal sequence
                sequence+=1;positions=latest['positions'][:]
                if gap is not None:positions[-1]=gap
                await ws.send_json(dict(type='target',sequence=sequence,positions=positions,enabled=enabled,
                    cartesian=point is not None,tool_target=point or [0,0,0],tool_pitch=3.0,
                    freshness_token=token,**flags))
            async def move(point=None,gap=None):
                until=time.monotonic()+7
                while time.monotonic()<until:
                    if error:raise AssertionError(error)
                    await command(point=point,gap=gap)
                    if (point is None or math.dist(latest['tool'],point)<.012) and (gap is None or abs(latest['positions'][-1]-gap)<.0015):
                        await command(enabled=False);return
                    await asyncio.sleep(.02)
                raise AssertionError('Dora arm did not reach target: '+str(latest))
            try:
                await wait(lambda:token and latest.get('ball'))
                await ws.send_json(dict(type='claim'));await asyncio.sleep(.1)
                # Select the ball explicitly, including when the driver boots
                # into the packing demo or another trial left an object held.
                if prepare_only or latest.get('blocks') or latest['ball']['held'] or latest['ball']['placed']:
                    await command(enabled=False,reset_scene=True)
                    await wait(lambda:latest.get('session_id')==session and
                                latest['ball']['reset']==sequence and not latest.get('blocks'))
                if prepare_only:
                    await ws.send_json(dict(type='release'))
                    return
                await move(gap=.06)
                ball=latest['ball']['p'][:]
                await move([*ball[:2],scene['approach_height']]);await move([*ball[:2],.026])
                await move(gap=.035);await wait(lambda:latest['ball']['held'])
                await move([*ball[:2],scene['lift_height']]);assert latest['ball']['p'][2]>scene['lift_height']-.02
                await move([*scene['drop_zone'][:2],scene['lift_height']]);assert latest['ball']['held']
                await move(gap=.06);await wait(lambda:latest['ball']['placed'],4)
                # Foxglove samples replay at 30 Hz. Keep the result visible
                # across several frames before the 200 Hz driver resets it.
                await asyncio.sleep(.15)
                assert latest['ball']['placed'], 'The ball did not stay on the pad'
                result=dict(status='passed',scope='Actual Dora controller and simulated driver through HTTP/WebSocket',
                    final_ball=latest['ball'],received_fast_feedback=frames,
                    checks=['Cartesian IK','gripper capture','lift','transport','release','gravity and pad contact'])
                await command(enabled=False,reset_scene=True)
                reset_sequence=sequence
                await wait(lambda:latest['ball']['reset']==reset_sequence)
                assert not latest['ball']['held'] and not latest['ball']['placed']
                result['checks'].append('Dora scene reset')
                await ws.send_json(dict(type='release'))
                return result
            finally:
                reader.cancel();await asyncio.gather(reader,return_exceptions=True)


if __name__=='__main__':
    print(json.dumps(asyncio.run(exercise(sys.argv[1] if len(sys.argv)>1 else 'http://127.0.0.1:8080')),indent=2))
