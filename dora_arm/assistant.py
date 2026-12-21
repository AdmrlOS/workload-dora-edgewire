"""On-device planning and explicit approval of simulated GEM tray goals."""
import json
import secrets
import time

from . import goals
from .fulfilment import stock_layout, tray_layout
from .local_llm import COLORS, LocalModel


def layout(frame):
    blocks = frame.get('blocks')
    if not blocks or any(b['held'] for b in blocks['items']):
        raise ValueError('Shuffle the blocks to start a fresh tray.')
    return tray_layout(blocks['items']), stock_layout(blocks['items'])


def describe(board):
    tray, stock = board
    slots = ', '.join(c or 'empty' for c in tray)
    counts = ', '.join(f'{stock.count(c)} {c}' for c in COLORS)
    return f'Tray from left to right · {slots}. Stock · {counts}.'


class Assistant:
    def __init__(self, skill):
        self.skill = skill
        self.state = skill.state['assistant'] = dict(planning=False)
        self.model = LocalModel(self.state)
        self.reset()

    def reset(self):
        self.home = self.revision = self.pending = self.paused = self.previous = None
        self.undo = []
        self.state.update(proposal=None, history=[], can_resume=False, can_undo=False,
                          last_llm=None, llm_calls=0)

    def read(self, data):
        frame = self.skill.fulfilment._ready(data)
        board = layout(frame)
        revision = frame['blocks']['revision']
        if revision != self.revision:
            self.reset()
            self.revision, self.home = revision, board
        return board

    def clear_plan(self):
        self.pending = None
        self.state.update(proposal=None)

    async def interpret(self, data, tray):
        text = data.get('instruction')
        known = goals.resolve(text, tray, self.previous)
        if known and (data.get('force_llm') is not True or known['action'] == 'decline'):
            return known, 'Local rules'
        context = [row['reply'] for row in self.state['history'] if row['status'] in ('complete', 'paused')]
        intent = await self.model.infer(text, tray, self.previous, context)
        source = 'Qwen3 1.7B'
        try:
            result = goals.apply(intent, tray, self.previous)
        except ValueError:
            if known is None:
                raise
            result = None
        # A model may confuse "swap for" with swapping positions. Prefer
        # exact quantities/constraints whenever the deterministic parser knows them.
        if known and (not result or result['action'] != known['action'] or
                      result.get('goal') != known.get('goal')):
            return known, source+' · corrected by rules'
        return result, source

    def task(self, result, board):
        action, title = result['action'], result['title']
        if action == 'observe':
            return None, describe(board)
        if action == 'decline':
            return None, title+'. I can pack, unpack, rearrange or check blocks.'
        if action == 'resume':
            if not self.paused or self.paused['board'] != board:
                raise ValueError('No paused order matches this tray.')
            return self.paused.copy(), title
        restore = None
        if action == 'undo':
            if not self.undo:
                raise ValueError('There is no earlier layout to restore.')
            goal, restore = self.undo[-1]
        elif action == 'restore':
            goal, restore = self.home
        else:
            goal = result['goal']
        if goal == board[0] and (restore is None or board[1] == restore):
            return None, 'The tray already matches. '+describe(board)
        return dict(goal=goal, restore=restore, board=board, title=title, undo=action=='undo'), title

    async def plan(self, data, board):
        self.clear_plan()
        self.state.update(planning=True)
        calls_before = self.state['llm_calls']
        start = time.monotonic()
        try:
            result, source = await self.interpret(data, board[0])
            if self.read(data) != board:
                raise ValueError('The blocks changed. Plan again.')
            task, title = self.task(result, board)
            proposal = dict(action=result['action'], title=title, source=source, id=None,
                            ms=round((time.monotonic()-start)*1000))
            reply = title
            if task:
                proposal.update(goal=task['goal'][:], id=secrets.token_hex(12))
                self.pending = dict(id=proposal['id'], session=data['session'], task=task,
                                    expires=time.monotonic()+300)
                reply += ' · '+', '.join(c or 'empty' for c in task['goal'])
            # Bounded, scene-local history. Use only validated descriptions as model context.
            user = ' '.join(data['instruction'].split())
            excerpt = user[:144]
            while len(json.dumps(excerpt)) > 540:
                excerpt = excerpt[:-12]
            row = dict(user=excerpt+('…' if len(excerpt) < len(user) else ''), reply=reply[:180],
                       source=source, ms=proposal['ms'], status='preview' if task else 'answered')
            self.state.update(proposal=proposal, history=self.state['history'][-3:]+[row])
            # Include this request's model measurements on the reliable reply
            # only. The broadcast snapshot contains one copy under last_llm.
            if self.state['llm_calls'] > calls_before:
                return dict(proposal, llm=self.state['last_llm'])
            return proposal
        finally:
            self.state.update(planning=False)

    def watch(self, task, row=None):
        self.clear_plan()
        self.paused = None
        self.previous = task['goal'][:]
        self.state.update(can_resume=False)
        order = self.skill.state['order']
        if row:
            row.update(status='running')
        def finished(_):
            if order is not self.skill.state['order']:
                return
            status = order['status']
            if row:
                row.update(status=status)
            try:
                board = layout(self.skill.store.snapshot()['observations']['arm/feedback'])
            except (ValueError, KeyError):
                return
            before = task.get('before', task['board'])
            if status == 'complete' and task['undo']:
                self.undo.pop()
            elif not task['undo'] and board != before and self.undo[-1:] != [before]:
                self.undo = self.undo[-7:]+[before]
            if status == 'paused':
                self.paused = dict(task, board=board, before=before)
            self.state.update(can_resume=bool(self.paused), can_undo=bool(self.undo))
        self.skill.running.add_done_callback(finished)

    async def dispatch(self, data):
        op, skill = data['op'], self.skill
        if op == 'pause':
            if (not skill.state['active'] or skill.state['kind'] != 'pack'
                    or data.get('id') != skill.state['run_id']):
                raise ValueError('No matching order to pause.')
            skill.fulfilment.pause_requested = True
            return dict(ok=True)
        if self.state['planning']:
            raise ValueError('A plan is already being prepared.')
        if op == 'scene':
            result = await skill.fulfilment.dispatch(data)
            self.reset()
            return result
        board = self.read(data)
        if op == 'plan':
            return await self.plan(data, board)
        if op == 'pack':  # Compatibility with dashboards predating previews.
            result = await skill.fulfilment.dispatch(data)
            order = skill.state['order']
            self.watch(dict(board=board, goal=order['goal'], title=order['title'], undo=False, restore=None))
            return result
        if op == 'resume':
            task, _ = self.task({'action': 'resume', 'title': 'Resume'}, board)
            row = next((r for r in reversed(self.state['history']) if r['status']=='paused'), None)
        else:
            p = self.pending
            if (not p or p['session'] != data['session'] or p['id'] != data.get('id') or
                    p['task']['board'] != board or time.monotonic() > p['expires']):
                raise ValueError('Plan again for the current operator and tray.')
            task = p['task']
            row = self.state['history'][-1]
        # Never accept a client-supplied target or model-generated motion.
        result = await skill.fulfilment.start_goal(data, task['goal'], task['title'], restore=task['restore'])
        self.watch(task, row)
        return result
