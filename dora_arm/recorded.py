"""Map STS registers into the original, continuous physical-arm recording.

All ranges are in the coordinate system of the first sweep, keyed by STS ID.
The worker only sends short absolute goals on the same single-turn branch.
"""
import time

# arm-pose.csv. The interval midpoints on J2 and J3 can be mapped to 2048
# by the respective position offsets. Never assume a saved offset on startup.
WINDOWS = {
    1: dict(rest=2190, low=1976, high=4200),
    3: dict(rest=3921, low=1306, high=4499),
    2: dict(rest=3101, low=2653, high=3355),
}
OFFSETS = {1: 1040, 3: 854, 2: 0}
LEAD = 28
J1_REST = 1136
TURN = 8 * 16384


def span(u):
    """One unambiguous lift of a raw position into a sub-turn interval."""
    w, raw, offset = WINDOWS.get(u['id']), u['position'], u.get('offset')
    if (not w or type(raw) is not int or type(offset) is not int or
            offset not in (0, OFFSETS[u['id']]) or not 0 <= u['low'] <= raw <= u['high'] <= 4095):
        return None
    at = w['low'] + (raw+offset-w['low']) % 4096
    if at > w['high']:
        return None
    shift = at-raw
    return dict(w, offset=offset, position=at, start=max(w['low'], u['low']+shift),
                end=min(w['high'], u['high']+shift))


def sts_block(units, number):
    from .travel import SERVO_JOINTS
    if (type(number) is not int or number not in WINDOWS or len(units) != len(WINDOWS)
            or {(u['id'],u['model']) for u in units} != set(SERVO_JOINTS)):
        return 'Check the three recorded servo IDs and models.'
    for u in units:
        i, goal = u['id'], u['target']
        if u['issue']:
            return u['issue']
        if any(u.get('limits',{}).get(k) is not None for k in ('negative','positive')):
            return 'Manual travel marks are active. Use the taught controls.'
        window = span(u)
        if not window or u.get('phase') != 12:
            return f'Check ID {i} position and servo configuration.'
        if u['torque']:
            if (type(goal) is not int or abs(goal-u['position']) > LEAD+4 or
                    not window['start'] <= goal+window['position']-u['position'] <= window['end']):
                return f'Check the active goal on ID {i}.'
        elif goal is not None:
            return f'Unexpected goal on ID {i}.'
        if i != number or not u['torque']:
            if (u['moving'] or not abs(u['speed']) < 1 or
                    goal is not None and abs(goal-u['position']) > 6):
                return f'Wait for ID {i} to settle.'
    return ''


def j1_count(can):
    if (not can.get('connected') or can.get('stale') or can.get('nodes') != [1]
            or can.get('node') != 1 or can.get('active') or not can.get('reading_counts')
            or len(can['units']) != 1):
        return None
    u = can['units'][0]
    s, c = u.get('shadow_count'), u.get('count_in_cpr')
    if (u['id'] == 1 and u['model'] == 'GIM6010-8' and not u['issue'] and not u['torque']
            and not u['moving'] and u.get('estimate_unavailable')
            and type(s) is int and type(c) is int and 0 <= c < 16384 and (s-c) % 16384 == 11344):
        return s
    return None


class Recorded:
    """Require fresh readings from both workers and a steady hanging shoulder."""
    def __init__(self):
        self.previous = None
        self.steady = False

    def reset(self):
        self.previous = None
        self.steady = False

    def check(self, buses, can, sts):
        now = time.monotonic()
        if (not sts.get('connected') or sts.get('stale') or
                any(not 0 <= now-b.updated < .35 or b.connecting or not b.process for b in buses.values())):
            self.reset()
            return 'Wait for both motor connections.'
        count = j1_count(can)
        if count is None or min(abs(count-p) for p in (J1_REST,1544)) > 182:
            self.reset()
            return 'Check J1 direct counts and the hanging pose.'
        stamp = buses['can'].updated
        if self.previous is None or stamp > self.previous[0]:
            self.steady = bool(self.previous and stamp-self.previous[0] < .35 and
                               abs(count-self.previous[1]) <= 36)
            self.previous = stamp, count
        return '' if self.steady else 'Wait for J1 to settle.'

    def view(self, buses, can, sts):
        common = self.check(buses, can, sts)
        result = {}
        for u in sts['units']:
            i = u['id']
            if i in WINDOWS:
                r = span(u)
                result[str(i)] = dict(r or WINDOWS[i], block=common or sts_block(sts['units'],i))
        count = j1_count(can)
        if count is not None:
            can = dict(can, units=[dict(can['units'][0], direct_deg=round((count-J1_REST)*360/TURN, 2))])
        return result, can
