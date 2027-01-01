# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from ordered_updates import times, wake_chains


class OrderedTest(unittest.TestCase):
    def test_first_show_for_repeated_ready_buffer(self):
        self.assertEqual(times(['16666666', '4 24 7', '1 14 7', '2 22 8',
                                '1 0 33', '1 9223372036854775807 9']), [14, 22])

    def test_uninterrupted_chain_and_first_wake_only(self):
        events = [(1, False, 1, 2, 0, 1, ''), (2, False, 3, 4, 1, 1, ''),
                  (3, True, 2, 3, 0, 0, ''), (4, False, 4, 3, 1, 0, ''),
                  (5, True, 3, 1, 1, 0, ''), (6, True, 2, 1, 0, 0, '')]
        self.assertEqual(list(wake_chains(events, 1, 1)), [(0, 4, (3, 2))])
        for i, field, value, expected in [
            (0, 5, 0, []), (2, 4, 1, [(0, 4, (3,))]), (4, 4, 0, []),
        ]:
            copy = [list(row) for row in events]
            copy[i][field] = value
            self.assertEqual(list(wake_chains(copy, 1, 1)), expected)

    def test_intervening_switch_breaks_chain(self):
        events = [(1, False, 1, 2, 0, 1, ''), (2, False, 3, 4, 1, 1, ''),
                  (3, True, 2, 3, 0, 0, ''), (4, False, 4, 3, 1, 0, ''),
                  (5, False, 3, 5, 1, 0, ''), (6, False, 5, 3, 1, 0, ''),
                  (7, True, 3, 1, 1, 0, '')]
        self.assertEqual(list(wake_chains(events, 0, 1)), [(1, 7, (3,))])
