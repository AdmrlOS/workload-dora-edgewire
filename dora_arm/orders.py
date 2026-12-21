"""Offline order entry for the simulated four-colour packing tray."""
import re
import unicodedata
from collections import Counter


COLOURS = ('red', 'blue', 'yellow', 'green')
_NUMBERS = dict(zip('zero one two three four five six seven eight nine ten'.split(), range(11)))
_NUMBERS.update(a=1, an=1, another=1, both=2, pair=2, couple=2)
_COUNT = r'\d+|' + '|'.join(_NUMBERS)
_COLOUR = r'(?:' + '|'.join(COLOURS) + r')s?'
_NOUN = r'blocks?|cubes?|pieces?|ones?|bricks?'
_VERB = (r'pick and (?:place|pack)|pick(?: up)?|pack|put|place|sort(?: out)?|collect|move|'
         r'grab|bring|give|take|get|fetch|load|send|deliver|select|gather|order|add')
_NEGATIVE = (r"except(?: for)?|excluding|without|avoid|skip|omit|ignore|leave out|leave|"
             r"do not|don't|no|not")
_DESTINATION = r'(?:in|into|onto|on|to|for) (?:(?:the|my|a|our|this) )?(?:packing )?tray'
_HELP = 'Name a count and colour for each item, for example “two red and one blue”.'


class _Reader:
    """Consume a complete instruction from left to right, including exclusions."""

    def __init__(self, text):
        text = unicodedata.normalize('NFKC', text).lower().replace('’', "'").replace('×', 'x')
        text = re.sub(r'(?<=\d)(?=[a-z])|(?<=x)(?=\d)', ' ', text)
        text = re.sub(r'\ball but (?!not\b)', 'all except ', text)
        text = re.sub(r'\b(one|1) (?:block |cube )?(?:of each|of every|per) colou?r\b', 'one of each', text)
        text = re.sub(r'[&+]', ' and ', text)
        text = re.sub(r'[—–]', ',', text)
        text = re.sub(r'([,;.!?:])', r' \1 ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        # Strip only complete courtesy phrases at the boundary of the request.
        self.rest = re.sub(r'(?:[ .,;!?]+(?:please|thank you|thanks|for me|only))*[ .!?]*$', '', text)
        self.rest = re.sub(r'[ .,;!]+(?:(?:and|but) )?leave the (?:rest|others) alone$', '', self.rest)

    def take(self, pattern):
        match = re.match(r'(?:' + pattern + r')(?= |$)', self.rest)
        if match:
            self.rest = self.rest[match.end():].lstrip()
            return match.group()
        return ''

    def count(self):
        word = self.take(_COUNT)
        if not word:
            return None
        if word in ('a', 'an'):
            word = self.take('pair|couple') or word
        count = int(word) if word.isdecimal() else _NUMBERS[word]
        if not count:
            raise ValueError('Use a positive quantity, or say “skip” followed by a colour.')
        return count

    def item(self, negative, previous, shared):
        definite = self.take('the')
        all_of = self.take('all|every|everything')
        count = None if all_of else self.count()
        if all_of or count:
            self.take('x|of')
            self.take('the')
        if not negative and (not all_of or all_of == 'every') and self.take('each|every'):
            self.take('colou?r|kind|type')
            self.take(_NOUN)
            return '*', count or 1
        if not negative and all_of == 'every' and self.take('colou?r'):
            return '*', 1
        colour = self.take(_COLOUR)
        if not colour:
            if not negative and all_of:
                self.take(_NOUN)
                return '*', 'all'
            if negative == 'except' and count and len(previous) == 1 and previous[0][1] == 'all':
                self.take('block|cube')
                return previous[0][0], count
            raise ValueError(_HELP + ' Available colours are red, blue, yellow and green.')
        noun = '' if re.match(r'one '+_COLOUR+r'\b', self.rest) else self.take(_NOUN)
        if self.take('x|:'):
            if count or all_of or not (count := self.count()):
                raise ValueError('Specify one quantity per colour.')
        plural = colour.endswith('s') or noun.endswith('s')
        colour = colour.rstrip('s')
        if negative:
            if count and negative != 'except':
                raise ValueError('Exclude a colour by name, or specify exactly how many to pack.')
            return colour, count
        if all_of or count is None and (shared == 'all' or definite and plural):
            return colour, 'all'
        if shared and count and shared != 'all':
            raise ValueError('Use either a shared count or one count per colour.')
        if not count and shared is None and (plural or previous and previous[-1][1] == 2):
            raise ValueError('How many '+colour+' blocks? Say “one”, “two” or “all”.')
        return colour, count or shared or 1

    def read(self):
        self.take(r'(?:hi|hello|hey)(?: ,)?')
        self.take(r'(?:please|kindly)(?: ,)?')
        self.take(r"(?:could|can|would|will) you|(?:could|can|may) i (?:have|get)|"
                  r"i(?: would|'d) like(?: to)?|i (?:want|need)(?: to)?|let me have")
        self.take(r'(?:please|kindly)(?: ,)?')
        self.take(r'(?:(?:fill|pack|prepare) )?(?:(?:my|this|the|an) )?order (?:of|with|for|:)')
        self.take(r'(?:fill|load|pack) (?:my |the )?tray with')
        self.take('only|just')
        shared = None
        # Explicit shared quantities can appear before or after a colour list.
        if re.search(r'\b'+_COLOUR+r'\b.* (?:one|two|1|2) each$', self.rest):
            self.rest, count, _ = self.rest.rsplit(' ', 2)
            self.rest = self.rest.removesuffix(' ,')
            shared = int(count) if count.isdecimal() else _NUMBERS[count]
        requested, excluded = [], {}
        negative = ''
        leave = False
        while True:
            self.take('please|kindly')
            action = self.take(_VERB)
            if action:
                negative = ''
                if shared == 'all':
                    shared = None
                self.take('me|us')
                self.take('just|only|exactly')
            exclusion = self.take(_NEGATIVE)
            if exclusion:
                negative = 'except' if exclusion.startswith('except') else exclusion
                leave = leave or exclusion == 'leave'
                if exclusion in ("don't", 'do not'):
                    if not self.take(_VERB+'|touch|use|include'):
                        raise ValueError('Specify the colour to leave out.')
                self.take('any')
            if not negative and (each := self.take(r'(?:one|two|1|2) each (?:of|:)')):
                word = each.split()[0]
                shared = int(word) if word.isdecimal() else _NUMBERS[word]
            colour, amount = self.item(negative, requested, shared)
            if negative:
                if colour in excluded:
                    raise ValueError('Specify each excluded colour only once.')
                excluded[colour] = amount
                if leave and self.take('alone|out|behind|untouched|where they are'):
                    leave = False
            else:
                requested.append((colour, amount))
                if amount == 'all' and colour != '*':
                    shared = 'all'
                elif shared == 'all':
                    shared = None
            self.take(_DESTINATION)
            if not self.rest:
                break
            sep = self.take(r'[,;.!?]')
            join = self.take(r'and then|and|plus|then|followed by|along with|as well as|but')
            if negative and not join:
                join = self.take('or')
            if not sep and not join and not re.match(r'(?:'+_NEGATIVE+'|'+_COUNT+r')\b', self.rest):
                raise ValueError(_HELP + ' Check the rest of your instruction.')
            if join == 'but' and not re.match(r'(?:'+_NEGATIVE+r')\b', self.rest):
                raise ValueError('Say which colours to exclude after “but”.')
            if sep in ('.', ';', '!', '?'):
                negative, shared = '', None
        if leave:
            raise ValueError('Say “leave the green ones alone” or “skip green”.')
        if not requested:
            raise ValueError('Specify the blocks to pack as well as any colours to leave out.')
        return requested, excluded


def parse_order(text: str, available: dict[str, int], capacity: int = 4) -> list[str]:
    """Return every requested slot, in order, or reject the entire instruction."""
    if not isinstance(text, str) or not text.strip() or len(text) > 512:
        raise ValueError('Enter a packing order of 1 to 512 characters.')
    if (type(capacity) is not int or not 0 <= capacity <= 4 or not isinstance(available, dict)
            or any(c not in COLOURS or type(n) is not int or not 0 <= n <= 2 for c, n in available.items())):
        raise ValueError('Check the tray capacity and available block counts.')
    requested, excluded = _Reader(text).read()
    if len(requested) > 1 and any(c == '*' for c, _ in requested):
        raise ValueError('List individual quantities or use one group with exclusions.')
    result = []
    remaining = Counter(available)
    for name, amount in requested:
        for colour in COLOURS if name == '*' else (name,):
            count = available.get(colour, 0) if amount == 'all' else amount
            if colour in excluded:
                omit = excluded.pop(colour)
                if name == '*' and omit is None:
                    continue
                if amount != 'all' or omit is None or omit >= count:
                    raise ValueError('You requested and excluded '+colour+'. Specify how many to pack.')
                count -= omit
            if name == '*' and amount == 'all' and count == 0:
                continue
            if count > remaining[colour] or not count:
                raise ValueError(f'Only {available.get(colour, 0)} {colour} blocks available. Adjust the order.')
            remaining[colour] -= count
            result.extend([colour] * count)
    if not result or any(n is not None for n in excluded.values()):
        raise ValueError('Check the exclusions and specify the colours to pack.')
    if len(result) > capacity:
        raise ValueError(f'This order needs {len(result)} slots. The tray has {capacity} free.')
    return result
