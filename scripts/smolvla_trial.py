"""Closed-loop, stop-and-observe SmolVLA trials on the GEM simulator only.

A slow model predicts a single subgoal per stationary observation. No motion
commands remain enabled during inference. The model receives only positions
and the two JPEGs. Ball measurements are reserved for independent scoring.
"""
import asyncio
from contextlib import suppress
import inspect
import math
import time

from dora_arm.model import HOME, validate_positions
from dora_arm.policy import Feedback, check_url, paired_frame, read_json


def first_target(prediction):
    """Validate every proposed absolute pose before using the first one."""
    if hasattr(prediction, 'tolist'):
        prediction = prediction.tolist()
    if not isinstance(prediction, (list, tuple)) or not 1 <= len(prediction) <= 64:
        raise ValueError('Expected one target or a chunk of 1–64 absolute GEM targets')
    if isinstance(prediction[0], (int, float)):
        return validate_positions(prediction)
    return [validate_positions(row.tolist() if hasattr(row, 'tolist') else row)
            for row in prediction][0]


def near(a, b):
    return len(a) == len(b) == 8 and all(abs(x-y) <= tol for x, y, tol in
                                          zip(a, b, [.0031]*7 + [.00051]))


def stationary(frame, reference):
    ball, start = frame['ball'], reference['ball']
    return (near(frame['positions'], reference['positions']) and
            len(frame['velocities']) == 8 and all(abs(v) <= 1e-5 for v in frame['velocities']) and
            ball['held'] == start['held'] and ball['reset'] == start['reset'] and
            math.dist(ball['p'], start['p']) <= .001)


class Score:
    """Require one observed grasp, lift, release and placement, in that order."""
    def __init__(self, frame):
        self.reset = frame['ball']['reset']
        self.held = frame['ball']['held']
        self.events = {}

    def observe(self, frame):
        ball = frame['ball']
        if frame.get('blocks') or ball['reset'] != self.reset:
            raise RuntimeError('Scene reset during the trial')
        if ball['held'] and not self.held:
            self.events = {'grasped': frame['tick']}
            self.pick_height = ball['p'][2]
        if 'grasped' in self.events:
            if ball['held'] and ball['p'][2] >= self.pick_height+.04:
                self.events.setdefault('lifted', frame['tick'])
            if self.held and not ball['held']:
                self.events['released'] = frame['tick']
            if 'released' in self.events and ball['placed'] and not ball['held']:
                self.events.setdefault('placed', frame['tick'])
        self.held = ball['held']

    def report(self):
        flags = {key: key in self.events for key in ('grasped', 'lifted', 'released', 'placed')}
        return dict(**flags, success=all(flags.values()), event_ticks=self.events.copy())


class _Trial:
    def __init__(self, ws, execute, motion_timeout):
        self.ws, self.execute, self.motion_timeout = ws, execute, motion_timeout
        self.feed = Feedback()
        self.sequence = 0
        self.frame = self.anchor = self.score = None

    async def receive(self):
        packet = await self.ws.receive_json()
        previous = self.feed.tick
        self.feed.receive(packet, time.monotonic())
        if self.feed.tick != previous:
            if packet['type'] == 'state':
                self.frame = packet['state']['observations']['arm/feedback']
            else:
                self.frame = packet['feedback']
            if self.anchor is not None and not stationary(self.frame, self.anchor):
                raise RuntimeError('Scene moved during observation or inference')
            if self.score is not None and self.execute:
                self.score.observe(self.frame)

    async def ready(self, take_idle, reset):
        async with asyncio.timeout(3):
            while self.frame is None:
                await self.receive()
            self.feed.require_fresh(time.monotonic())
            if self.execute:
                if self.frame.get('blocks') and not reset:
                    raise RuntimeError('Select the ball scene or explicitly reset it before a ball trial')
                await self.ws.send_json({'type': 'claim', 'take_idle': take_idle})
                while not self.feed.owned:
                    await self.receive()

    async def monitor(self):
        # A plain claim can renew our lease but cannot take over another owner.
        renew = time.monotonic()+.5
        while True:
            async with asyncio.timeout(.3):
                await self.receive()
            now = time.monotonic()
            self.feed.require_fresh(now)
            if self.execute and now >= renew:
                if not self.feed.owned:
                    raise RuntimeError('Policy lost the operator lease')
                await self.ws.send_json({'type': 'claim'})
                renew = now+.5

    async def send(self, positions, enabled, reset_scene=False):
        self.feed.require_fresh(time.monotonic())
        if not self.execute or not self.feed.owned:
            raise RuntimeError('Simulated motion requires an active lease')
        self.sequence += 1
        await self.ws.send_json(dict(type='target', sequence=self.sequence,
                                     positions=positions, enabled=enabled, reset_scene=reset_scene,
                                     freshness_token=self.feed.token))

    async def hold(self, reset_scene=False):
        # Wait until the driver has applied the disabled command before observing.
        async with asyncio.timeout(1):
            await self.send(self.feed.positions, False, reset_scene)
            while not (self.frame['session_id'] == self.feed.session and
                       self.frame['applied_sequence'] == self.sequence and
                       (not reset_scene or self.frame['ball']['reset'] == self.sequence)):
                await asyncio.sleep(.01)

    async def move(self, target):
        async with asyncio.timeout(self.motion_timeout):
            first = self.sequence+1
            while True:
                await self.send(target, True)
                await asyncio.sleep(.03)
                if (self.frame['session_id'] == self.feed.session and
                        self.frame['applied_sequence'] >= first and near(self.feed.positions, target)):
                    break
            await self.hold()

    async def settle(self):
        async with asyncio.timeout(self.motion_timeout):
            reference, start = self.frame, time.monotonic()
            while True:
                await asyncio.sleep(.02)
                now = time.monotonic()
                self.feed.require_fresh(now)
                if not stationary(self.frame, reference):
                    reference, start = self.frame, now
                elif now-start >= .12 and self.feed.tick > reference['tick']:
                    return

    async def step(self, client, base, camera_pair, predict, inference_timeout):
        self.anchor = self.frame
        async with asyncio.timeout(5):
            if callable(camera_pair):
                pair = await camera_pair(client, base)
            else:
                async with client.get(camera_pair, allow_redirects=False) as response:
                    pair = await read_json(response, 8*1024*1024)
        tick, before, images, _ = paired_frame(pair, self.feed.boot_id, self.feed.tick,
                                               time.time_ns()//1_000_000)
        if not near(before, self.anchor['positions']):
            raise RuntimeError('Camera pair does not match the measured arm')
        started = time.monotonic()
        async with asyncio.timeout(inference_timeout):
            prediction = await predict(before[:], images)
        elapsed_ms = round((time.monotonic()-started)*1000, 1)
        target = first_target(prediction)
        # Neither a frozen stream nor a blocked event loop can validate a prediction.
        finished = time.monotonic()
        self.feed.require_fresh(finished)
        previous_tick = self.feed.tick
        async with asyncio.timeout(.5):
            while self.feed.refreshed <= finished or self.feed.tick <= previous_tick:
                await asyncio.sleep(.01)
        if not stationary(self.frame, self.anchor):
            raise RuntimeError('Discarding prediction after pose drift')
        self.anchor = None
        if self.execute:
            await self.move(target)
            await self.settle()
        after = self.feed.positions
        return dict(tick=tick, end_tick=self.feed.tick, inference_ms=elapsed_ms,
                    before=before, target=target, after=after,
                    delta=[v-u for u, v in zip(before, after)],
                    target_error=[u-v for u, v in zip(target, after)],
                    tool=self.frame['tool'], ball=self.frame['ball'], **self.score.report())

    async def steps(self, client, base, camera_pair, predict, reset, limit, timeout, on_step):
        if self.execute:
            await self.hold()
            if reset:
                await self.move(HOME)
                await self.hold(reset_scene=True)
            if self.frame.get('blocks'):
                raise RuntimeError('The simulator did not return to the ball scene')
        await self.settle()
        self.score = Score(self.frame)
        steps = []
        for _ in range(limit if self.execute else 1):
            result = await self.step(client, base, camera_pair, predict, timeout)
            steps.append(result)
            if on_step:
                callback = on_step(result)
                if inspect.isawaitable(callback):
                    await callback
            if result['success']:
                break
        return dict(mode='execute-sim' if self.execute else 'shadow', boot_id=self.feed.boot_id,
                    steps=steps, **self.score.report())


async def run_trial(client, base, predict, *, camera_pair='http://127.0.0.1:18154/pair',
                    execute_sim=False, reset=False, take_idle=False, max_steps=12, inference_timeout=30.,
                    motion_timeout=5., on_step=None):
    """Evaluate one shadow prediction or execute a bounded GEM simulation trial.

    Supply a loopback Dora HTTP origin, an aiohttp session and an async
    predict(positions, images) returning an absolute GEM pose or chunk. Run
    blocking models off the event loop. camera_pair may also be an async
    (client, base) callable returning the same dict as the pair server.
    """
    if type(take_idle) is not bool or (take_idle and not execute_sim):
        raise ValueError('Taking an idle lease requires explicit simulated execution')
    if type(execute_sim) is not bool or type(reset) is not bool or (reset and not execute_sim):
        raise ValueError('Reset requires explicit simulated execution')
    if (type(max_steps) is not int or not 1 <= max_steps <= 64 or
            not 0 < inference_timeout <= 180 or not 0 < motion_timeout <= 30):
        raise ValueError('Invalid step count or timeout')
    base = check_url(base).rstrip('/')
    if not callable(camera_pair):
        check_url(camera_pair)
    async with client.ws_connect(base+'/ws', headers={'Origin': base}, heartbeat=2) as ws:
        trial = _Trial(ws, execute_sim, motion_timeout)
        await trial.ready(take_idle, reset)
        tasks = [asyncio.create_task(trial.monitor()),
                 asyncio.create_task(trial.steps(client, base, camera_pair, predict, reset, max_steps,
                                                 inference_timeout, on_step))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[0] in done:
                tasks[0].result()
            return tasks[1].result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if trial.feed.owned and not ws.closed:
                # The server also releases the lease when the socket closes.
                with suppress(TimeoutError, ConnectionError, TypeError):
                    async with asyncio.timeout(.5):
                        await ws.send_json({'type': 'release'})
                        while (await ws.receive_json())['type'] != 'released':
                            pass
