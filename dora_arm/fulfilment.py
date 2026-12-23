"""Offline, camera-guided order fulfilment for the simulated GEM."""
import asyncio
from collections import Counter
from functools import cache
import math
import random
import secrets
import time

import numpy as np

from .block_vision import render_pair, detect
from .blocks import COLORS, SIZE, SLOTS, SURVEY, STOCK, SLOT_TOLERANCE
from .model import GEOMETRY, HOME, grasp_point, inverse_kinematics, joint_frames, transform, validate_positions
from .orders import parse_order
from .session import ControlSession

RETRIES = 2
# A common index for a physical site. Tray slots come first, then stock.
SITES = SLOTS + STOCK
TRAY = len(SLOTS)
MOTION = 'Inverse kinematics'
# Fist held out over the front of the bench, facing the default 3D view.
FIST = [1.47, -.11, -1.07, 1.86, .31, .47, -.56, 0.]


def reach(part, gap=0., twist=0.):
    """A pose part of the way from the survey to the outstretched fist."""
    pose = [a+(b-a)*part for a, b in zip(SURVEY, FIST)]
    pose[6], pose[7] = pose[6]+twist, gap
    return validate_positions(pose)


# How close (tool in metres, jaw gap in metres) each step of a transfer comes
# before the next one starts. The arm slows towards every goal, so waiting for
# it to stop costs more than the travel. The jaws take .25 s to reach a cube and
# .12 s to let go, by when the last 3 mm of a descent has closed to under 1 mm.
FLOW = dict(Approach=(.010, .010), Descend=(.003, .010), Grasp=(.003, .005), Lift=(.010, .005),
            Carry=(.010, .005), Lower=(.003, .005), Release=(.003, .012), Retract=(.015, .015))
# Detection uses the measured pose, so a survey only has to be still.
SURVEY_WITHIN = (.010, .015)


def square_grasp(target, gap):
    """Joint angles that point the jaws straight down, square to the bench.

    The zero-twist solution turns the hand as the arm swings sideways, which
    would set cubes down crooked. Start there and use the two spare twist joints
    to remove the turn, taking the smallest joint step each time (Newton).
    """
    q = np.array(inverse_kinematics(target, HOME[:7]+[gap]))
    for _ in range(12):
        frames = joint_frames(q)
        tool, turn = np.array(grasp_point(frames[-1])), ([0, 0, 0], frames[-1][1])
        x, y, z = np.array([transform(turn, axis) for axis in np.eye(3)])
        error = np.concatenate((target-tool, np.array([z[1]-y[2], x[2]-z[0], y[0]-x[1]])/2))
        if abs(error).max() < 1e-6:
            return validate_positions(q.tolist())
        axes = np.array([transform(([0, 0, 0], quat), axis)
                         for (_, quat), axis in zip(frames, GEOMETRY['axes'])])
        origins = np.array([origin for origin, _ in frames])
        jacobian = np.concatenate((np.cross(axes, tool-origins), axes), axis=1).T
        q[:7] += np.linalg.lstsq(jacobian, error, rcond=None)[0]
    raise ValueError('The jaws cannot reach this block squarely')


def plan(xy, slot):
    """Check the complete path before approaching a visual detection."""
    if not any(math.dist(xy, centre) < SLOT_TOLERANCE for centre in SITES):
        raise ValueError('Block outside the pickup area. Shuffle to restock.')
    drop = SITES[slot]
    steps = [('Approach', xy, .100, .060), ('Descend', xy, .026, .060),
             ('Grasp', xy, .026, .022), ('Lift', xy, .100, .022),
             ('Carry', drop, .100, .022), ('Lower', drop, .035, .022),
             ('Release', drop, .035, .060), ('Retract', drop, .100, .060)]
    return {label: square_grasp([*p, z], gap) for label, p, z, gap in steps}


def flail(rng):
    """A random reachable pose above the blocks, with the forearm and wrist twisted."""
    while True:
        point = [rng.uniform(.10, .28), rng.uniform(-.02, .22), rng.uniform(.11, .26)]
        try:
            pose = inverse_kinematics(point, HOME[:7]+[rng.choice((0., .06))], rng.uniform(3.2, 3.6))
        except ValueError:
            continue
        pose[4], pose[6] = rng.uniform(-1.2, 1.2), rng.uniform(-1.2, 1.2)
        return validate_positions(pose)


def tray(items):
    return {b['slot']: b['color'] for b in items if b['slot'] is not None}


def tray_layout(items):
    result = [None] * TRAY
    for block in items:
        slot = block['slot']
        if slot is not None:
            if (type(slot) is not int or not 0 <= slot < TRAY or result[slot] is not None
                    or math.dist(block['p'][:2], SLOTS[slot]) >= SLOT_TOLERANCE):
                raise ValueError('Invalid tray occupancy')
            result[slot] = block['color']
    return result


def stock_layout(items):
    result = [None] * len(STOCK)
    for block in items:
        if block['held'] or block['slot'] is not None:
            continue
        site = next((i for i, p in enumerate(STOCK)
                     if math.dist(block['p'][:2], p) < SLOT_TOLERANCE), None)
        if site is None or result[site] is not None or abs(block['p'][2]-SIZE/2) > .001:
            raise ValueError('Stock is not settled at distinct sites. Shuffle to restock.')
        result[site] = block['color']
    return result


def _moved(board, source, destination):
    after = list(board)
    after[destination], after[source] = after[source], None
    return tuple(after)


def _route(board, target, homes):
    """A short sequence of moves between occupied and vacant sites.

    A target with just four entries leaves stock unconstrained. An exact
    restore constrains all thirteen sites. Leave correct cells untouched;
    fill vacancies directly and use spare stock to break permutation cycles.
    """
    @cache
    def solve(current):
        wrong = [i for i, wanted in enumerate(target) if current[i] != wanted]
        if not wrong:
            return ()
        options = []
        for dest in wrong:
            if current[dest] is not None:
                continue
            # Prefer a cube that already has to move, e.g. a direct tray
            # transfer instead of unloading it and fetching a duplicate.
            sources = [src for src in wrong if current[src] == target[dest]]
            if not sources:
                sources = [src for src in range(len(target), len(current))
                           if current[src] == target[dest]]
            if not sources:
                raise ValueError('Required colour is unavailable')
            options = [(src, dest) for src in sources]
            break
        if not options:
            # Full cycle or an unload. Keep an empty stock site for swaps.
            empty = [i for i in range(TRAY, len(current)) if current[i] is None]
            for src in wrong:
                home = homes.get(src)
                dest = home if home in empty else min(empty, key=lambda i: math.dist(SITES[i], SITES[src]))
                options.append((src, dest))
        paths = [((a, b),) + solve(_moved(current, a, b)) for a, b in options]
        return min(paths, key=lambda path: (len(path), sum(math.dist(SITES[a], SITES[b]) for a,b in path)))

    return solve(tuple(board))


class _VisionError(ValueError):
    """A fresh pair of images may resolve this observation."""


def _locate(detections, measured):
    """Pair every occupied site with its own independent image measurement."""
    targets = {}
    seen = [None] * len(SITES)
    for block in detections:
        xy = block['xy']
        site = next((i for i, p in enumerate(SITES) if math.dist(xy, p) < SLOT_TOLERANCE), None)
        if site is None or site in targets:
            raise _VisionError('Ambiguous block observation')
        targets[site], seen[site] = xy, block['color']
    if seen[:TRAY] != measured[:TRAY]:
        raise _VisionError('Tray colours do not match the order')
    if seen[TRAY:] != measured[TRAY:]:
        raise _VisionError('Stock colours do not match the visible sites')
    return targets


class Fulfilment:
    def __init__(self, skill):
        self.skill = skill
        self.pause_requested = False
        self.home_revision = None
        self.homes = {}

    def event(self, text):
        self.order['log'] = (self.order['log'] + [text])[-8:]

    async def action(self, action, **kwargs):
        s = self.skill
        s.seq += 1
        s.control.handle(dict(type='target', enabled=False, sequence=s.seq,
                              freshness_token=s.control.state()['freshness_token'],
                              positions=s.frame()['positions'], block_action=action, **kwargs))
        until = time.monotonic()+1
        while time.monotonic() < until:
            await asyncio.sleep(.015)
            f = s.frame()
            if f['session_id'] != s.control.id or f['applied_sequence'] != s.seq:
                continue
            b = f.get('blocks')
            if action == 'ball' and not b and f['ball']['reset'] == s.seq:
                return
            if b and b['ack'] == s.seq:
                if b['error']:
                    raise ValueError(b['error'])
                return
        raise ValueError('Scene change was not confirmed')

    def _ready(self, data):
        s = self.skill
        if data.get('boot') != s.store.boot_id:
            raise ValueError('Reconnect to the current simulator')
        if s.state['active'] or s.lock.locked():
            raise ValueError('A GEM task is already running')
        f = s.frame()
        owner = data.get('session')
        if not isinstance(owner, str) or not s.gate.status(owner)['owned']:
            raise ValueError('Take control before starting a simulated task')
        if any(abs(v) > 1e-5 for v in f['velocities']):
            raise ValueError('Release manual control before starting')
        if data.get('revision') != (f.get('blocks') or {}).get('revision'):
            raise ValueError('Scene changed. Check the bench and try again.')
        return f

    def _claim(self, frame):
        s = self.skill
        s.control = ControlSession(s.store, s.gate, s.on_command, captures=s.captures)
        s.control.handle(dict(type='claim', take_idle=True))
        s.seq, s.reset, s.revision = 0, frame['ball']['reset'], (frame.get('blocks') or {}).get('revision')

    async def dispatch(self, data):
        s = self.skill
        op = data['op']
        if op == 'fault':
            if (not s.state['active'] or s.state['kind'] != 'pack' or data.get('id') != s.state['run_id']
                    or data.get('challenge') not in ('miss', 'nudge') or self.order['queued'] != 'none'
                    or not self.accepting_fault or (data['challenge'] == 'nudge' and not self.can_nudge)):
                raise ValueError('No upcoming grasp available')
            self.order['queued'] = data['challenge']
            return dict(ok=True)
        frame = self._ready(data)
        if op == 'scene':
            if data.get('action') not in ('shuffle', 'ball'):
                raise ValueError('Choose a simulator scene')
            self._claim(frame)
            s.state.update(active=True, kind='scene', stage='Changing scene', run_id=None)
            try:
                await self.action(data['action'])
                s.state.update(order=None, seconds=None, events=[], pickup_mm=None)
                return dict(ok=True)
            finally:
                s.control.close()
                s.state.update(active=False, kind=None, stage='Ready')

        blocks = frame.get('blocks')
        if not blocks or any(b['held'] for b in blocks['items']):
            raise ValueError('Shuffle the blocks before starting')
        available = Counter(b['color'] for b in blocks['items'] if b['slot'] is None)
        goal = tray_layout(blocks['items'])
        free = [i for i, color in enumerate(goal) if color is None]
        items = parse_order(data.get('instruction'), available, len(free))
        for i, color in zip(free, items):
            goal[i] = color
        return await self.start_goal(data, goal, 'Pack order')

    def _route_for(self, board, items):
        homes = {b['slot']: self.homes[b['id']] for b in items
                 if b['slot'] is not None and b['id'] in self.homes}
        return _route(board, self.target, homes)

    async def start_goal(self, data, goal, title, *, restore=None):
        """Execute a verified tray goal, optionally restoring exact stock colours."""
        s = self.skill
        frame = self._ready(data)
        blocks = frame.get('blocks')
        if not blocks or any(b['held'] for b in blocks['items']):
            raise ValueError('Shuffle the blocks before starting')
        if (not isinstance(goal, list) or len(goal) != TRAY or
                (restore is not None and (not isinstance(restore, list) or len(restore) != len(STOCK)))):
            raise ValueError('Invalid tray or stock layout')
        target = goal + ([] if restore is None else restore)
        if any(c is not None and c not in COLORS for c in target):
            raise ValueError('Unknown block colour')
        challenge = data.get('challenge', 'none')
        if challenge not in ('none', 'miss', 'nudge'):
            raise ValueError('Unknown recovery challenge')

        items = blocks['items']
        board = tray_layout(items) + stock_layout(items)
        inventory = Counter(b['color'] for b in items)
        wanted = Counter(c for c in target if c is not None)
        if wanted - inventory or (restore is not None and wanted != inventory):
            raise ValueError('Not enough matching blocks for this layout')
        if self.home_revision != blocks['revision']:
            self.homes = {b['id']: TRAY + min(range(len(STOCK)), key=lambda i: math.dist(STOCK[i], b['p'][:2]))
                          for b in items if b['slot'] is None}
            self.home_revision = blocks['revision']
        self.target = target
        route = self._route_for(board, items)
        self.can_nudge = any(a >= TRAY for a, _ in route)
        slots = [i for i, c in enumerate(goal) if c is not None and board[i] != c]
        skipped = challenge == 'nudge' and not self.can_nudge
        self.accepting_fault = bool(route)
        return await self._launch(frame, self.pack(board), items=[goal[i] for i in slots], slots=slots,
                                  goal=goal[:], title=title, total=len(route), challenge=challenge,
                                  queued='none' if skipped else challenge,
                                  log=['Nudge skipped · tray pickup only'] if skipped else [])

    async def start_stunt(self, data, stunt, title):
        """Chaos smashes every cube until the next shuffle. A fist bump touches none."""
        frame = self._ready(data)
        operation, total = {'chaos': (self.smash, len(frame['blocks']['items'])), 'bump': (self.bump, 1)}[stunt]
        self.accepting_fault = False
        return await self._launch(frame, operation(), items=[], slots=[], goal=[None]*TRAY, title=title,
                                  total=total, challenge='none', queued='none', log=[], stunt=stunt)

    async def _launch(self, frame, operation, **order):
        s = self.skill
        self._claim(frame)
        run_id = secrets.token_hex(8)
        self.order = dict(packed=0, completed=0, retries=0, scans=0, status='running', vision=None, **order)
        self.pause_requested = False
        s.state.update(active=True, run_id=run_id, kind='pack', order=self.order,
                       stage='Starting', seconds=None)
        # The local task owns the lease independently of the viewer and HTTP request.
        s.running = asyncio.create_task(self.execute(operation))
        await asyncio.sleep(0)
        return dict(id=run_id, items=self.order['items'][:])

    async def capture(self, frame):
        return await asyncio.to_thread(lambda: detect(render_pair(frame['positions'], frame['blocks'])))

    async def scan(self, expected):
        s = self.skill
        f = await s.move('Survey', SURVEY, within=SURVEY_WITHIN, halt=True)
        for attempt in range(RETRIES+1):
            s.state['stage'] = 'Checking tray' if any(expected[:TRAY]) else 'Scanning stock'
            with s.trace.stage('see', 'Two cameras') as stage:
                result = await s.wait_still(self.capture(f), f)
                stage['by'] = result['device']
            s.trace.record('vision', result['ms'], result['views']*1000/result['ms'])
            self.order['scans'] += 1
            self.order['vision'] = {key: result[key] for key in ('device', 'ms', 'views')}
            items = f['blocks']['items']
            measured = tray_layout(items) + stock_layout(items)
            if measured[:len(expected)] != expected:
                raise ValueError('Release did not settle in the requested position')
            try:
                return measured, _locate(result['detections'], measured), items
            except _VisionError as exc:
                if attempt == RETRIES:
                    raise ValueError('Retry limit reached · '+str(exc)) from exc
                self.order['retries'] += 1
                self.event('Rescanning · '+str(exc))

    async def disturb(self, xy, blocks):
        challenge = self.order['queued']
        if challenge == 'nudge':
            # Only the test disturbance needs a simulator ID. Motion always uses RGB estimates.
            loose = [b for b in blocks if b['slot'] is None and not b['held']]
            b = min(loose, key=lambda b: math.dist(xy, b['p'][:2]))
            await self.action('nudge', block_id=b['id'])
            self.event('Target block moved')
        elif challenge == 'miss':
            await self.action('miss')
            self.event('Missed grasp requested')
        self.order['queued'] = 'none'

    async def transfer(self, color, source, destination, xy, remaining):
        path = plan(xy, destination)
        s = self.skill
        for label, goal in path.items():
            f = await s.move(label+' · '+color, goal, within=FLOW[label])
            blocks = f['blocks']['items']
            held = next((b for b in blocks if b['held']), None)
            if label == 'Approach':
                self.accepting_fault = bool(remaining)
                self.can_nudge = any(a >= TRAY for a, _ in remaining)
                queued = self.order['queued']
                if queued != 'none' and (source >= TRAY or queued != 'nudge'):
                    # The disturbance is a separate command, which needs a still arm.
                    f = await s.move(label+' · '+color, goal)
                    blocks = f['blocks']['items']
                    await self.disturb(xy, blocks)
            if label == 'Grasp' and not held:
                await s.move('Open jaws', path['Descend'])
                await s.move('Retreat', path['Approach'])
                return False
            if label in ('Grasp', 'Lift', 'Carry', 'Lower'):
                if not held or held['color'] != color:
                    raise ValueError('Lost or incorrect block')
                if label in ('Lift', 'Carry') and held['p'][2] < .065:
                    raise ValueError('Lift not confirmed')
            if label in ('Release', 'Retract') and held:
                raise ValueError('Release not confirmed')
        return True

    async def smash(self):
        """Flail between random poses and slam the closed jaws through each cube."""
        s, rng = self.skill, random.Random()
        await self.action('chaos')

        def above(xy, z):
            return validate_positions(inverse_kinematics([*xy, z], HOME[:7]+[0.]))

        with s.trace.stage('move', MOTION):
            f = s.frame()
            while intact := [b for b in f['blocks']['items'] if b['broken'] is None]:
                for _ in range(rng.randint(1, 3)):
                    await s.move('CHAOS', flail(rng), rng.randint(6, 14))
                xy = rng.choice(intact)['p'][:2]
                await s.move('CHAOS · winding up', above(xy, .120))
                f = await s.move('CHAOS · SMASH', above(xy, .026), 15)
                smashed = sum(b['broken'] is not None for b in f['blocks']['items'])
                if smashed == self.order['completed']:
                    raise ValueError('A block survived')
                self.order['completed'] = smashed
                self.event(f'Smashed {smashed} of {self.order["total"]}')
            await s.move('Admiring the damage', SURVEY)
        return 'complete', 'Everything smashed'

    async def bump(self):
        s = self.skill
        with s.trace.stage('move', MOTION):
            await s.move('Making a fist', reach(0.))
            await s.move('Fist out', reach(.85))
            await s.move('Fist out · bump it', reach(.85), 30)
            await s.move('Winding up', reach(.65))
            await s.move('BUMP', reach(1.))
            self.order['completed'] = 1
            self.event('Bumped')
            for twist in (.45, -.45, .45, -.45):  # Fingers out, wiggling, on the way back.
                await s.move('Boom', reach(.7, .06, twist), 8)
            await s.move('Boom', SURVEY)
        return 'complete', 'Fist bumped'

    async def pack(self, expected):
        board, targets, items = await self.scan(expected)
        attempts = 0
        while True:
            route = self._route_for(board, items)
            self.order['total'] = self.order['completed'] + len(route)
            if not route:
                return 'complete', 'Order verified'
            if self.pause_requested:
                return 'paused', 'Paused'
            source, dest = route[0]
            color = board[source]
            with self.skill.trace.stage('move', MOTION):
                moved = await self.transfer(color, source, dest, targets[source], route[1:])
            if not moved:
                if attempts == RETRIES:
                    raise ValueError('Retry limit reached for '+color)
                attempts += 1
                self.order['retries'] += 1
                self.event('Empty grasp · rescanning for '+color)
                # A nudge can alter stock, but must never change the tray.
                board, targets, items = await self.scan(board[:TRAY])
                continue
            attempts = 0
            expected = list(_moved(board, source, dest))
            board, targets, items = await self.scan(expected)
            self.order['completed'] += 1
            if dest < TRAY:
                self.order['packed'] += 1
            place = f'slot {dest+1}' if dest < TRAY else f'stock {dest-TRAY+1}'
            self.event(f'Verified {color} in {place}')

    async def execute(self, operation):
        start = time.monotonic()
        s = self.skill
        status = 'failed'
        try:
            status, s.state['stage'] = await operation
        except asyncio.CancelledError:
            status = 'stopped'
            s.state['stage'] = 'Stopped'
        except TimeoutError:
            s.state['stage'] = 'Stopped · motion timed out'
        except (OSError, ValueError) as exc:
            s.state['stage'] = 'Stopped · '+str(exc)[:128]
        except Exception:
            s.state['stage'] = 'Stopped · simulator error'
            raise
        finally:
            self.accepting_fault = False
            self.order.update(status=status, queued='none')
            s.control.close()
            s.state.update(active=False, seconds=round(time.monotonic()-start, 2))
