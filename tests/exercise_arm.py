#!/usr/bin/env python3
"""Send real WebSocket commands and verify Dora-driver feedback, not a browser model."""
import argparse
import asyncio
import json
import math
import statistics
import time
from aiohttp import ClientSession

async def exercise(url):
    origin=url.rstrip('/')
    async with ClientSession() as client:
        ws=await client.ws_connect(origin+'/ws',headers={'Origin':origin},max_msg_size=100000)
        latest=None;seq=0;roundtrips=[]
        async def read_state():
            nonlocal latest
            while True:
                frame=await asyncio.wait_for(ws.receive_json(),3)
                if frame['type']=='feedback' and latest is not None:
                    latest['state']['observations']['arm/feedback']=frame['feedback']
                    return latest
                if frame['type']=='state':
                    latest=frame
                    return frame
        await read_state()
        assert latest['state']['healthy']
        await ws.send_json(dict(type='claim'))
        while True:
            frame=await ws.receive_json()
            if frame['type']=='error':raise RuntimeError(frame['message'])
            if frame['type']=='claimed':break
        session=frame['session_id']
        initial=latest['state']['observations']['arm/feedback']['positions'][:]
        target=initial[:];target[0]+=-.55 if target[0]>0 else .55
        async def command(enabled=True,stop=False,reset_stop=False):
            nonlocal seq
            seq+=1;start=time.monotonic()
            await ws.send_json(dict(type='target',sequence=seq,positions=target,enabled=enabled,
                stop=stop,reset_stop=reset_stop,freshness_token=latest['freshness_token']))
            while True:
                frame=await read_state()
                feedback=frame['state']['observations']['arm/feedback']
                if feedback['session_id']==session and feedback['applied_sequence']==seq:
                    roundtrips.append((time.monotonic()-start)*1000)
                    ordered=sorted(roundtrips)
                    await ws.send_json(dict(type='metrics',sequence=seq,
                        command_feedback_rtt_ms=roundtrips[-1],p95_rtt_ms=ordered[math.ceil(len(ordered)*.95)-1],
                        sample_count=len(roundtrips)))
                    return feedback
        for _ in range(12):
            feedback=await command()
            await asyncio.sleep(.03)
        assert abs(feedback['positions'][0]-initial[0])>.12,(initial,feedback)
        # Stop sending without a close/release message. The on-device lease must expire.
        stale_token=latest['freshness_token']
        await asyncio.sleep(.65)
        frame=await read_state()
        # Drain buffered feedback until its topic counter is current.
        deadline=time.monotonic()+.3
        while time.monotonic()<deadline:frame=await read_state()
        feedback=frame['state']['observations']['arm/feedback']
        assert max(map(abs,feedback['velocities']))<1e-6,feedback
        held=feedback['positions'][:]
        await asyncio.sleep(.15);await read_state()
        assert max(abs(a-b) for a,b in zip(held,latest['state']['observations']['arm/feedback']['positions']))<.005
        seq+=1
        await ws.send_json(dict(type='target',sequence=seq,positions=target,enabled=True,freshness_token=stale_token))
        while True:
            rejected=await ws.receive_json()
            if rejected['type']=='error':break
        assert 'stale' in rejected['message']
        await read_state()
        stopped=await command(enabled=False,stop=True)
        assert stopped['stop_latched']
        stopped=await command(enabled=True)
        assert stopped['stop_latched'] and not any(stopped['velocities'])
        reset=await command(enabled=False,reset_stop=True)
        assert not reset['stop_latched']
        # Another browser is an observer until the owner explicitly releases.
        other=await client.ws_connect(origin+'/ws',headers={'Origin':origin})
        await other.send_json(dict(type='claim'))
        while True:
            response=await other.receive_json()
            if response['type']=='error':break
        assert 'Another operator' in response['message']
        await other.close()
        await ws.send_json(dict(type='release'));await ws.close()
        return dict(status='passed',driver_round_trip_ms=dict(samples=len(roundtrips),
            median=round(statistics.median(roundtrips),1),
            p95=round(sorted(roundtrips)[math.ceil(len(roundtrips)*.95)-1],1)),
            checks=['real joint motion','Dora driver sequence echo','dead-man expiry without disconnect',
                'stale buffered command rejected','latched stop','explicit reset','single operator'],
            boot_id=latest['state']['boot_id'],
            topic_rates_hz={k:v['hz'] for k,v in latest['state']['topics'].items()})

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url',nargs='?',default='http://127.0.0.1:8080')
    parser.add_argument('--report')
    args=parser.parse_args()
    result=asyncio.run(asyncio.wait_for(exercise(args.url),timeout=30))
    text=json.dumps(result,indent=2);print(text)
    if args.report:
        from pathlib import Path
        Path(args.report).parent.mkdir(parents=True,exist_ok=True);Path(args.report).write_text(text+'\n')
