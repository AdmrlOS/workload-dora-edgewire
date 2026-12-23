"""Physical travel taught from the motor, for moving one joint by hand.

Limits live in one bus worker. A reconnect, driver fault or loss of shoulder
feedback invalidates them. They bound joint commands, not collisions between
links. The operator must verify clearance over the entire combined range.
"""
import math

# Simulator joint indices, zero based. Other servo models/IDs stay read-only.
SERVO_JOINTS = {(1, 'STS3095'): 1, (2, 'STS3095'): 3, (3, 'STS3250'): 2}
HARDWARE_SPEED = 5


class Travel:
    def __init__(self, bus, driver):
        self.can = bus == 'can'
        self.sts = bus == 'sts'
        self.driver = driver
        self.points = {}

    def _raw(self, unit):
        return self.driver.feedback.turns if self.can else unit['position']

    def _annotate(self, unit):
        key = unit['id'], unit['model']
        if unit['issue']:
            self.points.pop(key, None)
        points = self.points.get(key, {})
        limits = unit['limits'] = dict(negative=None, positive=None, ready=False,
                                      message='Mark both endpoints with torque off.')
        limits.update(points)
        if not self.can and key not in SERVO_JOINTS:
            limits['message'] = 'Unknown joint. Read only.'
            return
        if len(points) != 2 or unit['issue']:
            return
        low, high = sorted(points.values())
        if not low <= self._raw(unit) <= high:
            limits['message'] = 'Outside marked travel. Motion locked.'
            return
        if self.can:
            origin = self.driver.origin
            if origin is None:
                origin = self._raw(unit)
            # Hold resets zero. Convert the fixed absolute rotor limits to
            # tenths of a degree about that exact zero, rounding inward.
            low = math.ceil((low-origin)*450)
            high = math.floor((high-origin)*450)
        unit['low'] = max(unit['low'], low)
        unit['high'] = min(unit['high'], high)
        limits.update(ready=unit['low'] < unit['high'], message='Within marked travel.')

    def snapshot(self):
        state = self.driver.snapshot()
        if self.can and (not self.driver.fresh or self.driver.feedback.fault or
                         self.driver.estimate_unavailable):
            self.points.clear()
        for unit in state['units']:
            self._annotate(unit)
        return state

    def command(self, action, number, data, allowed):
        if action not in ('move', 'hold', 'teach', 'clear_limits'):
            if action == 'select':
                self.points.clear()
            return self.driver.command(action, number, data, allowed)
        if type(number) is not int:
            return 'Choose a motor.'
        self.driver.poll()
        state = self.snapshot()
        unit = next((u for u in state['units'] if u['id'] == number), None)
        if not unit or not self.can and (number, unit['model']) not in SERVO_JOINTS:
            return 'Unknown joint. Read only.'
        if unit['issue'] or not allowed():
            return unit['issue'] or 'Command expired.'
        if action in ('teach', 'clear_limits'):
            if (unit['torque'] or unit['moving'] or abs(unit['speed']) >= 1 or
                    self.can and not state['can_hold']):
                return 'Mark travel only with a supported, stationary joint and torque off.'
            key = number, unit['model']
            if action == 'clear_limits':
                self.points.pop(key, None)
                return None
            point = data.get('point')
            if point not in ('negative', 'positive'):
                return 'Choose a direction.'
            points = {**self.points.get(key, {}), point: self._raw(unit)}
            if len(points) == 2:
                span = abs(points['positive']-points['negative'])*(45 if self.can else 360/4096)
                # Reject identical points and ambiguous wraparound across encoder zero.
                if not 1 <= span < 180:
                    return 'Invalid endpoint separation or encoder wrap. Check the joint.'
            self.points[key] = points
            return None
        if not unit['limits']['ready']:
            return unit['limits']['message']
        if type(data.get('speed')) is not int or not 1 <= data['speed'] <= HARDWARE_SPEED:
            return 'Hardware speed limit is 5°/s.'
        if action == 'move':
            target = data.get('target')
            if type(target) is not int or not unit['low'] <= target <= unit['high']:
                return 'Target outside marked travel.'
        # Carry limits to the final fresh encoder check inside the driver.
        guarded = dict(data, bounds=sorted(self.points[number, unit['model']].values()))
        return self.driver.command(action, number, guarded, allowed)
