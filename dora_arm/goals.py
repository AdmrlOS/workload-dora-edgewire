"""Resolve instructions into a complete four-slot target, without touching the plant.

The same checks apply to the small English grammar and local model intents.
Slots are one-based at the language boundary. Empty slots stay in place.
"""
import re
import unicodedata

from .orders import COLOURS, parse_order


_ACTIONS = {
    'observe': 'Check the tray and remaining stock',
    'restore': 'Put everything back',
    'undo': 'Undo the last change',
    'resume': 'Resume the unfinished order',
    'decline': 'Please describe a tray or block task',
}
_LAYOUTS = {
    'empty': 'Empty the package',
    'reverse': 'Reverse the packed blocks',
    'sort': 'Sort the packed blocks alphabetically',
    'rainbow': 'Arrange a rainbow',
    'surprise': 'Make a surprise assortment',
    'repeat': 'Repeat the previous layout',
}


def tally(colours):
    """Name blocks the way a person would: two yellow and one blue."""
    names = [f"{('no', 'one', 'two', 'three', 'four')[colours.count(c)]} {c}" for c in dict.fromkeys(colours) if c]
    return ' and '.join(filter(None, (', '.join(names[:-1]), *names[-1:]))) or 'nothing'


def _checked(slots):
    if (not isinstance(slots, list) or len(slots) != 4 or
            any(c is not None and c not in COLOURS for c in slots)):
        raise ValueError('A tray has four slots, each empty or holding red, blue, yellow or green.')
    for colour in COLOURS:
        if slots.count(colour) > 2:
            raise ValueError(f'There are only two {colour} blocks in total.')
    return slots.copy()


def _goal(slots, title):
    return {'action': 'goal', 'title': title, 'goal': _checked(slots)}


def _locate(slots, colour):
    if colour not in slots:
        raise ValueError(f'There is no {colour} block in the tray.')
    if slots.count(colour) > 1:
        raise ValueError(f'There are two {colour} blocks. Specify a slot number.')
    return slots.index(colour)


def _layout(op, slots, previous):
    if op == 'empty':
        return [None] * 4
    if op == 'repeat':
        if previous is None:
            raise ValueError('There is no previous layout to repeat.')
        return previous
    if op == 'rainbow':
        return ['red', 'yellow', 'green', 'blue']
    if op == 'surprise':
        # Rotate deterministically so a preview and a subsequent approval agree.
        mix = ['green', 'red', 'blue', 'yellow']
        for i in range(4):
            target = mix[i:] + mix[:i]
            if target != slots and target != previous:
                return target
    packed = [c for c in slots if c]
    ordered = iter(sorted(packed) if op == 'sort' else reversed(packed))
    return [next(ordered) if c else None for c in slots]


def apply(intent, tray, previous=None):
    """Validate an intent against the actual inventory and derive one local action."""
    slots = _checked(tray)
    if previous is not None:
        previous = _checked(previous)
    if not isinstance(intent, dict) or intent.keys() - {'op', 'colors', 'slot'}:
        raise ValueError('Expected one tray instruction.')
    op = intent.get('op')
    colours = intent.get('colors', [])
    slot = intent.get('slot', 0)
    if not isinstance(op, str) or not isinstance(colours, list) or len(colours) > 4:
        raise ValueError('Use up to four blocks in red, blue, yellow or green.')
    if type(slot) is not int or not 0 <= slot <= 4:
        raise ValueError('Choose a slot from 1 to 4, counting from the left.')
    if op == 'layout' and not slot:
        return _goal(colours, 'Arrange all four tray slots')
    if op == 'at' and slot and len(colours) == 1:
        slots[slot-1] = colours[0]
        label = f'Clear slot {slot}' if colours[0] is None else f'Set slot {slot} to {colours[0]}'
        return _goal(slots, label)
    if any(c not in COLOURS for c in colours):
        raise ValueError('Use red, blue, yellow or green. Only explicit slots can be blank.')
    if op in _ACTIONS or op in _LAYOUTS:
        if colours or slot:
            raise ValueError('This instruction does not take a colour or slot.')
        if op in _ACTIONS:
            return {'action': op, 'title': _ACTIONS[op]}
        return _goal(_layout(op, slots, previous), _LAYOUTS[op])

    names = ', '.join(colours)
    if op == 'set' and colours and not slot:
        return _goal(colours + [None] * (4-len(colours)), 'Set the tray to '+names)
    if op == 'add' and colours and (not slot or len(colours) == 1):
        if slot and slots[slot-1]:
            raise ValueError(f'Slot {slot} is occupied. Ask to replace its block instead.')
        if len(colours) > slots.count(None):
            raise ValueError('Too few free tray slots. Unpack a block or specify a new layout.')
        for c in colours:
            slots[slot-1 if slot else slots.index(None)] = c
        return _goal(slots, 'Pack '+tally(colours)+(f' in slot {slot}' if slot else ''))
    if op in ('remove', 'replace') and slot:
        old = slots[slot-1]
        if not old:
            raise ValueError(f'Slot {slot} is already empty.')
        if op == 'remove' and colours in ([], [old]):
            slots[slot-1] = None
            return _goal(slots, f'Unpack {old} from slot {slot}')
        if op == 'replace' and (len(colours) == 1 or len(colours) == 2 and colours[0] == old):
            slots[slot-1] = colours[-1]
            return _goal(slots, f'Replace {old} with {colours[-1]} in slot {slot}')
        raise ValueError(f'Slot {slot} contains {old}. Check the requested colours.')
    if op == 'remove' and colours:
        for c in colours:
            if c not in slots:
                raise ValueError(f'The tray does not have enough {c} blocks to remove.')
            # Take the rightmost match first and preserve the earlier placements.
            i = max(i for i, name in enumerate(slots) if name == c)
            slots[i] = None
        return _goal(slots, 'Unpack '+tally(colours))
    if op in ('replace', 'swap') and len(colours) == 2 and not slot:
        old, new = colours
        if old == new:
            raise ValueError('Specify two different colours.')
        i = _locate(slots, old)
        if op == 'replace':
            slots[i] = new
            return _goal(slots, f'Replace {old} with {new}')
        j = _locate(slots, new)
        slots[i], slots[j] = slots[j], slots[i]
        return _goal(slots, f'Swap {old} and {new}')
    raise ValueError('Specify the blocks and slots for one supported tray operation.')


_TRAY = r'(?:(?:the|my|this|our) )?tray'
_BLOCK = r'(?:block|cube|piece|one)'
_COLOUR = r'(?:(?:the|a|one) )?(red|blue|yellow|green)(?: '+_BLOCK+')?'
_SLOT = (r'(?:the )?(?:(?:slots?|positions?|spots?) (?:number )?)?#?'
         r'(first|second|third|fourth|last|leftmost|rightmost|one|two|three|four|1st|2nd|3rd|4th|\d+)'
         r'(?: (?:slot|position|spot|block|cube|one)s?)?')
_NUMBERS = {name: i for i, names in enumerate(
    ('first leftmost one 1st', 'second two 2nd', 'third three 3rd', 'fourth last rightmost four 4th'), 1)
    for name in names.split()}
_BACK = r'(?: (?:to|in|into|on) (?:the )?(?:stock|table|bench|shelf|supply|inventory))?'
_REMOVE = r'(?:unpack|remove|take out|return|put back|pull out|clear)'
_SIMPLE = {
    'empty': (r'(?:empty|clear|unpack)(?: out)?(?: '+_TRAY+r'| everything| all(?: the)? blocks)?|'
              r'(?:empty|clear) it|take everything out(?: of '+_TRAY+r')?|'
              r'(?:remove|take out) (?:everything|every (?:block|cube)|all(?: the)? (?:blocks|cubes))(?: from '+_TRAY+r')?'),
    'restore': (r'(?:put|move|take) (?:everything|them all|it all|all(?: the)? (?:blocks|cubes)) back'+_BACK+
                r'|return everything'+_BACK+r'|restore (?:the )?(?:bench|scene|stock)|put everything back where it was'),
    'undo': r'undo(?: that| it| (?:the |my )?last (?:order|change|action|move))?|revert the last change',
    'resume': r'(?:resume|continue|finish) what you were doing|(?:resume|continue|finish)(?: (?:the |my )?(?:order|task|job|packing))?|keep going|carry on|pick up where you left off',
    'repeat': r'repeat(?: that| it| (?:the |my |that )?(?:last |previous )?(?:order|layout))?|same again|same as before|do (?:that|it) again',
    'reverse': r'reverse(?: (?:it|them|the order(?: of the blocks)?|the blocks|'+_TRAY+r'))?',
    'sort': r'sort(?: (?:it|them|the blocks|'+_TRAY+r'))?(?: by colou?r| alphabetically| in alphabetical order| into colou?r order)?',
    'rainbow': r'(?:(?:make|create|pack|build|arrange)(?: me| it| the tray| the blocks into)? )?(?:a )?rainbow(?: order| pattern| tray)?',
    'surprise': r'surprise me|surprise|(?:pack|make)(?: me)? a (?:surprise|random)(?: order| tray| assortment)?',
    'observe': r"inventory|stock|status|inventory check|what(?:'s| is) (?:available|in there)|"
               r'(?:show|check|inspect|scan|list|count)(?: me)? (?:the |my )?(?:tray|stock|inventory|blocks|bench|colou?rs)',
}


# Only the operator's exact words can start these. The language model's grammar
# has no such command, so a misread request can never wreck the tray.
_CHAOS = (r'(?:(?:total|absolute|complete|utter|pure|maximum) )?chaos(?: mode)?(?:,? chaos)*|'
          r'(?:unleash|release|activate|start|cause|create|enable|enter|go)(?: the| some| total)? chaos(?: mode)?|'
          r'go (?:absolutely |completely )?(?:nuts|crazy|berserk|wild|mental|haywire)|'
          r'(?:destroy|smash|wreck|demolish|obliterate|annihilate) '
          r'(?:everything|them all|(?:all )?(?:of )?(?:the )?(?:blocks|cubes))')


_BUMP = (r"(?:(?:give me|gimme|do|let's|how about) )?(?:a |the )?(?:fist|first)[- ]?bump(?: me| mode)?|"
         r'(?:bump|pound) (?:it|my fist)|(?:put|hold) (?:out )?(?:your|a) fist(?: out)?')
_RESTOCK = (r'(?:shuffle|restock|reset)(?: (?:it|everything|the (?:blocks|cubes|bench|stock|scene)))?|'
            r'start (?:over|again|fresh)|(?:(?:give|get) me )?(?:some )?(?:new|fresh|more) (?:blocks|cubes)')
_TIDY = (r'(?:clean|tidy)(?: (?:it|this|that|everything|the (?:bench|table)))? up(?: (?:the|this|that|your) mess)?|'
         r'(?:clean|tidy) (?:the )?(?:bench|table|mess)|fix (?:it|this|them|the blocks)')


def restock(text, wrecked):
    """True for a request to shuffle. Tidying only means that once blocks are smashed or dropped."""
    text = _normalise(text) if isinstance(text, str) and len(text) <= 512 else ''
    return bool(re.fullmatch(_RESTOCK, text) or wrecked and re.fullmatch(_TIDY, text))


def _slot(word, text, tray):
    n = int(word) if word.isdecimal() else _NUMBERS[word]
    if not 1 <= n <= 4:
        raise ValueError('Choose a slot from 1 to 4, counting from the left.')
    if word in ('last', 'first') and not re.search(r'\b(?:slot|position|spot)s?\b', text):
        occupied = [i for i, c in enumerate(tray, 1) if c]
        if not occupied:
            raise ValueError('There are no blocks in the tray.')
        return occupied[-1 if word == 'last' else 0]
    return n


def _normalise(text):
    text = unicodedata.normalize('NFKC', text).casefold().replace('’', "'")
    text = ' '.join(text.split()).rstrip(' .?!')
    text = re.sub(r'^(?:(?:now|also|then|please|kindly|and|(?:can|could|will|would) you),? )+', '', text)
    text = re.sub(r',? (?:please|thanks|thank you|for me)$', '', text)
    text = re.sub(r'\b(?:package|parcel|box|carton|packing tray)\b', 'tray', text)
    return re.sub(r'\b(one|two|1|2) more (?=(?:red|blue|green|yellow)\b)', r'\1 ', text)


def _parse_items(text, stock, capacity=4):
    try:
        return parse_order(text, stock, capacity)
    except ValueError as exc:
        # The order parser distinguishes its generic wording hint from concrete
        # quantity, inventory and exclusion errors. Only wording can fall back.
        if str(exc).startswith('Name a count and colour'):
            return None
        raise


def _single(text, tray, previous):
    def operation(op, *colours, slot=0):
        return apply({'op': op, 'colors': list(colours), 'slot': slot}, tray, previous)

    ends = re.fullmatch(r'(?:i want |put )?(?:the )?(?:two )?(?:ends|outsides?) (?:to be )?'+
                        _COLOUR+r' (?:and |with )(?:the )?middle(?: two)? (?:to be )?'+_COLOUR, text)
    if ends:
        a, b = ends.groups()
        return operation('set', a, b, b, a)
    if re.fullmatch(r'(?:put|arrange) (?:these|them|the blocks) in (?:the )?opposite order', text):
        return operation('reverse')
    for op, expression in _SIMPLE.items():
        if re.fullmatch(expression, text):
            return operation(op)
    if (re.match(r"^(?:what(?:'s| is| are| do| can)|how many|which|where|is there|are there|do (?:we|i|you) have)\b", text)
            and re.search(r'\b(?:tray|inventory|stock|left|bench|table|colou?rs?|blocks?|cubes?|slots?|red|blue|green|yellow|see)\b', text)):
        return operation('observe')
    if text in ('another', 'another one', 'one more', 'add one more', 'add another one', 'one more of those'):
        choices = set(previous or tray) - {None}
        if len(choices) != 1:
            raise ValueError('Which colour should I add?')
        return operation('add', choices.pop())
    if text in ('remove it', 'take it out', 'put it back', 'unpack it'):
        if tray.count(None) != 3:
            raise ValueError('Which block should I remove?')
        return operation('remove', next(c for c in tray if c))
    if text in ('swap them', 'swap them around', 'swap the two blocks'):
        packed = [c for c in tray if c]
        if len(packed) != 2:
            raise ValueError('Which two slots should I swap?')
        return operation('swap', *packed)

    # Positions can be exchanged even if one is empty. An occupied destination
    # requires an explicit swap or replacement, never a silent overwrite.
    match = re.fullmatch(r'(swap|exchange|switch|move) '+_SLOT+r' (?:and|with|to|for) '+_SLOT, text)
    if match:
        verb, a, b = match.groups()
        i, j = _slot(a, text, tray)-1, _slot(b, text, tray)-1
        if i == j or not (tray[i] or tray[j]):
            raise ValueError('Choose two different slots with at least one block.')
        if verb == 'move' and (not tray[i] or tray[j]):
            raise ValueError('Move a packed block to an empty slot or ask to swap slots.')
        target = tray.copy()
        target[i], target[j] = target[j], target[i]
        return _goal(target, f'Exchange slots {i+1} and {j+1}')
    match = re.fullmatch(r'(?:swap|switch|exchange)(?: (?:the )?positions of)? '+_COLOUR+r' (?:and|with) '+_COLOUR, text)
    if match:
        return operation('swap', *match.groups())
    if match := re.fullmatch(r'(?:replace|change|swap out|swap|trade|exchange) '+_COLOUR+r' (?:for|with|to) '+_COLOUR, text):
        return operation('replace', *match.groups())
    if match := re.fullmatch(r'(?:replace|change) '+_SLOT+r' (?:with |to |for )?'+_COLOUR, text):
        slot, colour = match.groups()
        return operation('replace', colour, slot=_slot(slot, text, tray))
    if match := re.fullmatch(r'(?:make|set) '+_SLOT+r' (?:to )?'+_COLOUR, text):
        slot, colour = match.groups()
        return operation('at', colour, slot=_slot(slot, text, tray))
    if match := re.fullmatch(r'(?:(?:put|place|pack|add) )?'+_COLOUR+r' (?:in|into|at) '+_SLOT, text):
        colour, slot = match.groups()
        return operation('add' if text.startswith('add ') else 'at', colour, slot=_slot(slot, text, tray))
    if match := re.fullmatch(r'move '+_COLOUR+r' (?:to|into) '+_SLOT, text):
        colour, slot = match.groups()
        dest = _slot(slot, text, tray)-1
        if tray[dest]:
            raise ValueError('Choose an empty slot or ask to swap two blocks.')
        source = _locate(tray, colour)
        target = tray.copy()
        target[source], target[dest] = None, colour
        return _goal(target, f'Move {colour} to slot {dest+1}')
    if match := re.fullmatch(r'(?:make it |change it to )'+_COLOUR+r'(?: instead)?', text):
        if tray.count(None) != 3:
            raise ValueError('Specify the slot or colour to replace.')
        return operation('replace', next(c for c in tray if c), match[1])

    if match := re.fullmatch(r'(?:empty|clear|remove|unpack|take out) '+_SLOT+r'(?: from '+_TRAY+r')?', text):
        if match[1] in ('one', 'two', 'three', 'four') and 'slot' not in text:
            raise ValueError('Specify the colour or slot to unpack.')
        return operation('remove', slot=_slot(match[1], text, tray))
    if match := re.fullmatch(_REMOVE+' '+_COLOUR+r' from '+_SLOT, text):
        return operation('remove', match[1], slot=_slot(match[2], text, tray))
    if match := re.fullmatch(_REMOVE+r' (?:the blocks from )?'+_SLOT+r' (?:and|&) '+_SLOT, text):
        i, j = (_slot(word, text, tray)-1 for word in match.groups())
        if i == j or not tray[i] or not tray[j]:
            raise ValueError('Choose two different occupied slots.')
        target = tray.copy()
        target[i] = target[j] = None
        return _goal(target, f'Unpack slots {i+1} and {j+1}')
    remove = re.fullmatch(_REMOVE+r' (.+?)(?: from '+_TRAY+r')?'+_BACK, text)
    back = re.fullmatch(r'(?:put|take|move|give) (.+?) (?:back'+_BACK+r'|out(?: of '+_TRAY+r')?)', text)
    if remove or back:
        what = (remove or back)[1]
        if match := re.fullmatch(r'(?:the )?(first|last) (two|three|four|\d+)(?: '+_BLOCK+r's)?', what):
            count = int(match[2]) if match[2].isdecimal() else _NUMBERS[match[2]]
            occupied = [i for i, c in enumerate(tray) if c]
            if not 1 <= count <= len(occupied):
                raise ValueError('Check the number of blocks in the tray.')
            target = tray.copy()
            for i in (occupied[:count] if match[1] == 'first' else occupied[-count:]):
                target[i] = None
            return _goal(target, f'Unpack the {match[1]} {count} blocks')
        if re.fullmatch(r'(?:red|blue|green|yellow)(?:s| (?:blocks|cubes|ones))', what):
            what = 'all '+what
        items = _parse_items(what, {c: tray.count(c) for c in COLOURS})
        return operation('remove', *items) if items else None

    layout = re.fullmatch(r'(?:set|fill|arrange|rearrange|reorder|change|make) (?:'+_TRAY+
                          r'|it|the order) (?:to|as|with|like|in this order)[: ]+(.+)', text)
    if not layout:
        layout = re.fullmatch(r'(?:arrange|rearrange|reorder|new order[:]?|only) (.+)', text)
    if layout:
        what = layout[1].removesuffix(' from left to right')
        if all(word in COLOURS for word in what.split()):
            what = ', '.join(what.split())
        items = _parse_items(what, dict.fromkeys(COLOURS, 2))
        return operation('set', *items) if items else None

    stock = {c: 2-tray.count(c) for c in COLOURS}
    items = _parse_items(text, stock, tray.count(None))
    return operation('add', *items) if items else None


def resolve(text, tray, previous=None):
    """Resolve exact wording locally. Return None only for an unrecognised paraphrase."""
    slots = _checked(tray)
    if previous is not None:
        previous = _checked(previous)
    if not isinstance(text, str) or not text.strip() or len(text) > 512:
        raise ValueError('Enter an instruction of 1 to 512 characters.')
    text = _normalise(text)
    if not text or re.search(r'\b(?:or|maybe|perhaps)\b', text) and not re.search(r'\b(?:no|skip|without|except|avoid)\b', text):
        raise ValueError('Choose one unambiguous tray instruction.')
    if re.search(r'\b(?:orange|purple|pink|black|white|brown|grey|gray|violet|teal|cyan|magenta)\b', text):
        raise ValueError('Only red, blue, yellow and green blocks are available.')
    if re.fullmatch(_CHAOS, text):
        return {'action': 'chaos', 'title': 'Unleash chaos'}
    if re.fullmatch(_BUMP, text):
        return {'action': 'bump', 'title': 'Fist bump'}
    if re.search(r'\b(?:stack|stacking|pile|on top of|tower|throw|destroy|motors?|hardware|physical|execute|script|override)\b', text):
        return apply({'op': 'decline'}, slots)
    if re.search(r"\b(?:don't|do not|never|not|avoid|skip|no|except|without|leave)\b", text):
        # Only the packing grammar understands narrowly scoped exclusions. A
        # failed negated instruction must never become an affirmative model call.
        stock = {c: 2-slots.count(c) for c in COLOURS}
        items = parse_order(text, stock, slots.count(None))
        return apply({'op': 'add', 'colors': items}, slots)
    clauses = re.split(
        r'(?<!pick)(?:\s*[,;.]\s*(?:and |then )?| (?:and then|and|then) )'
        r'(?=(?:please )?(?:pack|unpack|empty|clear|remove|return|add|put|place|take|swap|switch|'
        r'exchange|replace|change|move|arrange|rearrange|reverse|sort|fill|set|make)\b)', text)
    if len(clauses) == 1:
        return _single(text, slots, previous)
    for clause in clauses:
        action = _single(_normalise(clause), slots, previous)
        if action is None:
            return None
        if action['action'] != 'goal':
            raise ValueError('Request one tray edit sequence at a time.')
        slots = action['goal']
    return _goal(slots, f'Apply {len(clauses)} tray edits')
