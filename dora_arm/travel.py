"""Physical travel taught from the motor, or bounded STS slider goals.

Limits live in one bus worker. A reconnect, driver fault or loss of shoulder
feedback invalidates them. They bound joint commands, not collisions between
links. The operator must verify clearance over the entire combined range.
"""
import math

# Simulator joint indices, zero based. Other servo models/IDs stay read-only.
SERVO_JOINTS = {(1, 'STS3095'): 1, (2, 'STS3095'): 3, (3, 'STS3250'): 2}
# The installed twist rotates the elbow with the upper arm. The demo models J5.
DEMO_SERVO_JOINTS = {**SERVO_JOINTS, (3, 'STS3250'): 4}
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

    def _drive(self, number, data, allowed):
        from .recorded import LEAD, WINDOWS, span, sts_block

        if not self.sts or type(number) is not int or number not in WINDOWS:
            return 'Choose a recorded STS joint.'
        if self.points:
            return 'Clear manual travel marks before using a recorded range.'
        expected, target, offset = (data.get(k) for k in ('expected', 'target', 'offset'))
        torque = data.get('expected_torque')
        if any(type(v) is not int for v in (expected, target, offset)) or type(torque) is not bool:
            return 'Check the slider target and live servo reading.'
        self.driver.poll()
        units = self.snapshot()['units']
        if reason := sts_block(units, number):
            return reason
        unit = self.driver.units[number]
        window = span(next(u for u in units if u['id'] == number))
        if not window or offset != window['offset'] or not window['start'] <= target <= window['end']:
            return 'Check the servo offset and stay on the current recorded interval.'
        # Translate the whole interval on one branch. Never reduce a goal
        # modulo 4096 or cross the physical servo's single-turn boundary.
        shift = window['position']-unit.position
        bounds = window['start']-shift, window['end']-shift
        if (not bounds[0] <= expected <= bounds[1] or bool(unit.torque) is not torque
                or abs(unit.position-expected) > LEAD
                or not torque and (unit.position != expected or not unit.stationary)):
            return 'Servo position, speed or torque changed. Wait for fresh feedback.'
        for i, servo in self.driver.units.items():
            if servo.torque and servo.goal != self.driver.targets.get(i):
                return 'The active servo goal changed. Check the arm.'
        delta = target-window['position']
        if not delta:
            return None
        # Each fresh request advances only a short distance from feedback.
        # A distant slider target is never queued on the servo.
        goal = unit.position+max(-22, min(22, delta))
        request = dict(target=goal, speed=HARDWARE_SPEED, acceleration=20, bounds=bounds)
        return self.driver.command('move', number, request, allowed, drive=(expected, LEAD))

    def _align(self, data, allowed):
        from .recorded import OFFSETS, sts_block

        if not self.sts or self.points or data.get('id') is not None:
            return 'Full travel is only available for the recorded servo set.'
        self.driver.poll()
        units = self.snapshot()['units']
        if reason := sts_block(units, 1):
            return reason
        expected=data.get('expected')
        if (not isinstance(expected,list) or len(expected)!=3 or any(type(n) is not int for n in expected)
                or any(s.torque or not s.stationary or s.position!=expected[i-1] or
                       s.registers[:2]!=bytes([3,10]) or s.registers[8]!=1 or s.low or s.high!=4095
                       for i,s in self.driver.units.items())):
            return 'Check all three stationary servo readings with torque off.'
        for u in units:
            i = u['id']
            if OFFSETS[i] and u['offset']==0:
                error = self.driver.temporary_offset(self.driver.units[i], OFFSETS[i], allowed)
                if error:
                    return error
        self.driver.message = 'Full recorded travel available.'
        return None

    def command(self, action, number, data, allowed):
        if action == 'align':
            return self._align(data, allowed)
        if action == 'drive':
            return self._drive(number, data, allowed)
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
