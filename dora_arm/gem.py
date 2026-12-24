"""Approved GEM simulation skills. All motion remains inside the Dora control gate."""
import asyncio
from contextlib import suppress
import json
import math
import os
from pathlib import Path
import secrets
import sys
import time

from aiohttp import web
from .model import HOME, inverse_kinematics, tool_tip, validate_positions
from .physics import DROP_ZONE, APPROACH_HEIGHT, LIFT_HEIGHT, valid_ball_pickup
from .arm import Arm, POWER_ACTIONS
from .blocks import SURVEY
from .fulfilment import Fulfilment
from .assistant import Assistant
from .local_voice import LocalVoice
from .runtime_stats import ResourceSampler, Trace
from .session import ControlSession

MAX_BODY = 1024 * 1024


def waypoints(pickup):
    """Validate the entire visual pick before approaching the bench."""
    if (not isinstance(pickup, list) or len(pickup) != 2 or
            any(type(v) not in (float, int) or not math.isfinite(v) for v in pickup)):
        raise ValueError('Invalid visual estimate')
    x, y = pickup
    if not valid_ball_pickup(x, y):
        raise ValueError('Ball outside trained pickup region. Randomize or reset the ball.')
    drop = DROP_ZONE[:2]
    stages = [('Approach', pickup, APPROACH_HEIGHT, .06), ('Descend', pickup, .027, .06),
              ('Grasp', pickup, .027, .025), ('Lift', pickup, LIFT_HEIGHT, .025),
              ('Transfer', drop, LIFT_HEIGHT, .025), ('Lower', drop, .040, .025),
              ('Release', drop, .040, .06), ('Retract', drop, .100, .06)]
    return [(label, validate_positions(inverse_kinematics(xy+[z], HOME[:7]+[gap])))
            for label, xy, z, gap in stages]


def near(a, b):
    return len(a) == len(b) == 8 and all(abs(x-y) < tol for x,y,tol in zip(a,b,[.0032]*7+[.00055]))


def close_to(positions, goal, reach, gap):
    """Whether the jaws are within reach metres of a goal, and their opening within gap."""
    return (math.dist(tool_tip(positions), tool_tip(goal)) < reach
            and abs(positions[-1]-goal[-1]) < gap)


def load_percent():
    try:
        return round(int(Path('/sys/class/devfreq/17000000.gpu/device/load').read_text()) / 10, 1)
    except (OSError, ValueError):
        return None


def from_agent(request):
    """Whether Admiral opened this connection inside the workload's network namespace.

    Use socket endpoints directly, never forwarded headers.
    """
    transport = request.transport
    peer = transport and transport.get_extra_info('peername')
    local = transport and transport.get_extra_info('sockname')
    return bool(peer and local and peer[0] == local[0] == '127.0.0.1')


class Skill:
    def __init__(self, store, gate, on_command, captures, *, motor_viewer=None):
        self.motor_viewer = motor_viewer
        self.store, self.gate, self.on_command, self.captures = store, gate, on_command, captures
        self.socket = os.getenv('GEM_SOCKET')
        self.running = None
        self.lock = asyncio.Lock()
        self.fulfilment = Fulfilment(self)
        self.state = dict(active=False, fulfilment=True, kind=None, order=None, stage='Ready', trials=0, successes=0,
                          available=bool(self.socket), models=[], busy=False, load=None,
                          resources=dict(cpu_pct=None, memory_mib=None, limit_mib=None))
        if self.socket:
            root = Path(os.getenv('GEM_MODEL_ROOT', '/data/dora-arm'))
            self.state['models'] = [k for k in ('act','xvla') if (root/('gem-'+k)/'model.safetensors').is_file()]
        self.trace = Trace(self.state)
        self.assistant = Assistant(self)
        self.voice = LocalVoice(self.state, self.trace)
        self.scene = self.wrist = None
        self.arm = Arm(self.state, self.mirror_pose, self.mirror_allowed, has_realtime=motor_viewer is not None,
                       gate=gate, manual_check=self.manual_check, power_check=self.power_check)
        store.gem = self.state
        store.stop_skill = self.stop

    def camera_ready(self):
        return self.scene is not None and self.scene.live()

    def power_check(self, session, action):
        if self.gate.manual or self.arm.gesture:
            raise ValueError('Release manual control first.')
        if self.state['active'] or self.state['busy'] or self.captures and self.captures.blocks_motion:
            raise ValueError('Stop the active task or replay first.')
        if not self.store.watched(session) or not self.gate.status(session)['owned']:
            raise ValueError('Take control in the current dashboard first.')
        target = self.gate.latest()
        if target and target['enabled'] and target['valid_until_monotonic_s'] > self.gate.clock():
            raise ValueError('Release the control and wait for motion to stop.')
        if action == 'park':
            if not self.arm.demo and not self.camera_ready():
                raise ValueError('Park requires a live scene camera.')
            self.frame()

    def manual_check(self, session, wrist):
        """Recheck the actual owner and every live source throughout a gesture."""
        if self.state['active'] or self.state['busy'] or self.captures and self.captures.blocks_motion:
            raise ValueError('Stop the task or replay before steering.')
        if not self.store.watched(session) or not self.gate.status(session)['owned']:
            raise ValueError('Take control before steering.')
        if not self.arm.demo:
            if not self.camera_ready():
                raise ValueError('Wait for the live scene camera.')
            if wrist and not (self.wrist and self.wrist.live()):
                raise ValueError('Wait for the live wrist camera.')
        self.frame()

    def mirror_allowed(self, session):
        # Never hand the physical motors to another viewer. A task holds control
        # itself, and only its operator could have started it.
        return self.store.watched(session) and (
            self.state['active'] or not self.gate.status(session)['busy'])

    def mirror_pose(self):
        """The simulated joints for the physical arm, or None to make it wait."""
        sample = self.store.latest('arm/feedback')
        if (sample is None or time.monotonic()-sample[1] > .1 or sample[0].get('replayed')
                or not self.arm.demo and not self.camera_ready()):
            return None
        f, at = sample
        return ([math.degrees(v) for v in f['positions'][:7]], [math.degrees(v) for v in f['velocities'][:7]], at,
                f['positions'][7])

    def frame(self):
        s = self.store.snapshot()
        f = s['observations'].get('arm/feedback')
        if (not s['healthy'] or s['arm']['simulated'] is not True or s['arm']['model'] != 'gem'
                or not f or s['topics']['arm/feedback']['age_ms'] > 200
                or f.get('replayed') or f.get('stop_latched') or f.get('workspace_limited')
                or (self.captures and self.captures.blocks_motion)):
            raise ValueError('Live, healthy GEM simulator feedback required')
        return f

    def stop(self, run_id):
        if run_id == 'arm':
            self.arm.halt()
            return
        if self.running and not self.running.done() and self.state['active'] and run_id == self.state.get('run_id'):
            self.running.cancel()

    async def monitor(self, app):
        resources = ResourceSampler()

        def read_stats():
            return dict(load=load_percent() if self.socket else None, resources=resources.sample(),
                        model_mib=self.trace.memory())

        async def sample():
            while True:
                self.state.update(await asyncio.to_thread(read_stats))
                active = self.state['busy'] or self.assistant.state.get('planning')
                await asyncio.sleep(.25 if active else 1.)
        tasks = [asyncio.create_task(self.arm.supervise())]
        if self.arm.admiral:
            # Qwen, Whisper and Kokoro serve the simulated packing demo.
            # Leave the Jetson's shared RAM available for control and camera inference.
            self.assistant.state.update(runtime='disabled')
            self.voice.state.update(stt_runtime='disabled')
        else:
            tasks.append(asyncio.create_task(self.assistant.model.supervise()))
            tasks.append(asyncio.create_task(self.voice.supervise()))
        if self.socket or sys.platform == 'linux':
            tasks.append(asyncio.create_task(sample()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self, app):
        if self.running:
            self.running.cancel()
            await asyncio.gather(self.running, return_exceptions=True)

    async def infer(self, mode, model, q, pair):
        if self.lock.locked():
            raise ValueError('GPU is busy')
        if model not in self.state['models']:
            raise ValueError('Model is unavailable on this device')
        if any(not isinstance(pair.get(k), str) or not 48 <= len(pair[k]) <= 480000 for k in ('head', 'wrist')):
            raise ValueError('Two JPEG images required')
        request = dict(mode=mode, model=model, positions=q, head=pair['head'], wrist=pair['wrist'])
        result = await self.worker(request)
        # Never publish physical predictions, images or joint readings in telemetry.
        self.state['metrics'] = {k:result[k] for k in ('ms','setup_ms','peak_mb','device','chunk','model')}
        self.trace.record(model, result['ms'], result['chunk']*1000/result['ms'])
        return result

    async def worker(self, request):
        async with self.lock:
            self.state['busy'] = True
            try:
                async with asyncio.timeout(55):
                    reader, writer = await asyncio.open_unix_connection(self.socket)
                    try:
                        writer.write(json.dumps(request, allow_nan=False).encode()+b'\n')
                        await writer.drain()
                        result = json.loads(await reader.readline())
                    finally:
                        writer.close()
                        with suppress(OSError):
                            await writer.wait_closed()
            finally:
                self.state['busy'] = False
            if 'error' in result:
                raise ValueError(result['error'])
            return result

    async def move(self, name, goal, ticks=None, within=None, halt=False):
        """Drive to a settled goal, or swing towards it for a number of command ticks.

        within=(reach, gap) hands over to the next goal once the arm is that
        close, still moving. With halt it stops there instead.
        """
        self.state['stage'] = name
        first = self.seq+1
        stopping = False
        async with asyncio.timeout(12):  # The bench arm needs up to 5 s for its longest move.
            while True:
                s = self.control.state()
                if not s['operator']['owned']:
                    raise ValueError('Control passed to another operator')
                f = self.frame()
                if (self.reset != f['ball']['reset'] or
                        f.get('blocks', {}).get('revision') != self.revision):
                    raise ValueError('Scene changed')
                current = f['session_id']==self.control.id and f['applied_sequence']>=first
                still = max(map(abs, f['velocities']))<1e-5
                if within and current and close_to(f['positions'], goal, *within):
                    if not halt or stopping and still:
                        return f
                    stopping = True
                arrived = stopping or current and still and near(f['positions'], goal)
                self.seq += 1
                self.control.handle(dict(type='target', positions=goal, sequence=self.seq,
                                         enabled=not arrived, freshness_token=s['freshness_token']))
                if arrived and not stopping and ticks is None:
                    await asyncio.sleep(.11)
                    return self.frame()
                if ticks is not None and self.seq-first >= ticks:
                    return f
                await asyncio.sleep(1/30)

    async def wait_still(self, operation, start):
        task = asyncio.ensure_future(operation)
        try:
            while True:
                if not self.gate.status(self.control.id)['owned']:
                    raise ValueError('Operator lease lost during inference')
                self.control.handle(dict(type='claim'))
                f = self.frame()
                if (f.get('blocks') != start.get('blocks') or not near(f['positions'], start['positions']) or max(map(abs, f['velocities']))>1e-5
                        or f['ball']['reset'] != self.reset or (not f.get('blocks') and f['ball']['held'])
                        or math.dist(f['ball']['p'],start['ball']['p']) > .001):
                    raise ValueError('Scene moved during inference')
                if task.done():
                    return task.result()
                await asyncio.wait([task], timeout=.08)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def execute(self):
        start = time.monotonic()
        events = []
        try:
            f = await self.move('Survey', SURVEY)
            self.state['stage'] = 'Awaiting camera pair'
            self.survey_tick = f['tick']
            self.ready.set()
            async with asyncio.timeout(20):
                pair = await self.wait_still(self.pair, f)
            self.state['stage'] = 'Locating ball'
            prediction = await self.wait_still(self.infer('ball','act',f['positions'],pair), f)
            goals = waypoints(prediction['pickup'])
            self.state['pickup_mm'] = [round(x*1000,1) for x in prediction['pickup']]
            for label, goal in goals:
                f = await self.move(label, goal)
                ball = f['ball']
                if label in ('Grasp','Lift','Transfer','Lower') and not ball['held']:
                    raise ValueError('Missed or lost grasp')
                if label in ('Grasp','Lift','Release','Retract'):
                    if label=='Lift' and ball['p'][2] < .080:
                        raise ValueError('Lift not confirmed')
                    if label=='Release' and ball['held']:
                        raise ValueError('Release not confirmed')
                    if label=='Retract' and (ball['held'] or not ball['placed']):
                        raise ValueError('Ball missed the pad')
                    events.append(label if label!='Retract' else 'Placed')
                    self.state['events'] = events[:]
            self.state['successes'] += 1
            self.state['stage'] = 'Placed on blue pad'
        except asyncio.CancelledError:
            self.state['stage'] = 'Stopped'
        except TimeoutError:
            self.state['stage'] = 'Stopped · observation or motion timed out'
        except (OSError, ValueError) as exc:
            self.state['stage'] = 'Stopped · ' + str(exc)[:128]
        except Exception:
            self.state['stage'] = 'Stopped · policy error'
            raise
        finally:
            self.control.close()
            self.state.update(active=False, seconds=round(time.monotonic()-start,2))
            self.ready.set()

    async def dispatch(self, data, *, from_agent=False):
        if not isinstance(data, dict) or data.get('boot') != self.store.boot_id:
            raise ValueError('Reconnect to the current simulator')
        op = data.get('op')
        if op=='stop':
            self.stop(data.get('id'))
            return dict(ok=True)
        if op == 'arm':
            if not self.arm.demo and data.get('action') in ('hold', 'move', 'mirror'):
                if not self.camera_ready():
                    raise ValueError('Wait for the live scene camera.')
                if data['action'] != 'mirror' and self.state['active'] or self.captures and self.captures.blocks_motion:
                    raise ValueError('Stop the simulator task or replay before moving hardware.')
            via_admiral = (self.arm.admiral and from_agent and self.motor_viewer is not None
                           and self.motor_viewer(data))
            if (self.arm.demo and data.get('action') in ('manual', 'probe', *POWER_ACTIONS)
                    and not (self.motor_viewer and self.motor_viewer(data))):
                raise ValueError('Reconnect the demo viewer.')
            return await self.arm.dispatch(data, via_admiral=via_admiral)
        if (self.gate.manual or self.arm.gesture or self.arm.power_action) and op in (
                'scene', 'pack', 'plan', 'execute', 'resume', 'start', 'real-shadow', 'shadow'):
            raise ValueError('Release manual control before starting a task.')
        if self.arm.admiral and op != 'real-shadow':
            raise ValueError('Simulator tasks are disabled on the physical arm.')
        if op in ('scene', 'pack', 'plan', 'execute', 'pause', 'resume'):
            return await self.assistant.dispatch(data)
        if op == 'transcribe':
            return await self.voice.transcribe(data.get('wav'))
        if op == 'speak':
            return await self.voice.speak(await self.assistant.compose(data))
        if op == 'fault':
            return await self.fulfilment.dispatch(data)
        if not self.socket or not Path(self.socket).is_socket():
            raise ValueError('GPU worker is unavailable')
        if op=='pair':
            if (self.state['kind'] != 'ball' or not self.state['active'] or data.get('id')!=self.state['run_id'] or self.pair.done()
                    or self.state['stage']!='Awaiting camera pair' or type(data.get('tick')) is not int
                    or not self.survey_tick <= data['tick'] <= self.frame()['tick']):
                raise ValueError('Expired observation')
            self.pair.set_result(data)
            return dict(ok=True)
        if self.state['active'] or self.lock.locked():
            raise ValueError('A GEM task is already running')
        if op in ('shadow','real-shadow'):
            q = data.get('positions')
            if (not isinstance(q,list) or len(q)!=8 or
                    any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>720 for x in q)):
                raise ValueError('Invalid shadow pose')
            if op=='shadow':
                validate_positions(q)
            return await self.infer(op,data.get('model'),q,data)
        if op!='start' or 'act' not in self.state['models']:
            raise ValueError('Unknown or unavailable skill')
        f = self.frame()
        owner = data.get('session')
        if not isinstance(owner,str) or not self.gate.status(owner)['owned']:
            raise ValueError('Only the active operator can start a simulated task')
        if f.get('blocks'):
            raise ValueError('Switch to the ball demo first')
        if f['ball']['held'] or f['ball']['placed']:
            raise ValueError('Reset or randomize the ball first')
        if any(abs(v)>1e-5 for v in f['velocities']):
            raise ValueError('Release manual control before starting')
        self.control = ControlSession(self.store,self.gate,self.on_command,captures=self.captures)
        self.control.handle(dict(type='claim', take_idle=True))
        self.seq, self.reset = 0, f['ball']['reset']
        self.revision = None
        self.ready, self.pair = asyncio.Event(), asyncio.get_running_loop().create_future()
        run_id = secrets.token_hex(8)
        self.state.update(active=True, kind='ball', order=None, run_id=run_id, trials=self.state['trials']+1,
                          stage='Starting', events=[], seconds=None, pickup_mm=None)
        self.running = asyncio.create_task(self.execute())
        await self.ready.wait()
        if not self.state['active'] or self.state['run_id']!=run_id:
            raise ValueError(self.state['stage'])
        return dict(id=run_id,tick=self.survey_tick)

    async def handle(self, request):
        if request.headers.get('Origin') not in ('http://'+request.host,'https://'+request.host):
            raise web.HTTPForbidden()
        if request.content_type!='application/json':
            raise web.HTTPUnsupportedMediaType()
        try:
            data = await request.clone(client_max_size=MAX_BODY).json()
            return web.json_response(await self.dispatch(data, from_agent=from_agent(request)))
        except (ValueError, OverflowError, OSError, TypeError) as exc:
            return web.json_response(dict(error=str(exc)[:160]),status=400)
