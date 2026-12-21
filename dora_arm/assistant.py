"""On-device planning and explicit approval of simulated GEM tray goals."""
from collections import Counter
import json
import random
import re
import secrets
import time

from . import goals
from .fulfilment import stock_layout, tray_layout
from .local_llm import COLORS, LocalModel


def layout(frame):
    blocks = frame.get('blocks')
    if not blocks or any(b['held'] or b['broken'] is not None for b in blocks['items']):
        raise ValueError('Say “clean up” or Shuffle the blocks to start a fresh tray.')
    return tray_layout(blocks['items']), stock_layout(blocks['items'])


def describe(board):
    tray, stock = board
    slots = ', '.join(c or 'empty' for c in tray)
    counts = ', '.join(f'{stock.count(c)} {c}' for c in COLORS)
    return f'Tray from left to right · {slots}. Stock · {counts}.'


_COUNTS = dict(no=0, zero=0, a=1, an=1, one=1, single=1, two=2, both=2, pair=2, couple=2, three=3, four=4,
               five=5, six=6, seven=7, eight=8)
_COLOR = '|'.join(COLORS)
# A reply is spoken as motion starts, so it must not claim the work is done.
_PREMATURE = re.compile(r"\b(?:(?:is|are) now|done|finished|completed?|ready|all set|(?:i've|i have|just) \w+ed)\b")
_FUTURE = re.compile(r"\b(?:i'll|i will|going to|about to)\b")
_STUNTS = dict(
    chaos=('You asked for it. Smashing everything!', 'Chaos mode. Stand back!', "Finally! I've been waiting all day for this.",
           'Goodbye, blocks!'),
    bump=('Bring it in!', 'Put it there!', "Don't leave me hanging!"),
    shuffle=('Fresh blocks, coming up!', 'Good as new. Let me restock.'),
)
_FINALE = dict(chaos='That felt great. Say clean up when you want fresh blocks.', bump='Boom!')


def faithful(text, boards, wrong_tense=None):
    """Accept one plain sentence whose colours and counts match a board the task knows."""
    if not isinstance(text, str):
        return None
    text = re.sub(r'\s*[\u2013\u2014]\s*', ', ', re.sub(r'[\u2600-\U0010ffff]', '', text)).replace('\u2019', "'")
    text = ' '.join(text.split()).strip('"\u201c\u201d ')
    if not 4 <= len(text) <= 180 or not text.isascii() or text[-1] not in '.!?':
        return None
    known = [Counter(filter(None, board)) for board in boards]
    words = text.lower()
    if wrong_tense and wrong_tense.search(words):
        return None
    if any(not any(board[c] for board in known) for c in re.findall(rf'\b({_COLOR})', words)):
        return None
    for n, c in re.findall(rf'\b(\w+) (?:of )?(?:the )?({_COLOR})', words):
        n = int(n) if n.isdecimal() else _COUNTS.get(n)
        if n is not None and not any(board[c] == n for board in known):
            return None
    return text


class Assistant:
    def __init__(self, skill):
        self.skill = skill
        self.state = skill.state['assistant'] = dict(planning=False)
        self.model = LocalModel(self.state, skill.trace)
        self.reset()

    def reset(self):
        self.home = self.revision = self.pending = self.paused = self.previous = self.turn = None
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
        if known and (data.get('force_llm') is not True or known['action'] in ('decline', *_STUNTS)):
            return known, 'Local rules'
        context = [row['reply'] for row in self.state['history'] if row['status'] in ('complete', 'paused')]
        intent = await self.model.infer(text, tray, self.previous, context)
        source = 'Qwen3 4B'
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
        if action in _STUNTS:
            return dict(goal=[None]*4, restore=None, board=board, title=title, undo=False, stunt=action), title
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
            self.skill.trace.begin(keep='listen')
            with self.skill.trace.stage('plan', 'Planning') as stage:
                result, source = await self.interpret(data, board[0])
                stage['by'] = source
            if self.read(data) != board:
                raise ValueError('The blocks changed. Plan again.')
            task, title = self.task(result, board)
            proposal = dict(action=result['action'], title=title, source=source, id=None, turn=secrets.token_hex(6),
                            ms=round((time.monotonic()-start)*1000))
            reply = title
            if task:
                proposal.update(goal=task['goal'][:], id=secrets.token_hex(12))
                self.pending = dict(id=proposal['id'], session=data['session'], task=task,
                                    expires=time.monotonic()+300)
                if 'stunt' not in task:
                    reply += ' · '+', '.join(c or 'empty' for c in task['goal'])
            # Bounded, scene-local history. Use only validated descriptions as model context.
            user = ' '.join(data['instruction'].split())
            excerpt = user[:144]
            while len(json.dumps(excerpt)) > 540:
                excerpt = excerpt[:-12]
            row = dict(user=excerpt+('…' if len(excerpt) < len(user) else ''), reply=reply[:180],
                       source=source, ms=proposal['ms'], status='preview' if task else 'answered')
            self.state.update(proposal=proposal, history=self.state['history'][-3:]+[row])
            self.turn = dict(id=proposal['turn'], row=row, ask=excerpt, action=result['action'], title=title,
                             board=board, goal=task and task['goal'])
            # Include this request's model measurements on the reliable reply
            # only. The broadcast snapshot contains one copy under last_llm.
            if self.state['llm_calls'] > calls_before:
                return dict(proposal, llm=self.state['last_llm'])
            return proposal
        finally:
            self.state.update(planning=False)

    def facts(self, turn):
        """What a reply may say, and the boards its colours and counts must match."""
        tray, stock = turn['board']
        holding = f"The tray holds {goals.tally(tray)}. The bench holds {goals.tally(stock)}."
        if turn['action'] == 'decline':
            return ('You cannot do that. You can only pack, unpack, rearrange or check blocks.',
                    'Sorry, I can only pack, unpack, rearrange or check blocks.', [tray, stock, tray+stock])
        if turn['action'] in _STUNTS:  # Fixed lines. Asked about chaos, Qwen insists it would never.
            return None, random.choice(_STUNTS[turn['action']]), []
        if not turn['goal']:
            return holding, holding, [tray, stock]
        goal = turn['goal']
        changed = [list((Counter(filter(None, a))-Counter(filter(None, b))).elements())
                   for a, b in ((goal, tray), (tray, goal))]
        begin = ('You are about to do this and nothing has moved yet' if self.skill.state['active'] else
                 'You will do this once your operator approves the plan')
        return (f"{begin}: {turn['title']}. When finished, the tray will hold {goals.tally(goal)}. "
                "Begin with I'll or I'm going to.",
                f"Okay, I'll {turn['title'][0].lower()+turn['title'][1:]}.", [goal, *changed])

    def outcome(self, turn):
        """What the arm may announce once its motion has ended."""
        status = turn['row']['status']
        if status == 'failed':
            return None, 'Sorry, I had to stop before finishing. Check the tray.', []
        if status != 'complete':
            raise ValueError('Nothing to announce.')
        if turn['action'] in _FINALE:
            return None, _FINALE[turn['action']], []
        tray, _ = layout(self.skill.store.snapshot()['observations']['arm/feedback'])
        return (f"You have finished: {turn['title']}. Both cameras checked it. The tray holds {goals.tally(tray)}. "
                'Begin with Done or All done.', f'All done. The tray holds {goals.tally(tray)}.', [tray])

    async def compose(self, data):
        """Word the reply to the latest request, then its result. Dashboards predating turns send their own text."""
        turn = self.turn
        if not turn or data.get('turn') != turn['id']:
            return data.get('text')
        key = 'done' if data.get('done') is True else 'spoken'
        if key not in turn:
            facts, fallback, boards = self.outcome(turn) if key == 'done' else self.facts(turn)
            tense = _FUTURE if key == 'done' else _PREMATURE if turn['goal'] else None
            with self.skill.trace.stage('reply', 'Qwen3 4B') as stage:
                try:
                    text = facts and faithful(await self.model.reply(turn['ask'], facts), boards, tense)
                except ValueError:
                    text = None
                if text is None:
                    text, stage['by'] = fallback, 'Local rules'
            turn[key] = turn['row'][key] = text
        return turn[key]

    def restock(self, data):
        """Answer a spoken request to shuffle. The dashboard then sends the usual scene change."""
        self.skill.trace.begin(keep='listen')
        with self.skill.trace.stage('plan', 'Local rules'):
            self.clear_plan()
            self.turn = dict(id=secrets.token_hex(6), row={}, action='shuffle', board=([], []), goal=None)
            return dict(action='shuffle', title='Restock the bench', source='Local rules', id=None,
                        turn=self.turn['id'], ms=0)

    def watch(self, task, row=None):
        self.clear_plan()
        self.paused = None
        if 'stunt' not in task:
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
            if 'stunt' in skill.state['order']:
                raise ValueError('This cannot be paused. Use Stop.')
            skill.fulfilment.pause_requested = True
            return dict(ok=True)
        if self.state['planning']:
            raise ValueError('A plan is already being prepared.')
        if op == 'scene':
            result = await skill.fulfilment.dispatch(data)
            self.reset()
            return result
        if op == 'plan':
            blocks = skill.fulfilment._ready(data).get('blocks')
            wrecked = blocks and any(b['held'] or b['broken'] is not None for b in blocks['items'])
            if blocks and goals.restock(data.get('instruction'), wrecked):
                return self.restock(data)
        board = self.read(data)
        if op == 'plan':
            return await self.plan(data, board)
        if op != 'execute':
            skill.trace.begin()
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
        result = await (skill.fulfilment.start_stunt(data, task['stunt'], task['title']) if 'stunt' in task else
                        skill.fulfilment.start_goal(data, task['goal'], task['title'], restore=task['restore']))
        self.watch(task, row)
        return result
