"""Offline order grammar, inventory and full-instruction validation."""
from itertools import product
import unittest

from dora_arm.orders import parse_order


COLOURS = ['red', 'blue', 'yellow', 'green']
STOCK = dict.fromkeys(COLOURS, 2)


class OrderTests(unittest.TestCase):
    def test_phrasing_and_order(self):
        cases = {
            'Pack two red blocks and one blue block into the tray. Leave the green ones alone.':
                'red red blue',
            'give me a red and a yellow': 'red yellow',
            'Could you please sort 2x RED, 1 blue and a green cube into the tray, thanks!':
                'red red blue green',
            'Can I have a blue cube, a green and another yellow?':
                'blue green yellow',
            'I’d like to order 2 green blocks plus one red cube.': 'green green red',
            'Hi, please collect one of the red ones and a pair of yellow blocks for me.':
                'red yellow yellow',
            'Move 1 yellow, then a blue, then one yellow to the tray.': 'yellow blue yellow',
            'Can you pick up both blue cubes and a red one?': 'blue blue red',
            'Order: 2 × blue & 2x green': 'blue blue green green',
            'red x2 + green x1': 'red red green',
            'blue: 1, yellow: 2': 'blue yellow yellow',
            '1 blue 2 green 1 red': 'blue green green red',
            'one red one yellow': 'red yellow',
            'Two each of green and blue': 'green green blue blue',
            'Green, red and yellow, one each': 'green red yellow',
            'Load the tray with two reds, a blue and a green': 'red red blue green',
            'Please pack the green blocks': 'green green',
            'give me all of the red and blue blocks': 'red red blue blue',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_order(text, STOCK), expected.split())

    def test_exclusions_and_groups(self):
        for text in ('one of each', 'One of each color, please.', 'One block of each colour',
                     '1 per color', 'one of every colour', 'give me one each'):
            with self.subTest(text=text):
                self.assertEqual(parse_order(text, STOCK), COLOURS)
        cases = {
            'one of each except green and red': 'blue yellow',
            'all red blocks except one': 'red',
            'all red and blue except one blue cube': 'red red blue',
            'all blocks except the red and yellow ones': 'blue blue green green',
            'everything except red and green': 'blue blue yellow yellow',
            'all but green and blue': 'red red yellow yellow',
            'Skip the blue cubes and pack a red and a yellow': 'red yellow',
            'Take one of each but leave the red and green ones alone': 'blue yellow',
            'No red or blue. Move a green cube and a yellow block.': 'green yellow',
            'Collect one red, avoid blue and skip yellow.': 'red',
            'Pack two greens and a red without any blue': 'green green red',
            "Get me both red blocks. Don't touch the yellow ones.": 'red red',
            'pack one of each, but do not include yellow': 'red blue green',
            'One green — no blue, red or yellow': 'green',
            'Move one green block to the tray. Leave the rest alone.': 'green',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_order(text, STOCK), expected.split())

    def test_reject_unclear_or_unsupported_in_full(self):
        for text in (
            None, 1, '', '  ', 'please', 'hello', 'pack', 'give me a block', 'two cubes',
            'red or green', 'two red and blue', 'red blocks', 'one of each or two red',
            'one red, maybe two', 'a red block and', 'a red and or a blue', 'one of each and a green',
            'two red and one purple', 'red, cyan and blue', 'one red but blue', 'red and 2',
            'one red. Drop it on the floor.', 'two blue into the bin', 'stack red and green',
            'red then run a motor', 'pick red in the top left', 'pack red and stop',
            'red, then all blue except one green', 'all red and green except one',
            'leave green', 'leave red alone', 'no blue or yellow', "don't pack red then blue",
            'skip red and pack one red', 'two blue but do not use blue', 'a red and no red',
            'one of each except red, blue, green and yellow', 'a red but skip two blue',
            'two of each', 'all', '1/2 red', '2.5 red', '-1 green', 'zero yellow', '0 red',
            'one red x2', '1 red or 1 blue', 'one red https://example.org', 'red' * 175,
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_order(text, STOCK)

    def test_stock_and_space(self):
        stock = {'yellow': 2, 'red': 1, 'blue': 1}
        self.assertEqual(parse_order('all red', stock, 1), ['red'])
        self.assertEqual(parse_order('all except yellow', stock, 2), ['red', 'blue'])
        self.assertEqual(parse_order('one of each except green', stock, 3), COLOURS[:3])
        self.assertEqual(stock, {'yellow': 2, 'red': 1, 'blue': 1})
        for text, unavailable in [('one of each', 'green'), ('a green', 'green'), ('both red', 'red'),
                                  ('one blue and a yellow and a blue', 'blue'), ('three yellows', 'yellow')]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, unavailable):
                parse_order(text, stock)
        with self.assertRaisesRegex(ValueError, 'tray'):
            parse_order('two yellow, one blue', stock, 2)
        for available, capacity in ((None, 1), ({'blue': True}, 2), ({'blue': -1}, 1),
                                    (STOCK, False), (STOCK, -1), (STOCK, 5), (STOCK, 0)):
            with self.subTest(available=available, capacity=capacity), self.assertRaises(ValueError):
                parse_order('a blue', available, capacity)

    def test_every_slot_sequence(self):
        for size in range(1, 6):
            for items in product(COLOURS, repeat=size):
                text = 'pack ' + ' then '.join('one '+c for c in items)
                if size > 4 or any(items.count(c) > 2 for c in COLOURS):
                    with self.assertRaises(ValueError, msg=text):
                        parse_order(text, STOCK)
                else:
                    self.assertEqual(parse_order(text, STOCK), list(items), text)


if __name__ == '__main__':
    unittest.main()
