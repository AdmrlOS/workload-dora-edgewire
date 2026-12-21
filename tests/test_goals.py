"""Language and model intent tests without any model, network or actuator."""
import itertools
import unittest

from dora_arm.goals import apply, resolve


EMPTY = [None] * 4
PARTIAL = ['red', 'blue', 'red', None]
FULL = ['red', 'yellow', 'green', 'blue']


class GoalTests(unittest.TestCase):
    def goal(self, text, expected, tray=EMPTY, previous=None):
        before = tray.copy()
        value = resolve(text, tray, previous)
        self.assertIsNotNone(value, text)
        self.assertEqual(set(value), {'action', 'goal', 'title'}, text)
        self.assertEqual(value['action'], 'goal', text)
        self.assertTrue(value['title'])
        self.assertEqual(value['goal'], expected, text)
        self.assertIsNot(value['goal'], tray)
        self.assertEqual(tray, before)

    def test_append_respects_existing_slots_and_exclusions(self):
        self.goal('Pack two red blocks and one blue. Leave the green ones alone.',
                  ['red', 'red', 'blue', None])
        self.goal('Give me a red and a yellow', ['red', 'yellow', None, None])
        self.goal('One of each colour', ['red', 'blue', 'yellow', 'green'])
        self.goal('Pack a blue block, then a red block, then a yellow block.',
                  ['blue', 'red', 'yellow', None])
        self.goal('Put one yellow and two green blocks in the tray.', ['yellow', 'green', 'green', None])
        self.goal('Put a red and a yellow into my package',
                  ['red', 'blue', 'yellow', 'green'], [None, 'blue', None, 'green'])
        self.goal('Now add one more green please!', PARTIAL[:3]+['green'], PARTIAL)
        self.goal('Add another one.', ['blue', 'blue', None, None], ['blue', None, None, None])

    def test_empty_and_remove_just_the_requested_blocks(self):
        for text in ('empty the package', 'please unpack the tray', 'clear the box',
                     'empty the tray.', 'remove everything from the package'):
            self.goal(text, EMPTY, PARTIAL)
        self.goal('Unpack both red blocks', [None, 'blue', None, None], PARTIAL)
        self.goal('Please take one red out of the package.', ['red', 'blue', None, None], PARTIAL)
        self.goal('Put the blue cube back on the table', ['red', None, 'red', None], PARTIAL)
        self.goal('Give the blue one back', ['red', None, 'red', None], PARTIAL)
        self.goal('Take everything out of the parcel', EMPTY, FULL)
        self.goal('Remove the red cube from slot 3', ['red', 'blue', None, None], PARTIAL)
        self.goal('Clear slot 2.', ['red', None, 'red', None], PARTIAL)
        self.goal('Remove the last block', ['red', 'blue', None, None], PARTIAL)
        self.goal('Remove slots 1 and 3', [None, 'blue', None, None], PARTIAL)
        self.goal('Take the first two blocks out', [None, None, 'red', None], PARTIAL)
        self.goal('Put it back', EMPTY, [None, 'yellow', None, None])

    def test_replace_swap_move(self):
        self.goal('Replace blue with a green block', ['red', 'green', 'red', None], PARTIAL)
        self.goal('Swap the blue block for a yellow one.', ['red', 'yellow', 'red', None], PARTIAL)
        self.goal('Change the second slot to yellow', ['red', 'yellow', 'red', None], PARTIAL)
        self.goal('Swap blue and red', ['blue', 'yellow', 'green', 'red'], FULL)
        self.goal('Swap the first and third blocks', ['green', 'yellow', 'red', 'blue'], FULL)
        self.goal('Swap slots 2 and 4', ['red', None, 'red', 'blue'], PARTIAL)
        self.goal('Move blue into slot 4', ['red', None, 'red', 'blue'], PARTIAL)
        self.goal('Move slot 1 to slot 4', [None, 'blue', 'red', 'red'], PARTIAL)
        self.goal('Put a yellow in the last slot', PARTIAL[:3]+['yellow'], PARTIAL)
        self.goal('A blue in slot three', [None, None, 'blue', None])
        self.goal('Set slot 2 to red', [None, 'red', None, None])
        self.goal('Make it blue instead', [None, 'blue', None, None], [None, 'red', None, None])

    def test_layouts(self):
        self.goal('Make a rainbow', FULL, PARTIAL)
        self.goal('Reverse the tray', ['blue', 'green', 'yellow', 'red'], FULL)
        self.goal('Sort the blocks by colour', ['blue', 'green', 'red', 'yellow'], FULL)
        self.goal('Reverse it', [None, 'blue', None, 'green'], [None, 'green', None, 'blue'])
        self.goal('Rearrange the package as red, blue, red', PARTIAL, FULL)
        self.goal('Set the tray to red yellow green blue', FULL, PARTIAL)
        self.goal('Only a green and a yellow in the package', ['green','yellow',None,None], PARTIAL)
        self.goal('Repeat the last order', FULL, EMPTY, FULL)
        surprise = resolve('Surprise me!', FULL)
        self.assertEqual(surprise, resolve('surprise me', FULL))
        self.assertCountEqual(surprise['goal'], FULL)
        self.assertNotEqual(surprise['goal'], FULL)

    def test_composed_edits_never_partially_apply(self):
        self.goal('Empty the package, then pack two blue cubes', ['blue', 'blue', None, None], FULL)
        self.goal('Remove the blue and add one green, then replace slot 1 with yellow',
                  ['yellow', 'green', 'red', None], PARTIAL)
        self.goal('Empty the tray. Add a green. Then add a red.', ['green', 'red', None, None], FULL)
        original = FULL.copy()
        with self.assertRaises(ValueError):
            resolve('Unpack red then add two green', original)
        self.assertEqual(original, FULL)
        self.assertIsNone(resolve('Empty the tray then arrange a sunset', original))
        self.assertEqual(original, FULL)

    def test_non_layout_actions(self):
        for text, action in (
            ('What do you see on the bench?', 'observe'), ('How many yellow cubes are left?', 'observe'),
            ('What’s in the package?', 'observe'), ('Check the inventory', 'observe'),
            ('Undo the last change.', 'undo'), ('undo that', 'undo'), ('Resume the order', 'resume'),
            ('Keep going', 'resume'), ('Put everything back.', 'restore'),
            ('Return everything to stock', 'restore'), ('Stack red on blue', 'decline'),
            ('Control the physical arm', 'decline'),
        ):
            value = resolve(text, PARTIAL)
            self.assertEqual(value['action'], action, text)
            self.assertEqual(set(value), {'action', 'title'})
        for text in ('make it look like summer', 'I fancy a cooler palette', 'build me a festive assortment'):
            self.assertIsNone(resolve(text, PARTIAL))

    def test_refuse_impossible_or_ambiguous_requests(self):
        for text in ('', ' ', None, 'x'*513, 'remove a yellow', 'take out three red blocks',
                     'pack three greens', 'add another red', 'add two green', 'unpack slot 4',
                     'remove slot 0', 'remove slot 5', 'move red to slot 4', 'swap red and blue',
                     'replace red with yellow', 'replace blue with red', 'pack a purple cube',
                     'swap slots 1 and 1', 'add green to the tray and skip green',
                     'do not unpack red', 'never clear the tray', 'no blue', 'one green or one yellow',
                     'another one', 'put it back', 'remove blue from slot 3', 'repeat the last order'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                resolve(text, PARTIAL)

    def test_model_intents(self):
        for intent, expected in (
            ({'op':'empty','colors':[],'slot':0}, EMPTY),
            ({'op':'set','colors':['blue','red']}, ['blue','red',None,None]),
            ({'op':'add','colors':['blue'],'slot':4}, ['red','blue','red','blue']),
            ({'op':'replace','colors':['blue','green']}, ['red','green','red',None]),
            ({'op':'replace','colors':['red','green'],'slot':3}, ['red','blue','green',None]),
            ({'op':'replace','colors':['green'],'slot':1}, ['green','blue','red',None]),
            ({'op':'remove','colors':['red','red']}, [None,'blue',None,None]),
            ({'op':'remove','colors':[],'slot':1}, [None,'blue','red',None]),
            ({'op':'layout','colors':['green',None,None,'green']}, ['green',None,None,'green']),
            ({'op':'at','colors':[None],'slot':3}, ['red','blue',None,None]),
            ({'op':'at','colors':['green'],'slot':2}, ['red','green','red',None]),
            ({'op':'rainbow','colors':[]}, FULL), ({'op':'repeat'}, FULL)
        ):
            result = apply(intent, PARTIAL, FULL)
            self.assertEqual(result['goal'], expected)
            self.assertEqual(result['action'], 'goal')
        self.assertEqual(apply({'op':'swap','colors':['red','blue']},FULL)['goal'],
                         ['blue','yellow','green','red'])
        for op in ('observe','restore','undo','resume','decline'):
            self.assertEqual(apply({'op': op,'colors':[],'slot':0},EMPTY)['action'],op)

    def test_model_output_is_untrusted(self):
        for intent in (None, [], {}, {'op': []}, {'op':'run'}, {'op':'empty','steps':[]},
                       {'op':'replace','colors':['green']}, {'op':'swap','colors':['blue','red']},
                       {'op':'add','colors':['red']}, {'op':'add','colors':['blue'],'slot':1},
                       {'op':'remove','slot':True}, {'op':'remove','slot':5}, {'op':'remove','slot':-1},
                       {'op':'remove','slot':3.0}, {'op':'remove','slot':2,'colors':['red']},
                       {'op':'replace','slot':1,'colors':['blue','green']}, {'op':'add','colors':None},
                       {'op':'remove','colors':'blue'}, {'op':'empty','colors':['red']},
                       {'op':'undo','slot':2}, {'op':'set','colors':['green']*3},
                       {'op':'layout','colors':['red']*4}, {'op':'layout','colors':[None]*3},
                       {'op':'at','slot':1,'colors':['yellow','blue']},
                       {'op':'at','slot':4,'colors':['red']}, {'op':'at','slot':1,'colors':[[]]},
                       {'op':'add','colors':[[]]}, {'op':'set','colors':['red','blue']*3},
                       {'op':'set','colors':['blue',None]}, {'op':'set','colors':['purple']}):
            with self.subTest(intent=intent), self.assertRaises(ValueError):
                apply(intent, PARTIAL)
        for invalid in (None, 'blue', [None]*5, [None]*3, ['red']*4, [[],None,None,None]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resolve('empty the package', invalid)

    def test_pattern_language_and_unsupported_shapes(self):
        self.goal('I want the two ends to be red and the middle two to be blue',
                  ['red', 'blue', 'blue', 'red'])
        self.goal('Arrange the blocks into a rainbow', FULL)
        self.goal('Remove every block from this box', EMPTY, FULL)
        self.assertEqual(resolve('Continue what you were doing', EMPTY)['action'], 'resume')
        self.assertEqual(resolve('Pile green on top of red', EMPTY)['action'], 'decline')

    def test_all_legal_trays_keep_inventory_and_holes(self):
        for slots in itertools.product([None]+FULL, repeat=4):
            if any(slots.count(c)>2 for c in FULL):
                continue
            tray = list(slots)
            rev = apply({'op':'reverse'}, tray)['goal']
            self.assertEqual(apply({'op':'reverse'},rev)['goal'],tray)
            ordered = apply({'op':'sort'}, tray)['goal']
            self.assertEqual([c is None for c in ordered], [c is None for c in tray])
            self.assertCountEqual(ordered, tray)
            self.assertEqual(tray, list(slots))
