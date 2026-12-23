#!/usr/bin/env python3
"""Record physical GEM feedback and the scene camera through an Admiral forward.

Only GET requests. Both timelines use local receipt times, not synchronized
exposure or encoder acquisition times. A forward does not connect motor buses.
"""
import argparse
import asyncio
from contextlib import ExitStack
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import time

from aiohttp import ClientError, ClientSession, ClientTimeout

if __package__:
    from .check_edgewire import forward, state
else:
    from check_edgewire import forward, state


MOTORS = [(1, 'GIM6010-8'), (1, 'STS3095'), (2, 'STS3095'), (3, 'STS3250')]
MAX_GAP = .75


def direct_feedback(unit):
    unavailable = unit.get('estimate_unavailable')
    counts = unit.get('shadow_count'), unit.get('count_in_cpr')
    if ((unavailable is not None and type(unavailable) is not bool) or
            any(x is not None and type(x) is not int for x in counts)):
        raise ValueError('Invalid J1 diagnostics')
    return [None if unavailable is None else int(unavailable), *counts]


def feedback(snapshot, identity):
    if (snapshot['boot_id'], snapshot['image_revision']) != identity:
        raise ValueError('Workload identity changed')
    gem = snapshot['gem']
    arm = gem.get('arm')
    if gem.get('scene_camera') is not True or not arm or arm.get('demo') is not False:
        raise ValueError('Expected physical arm and scene camera')
    if not all(arm[key]['connected'] for key in ('can', 'sts')):
        raise ValueError('Motor bus disconnected')
    units = arm['can']['units'] + sorted(arm['sts']['units'], key=lambda u: u['id'])
    if len(arm['can']['units']) != 1 or [(u['id'], u['model']) for u in units] != MOTORS:
        raise ValueError('Unexpected motor IDs or models')
    turns = units[0]['turns']
    ticks = [u['position'] for u in units[1:]]
    speeds = [u['speed'] for u in units]
    stamp = arm['feedback_ms']
    if (type(stamp) is not int or stamp < 0 or
            any(type(v) not in (float, int) or not math.isfinite(v) for v in [turns, *speeds]) or
            any(type(t) is not int or not 0 <= t <= 4095 for t in ticks) or
            any(type(u['torque']) is not bool or type(u['moving']) is not bool for u in units)):
        raise ValueError('Invalid motor feedback')
    return [stamp, turns, *ticks, *speeds, *(int(u['torque']) for u in units),
            int(any(u['moving'] for u in units)), int(any(u['issue'] for u in units))]


async def jpeg(stream):
    if (await stream.readline() != b'--frame\r\n' or
            await stream.readline() != b'Content-Type: image/jpeg\r\n'):
        raise ValueError('Invalid camera header')
    size = re.fullmatch(rb'Content-Length: ([0-9]{1,7})\r\n', await stream.readline())
    if not size or not 4 <= int(size[1]) <= 2*1024*1024 or await stream.readline() != b'\r\n':
        raise ValueError('Invalid camera length')
    image = await stream.readexactly(int(size[1]))
    if not image.startswith(b'\xff\xd8') or not image.endswith(b'\xff\xd9') or await stream.readexactly(2) != b'\r\n':
        raise ValueError('Invalid JPEG framing')
    return image


class Capture:
    def __init__(self, files, folder, identity):
        folder.mkdir(mode=0o700)
        self.identity = identity
        self.start = time.monotonic()
        self.samples = self.frames = 0

        def output(name):
            return files.enter_context((folder / name).open('x', buffering=1, newline='', encoding='utf-8'))

        self.events = output('events.txt')
        self.raw = output('arm.jsonl')
        self.video = files.enter_context((folder / 'scene.mjpg').open('xb', buffering=0))
        self.index = csv.writer(output('frames.csv'))
        self.index.writerow('elapsed_s unix_s frame byte_start size digest'.split())
        self.encoder = csv.writer(output('encoders.csv'))
        self.encoder.writerow(('elapsed_s unix_s feedback_ms j1_turns sts1 sts2 sts3 j1_speed sts1_speed '
                               'sts2_speed sts3_speed j1_torque sts1_torque sts2_torque sts3_torque '
                               'moving fault rtt_s j1_estimate_unavailable j1_shadow_count j1_count_in_cpr').split())

    def now(self):
        return round(time.monotonic()-self.start, 6)

    def log(self, message):
        line = f'{self.now()} {message}'
        print(line, file=self.events)
        print(line, flush=True)

    async def camera(self, client, url):
        async with client.get(url+'/camera/scene.mjpg', headers={'Origin': url}, allow_redirects=False) as response:
            response.raise_for_status()
            if response.content_type != 'multipart/x-mixed-replace':
                raise ValueError('Expected a scene MJPEG stream')
            last, previous = None, None
            while True:
                image = await jpeg(response.content)
                end, wall = self.now(), time.time()
                digest = hashlib.sha256(image).hexdigest()[:16]
                if digest == previous:
                    if end-last > MAX_GAP:
                        raise ValueError('Camera stopped changing')
                    continue
                if last is not None and end-last > MAX_GAP:
                    raise ValueError('Camera gap')
                previous, last = digest, end
                offset = self.video.tell()
                if self.video.write(image) != len(image):
                    raise OSError('Short video write')
                self.index.writerow([end, wall, self.frames, offset, len(image), digest])
                self.frames += 1

    async def encoders(self, client, url, stamp):
        last = self.now()
        while True:
            start = self.now()
            snapshot = await state(client, url, '/api/state')
            end, wall = self.now(), time.time()
            row = feedback(snapshot, self.identity)
            if end-last > MAX_GAP or not 0 <= row[0]-stamp <= MAX_GAP*1000:
                raise ValueError('Stale or discontinuous encoder reports')
            if row[0] > stamp:
                stamp, last = row[0], end
                gem = snapshot['gem']
                direct = direct_feedback(gem['arm']['can']['units'][0])
                print(json.dumps(dict(elapsed_s=end, unix_s=wall, boot=self.identity[0], arm=gem['arm'],
                                      task=gem['active']), allow_nan=False), file=self.raw)
                self.encoder.writerow([end, wall, *row, round(end-start, 6), *direct])
                self.samples += 1
                if row[-1]:
                    raise ValueError('Motor reported a fault')
            await asyncio.sleep(max(.002, .05-(end-start)))


async def record(client, url, folder, seconds):
    initial = await state(client, url, '/healthz')
    identity = initial['boot_id'], initial['image_revision']
    if not all(identity):
        raise ValueError('Missing workload identity')
    first = feedback(initial, identity)
    if first[-1]:
        raise ValueError('Motor reported a fault')
    with ExitStack() as files:
        capture = Capture(files, folder, identity)
        capture.log(f'started {identity[0]} revision={identity[1]}')
        tasks = [asyncio.create_task(capture.camera(client, url)),
                 asyncio.create_task(capture.encoders(client, url, first[0]))]
        ready = False
        try:
            while capture.now() < seconds:
                if (folder/'STOP').exists():
                    break
                if shutil.disk_usage(folder).free < 1024**3:
                    raise OSError('Less than 1 GiB free')
                done, _ = await asyncio.wait(tasks, timeout=min(.2, max(0, seconds-capture.now())),
                                             return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                    raise ValueError('Stream ended')
                if not ready and min(capture.samples, capture.frames) >= 2:
                    capture.log('recording camera and encoders')
                    ready = True
            if not ready:
                raise ValueError('Insufficient camera or encoder samples')
        except Exception as exc:
            capture.log(f'interrupted {exc}')
            raise
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            capture.log(f'ended frames={capture.frames} samples={capture.samples}')


async def main(args):
    timeout = ClientTimeout(total=None, sock_read=3, connect=5)
    async with forward(args.device, 'arm', args.org) as address, ClientSession(timeout=timeout) as client:
        await record(client, 'http://'+address, args.output, args.seconds)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', required=True, help='Admiral device UUID or name')
    parser.add_argument('--org', default=os.getenv('ADMRL_ORG'))
    parser.add_argument('--output', required=True, type=Path, help='New local directory for private session data')
    parser.add_argument('--seconds', type=int, default=60, help='Record for 1 to 900 seconds, default 60')
    options = parser.parse_args()
    if not 1 <= options.seconds <= 900:
        parser.error('--seconds must be between 1 and 900')
    os.umask(0o077)
    try:
        asyncio.run(main(options))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ClientError, OSError, ValueError, RuntimeError, EOFError, KeyError, TypeError) as exc:
        raise SystemExit(f'Recording failed: {exc}') from None
