# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_passes import Part
from first_render import leading


class FirstRenderTest(unittest.TestCase):
    def test_later_part_or_later_pass_is_not_a_marker(self):
        a, b = (10, 10), (20, 20)
        parts = [Part(10, 3, 16, ((b, 2), (a, 1))), Part(30, 2, 33, ((a, 2),))]
        owners = {1: (4, 1), 0: (4, 1)}
        self.assertEqual(list(leading(parts, (owners, {}), {}, a, 0, 40, [], 5)), [])

    def test_three_period_boundary_and_missing_middle(self):
        a = (20, 10)
        parts = [Part(30, 3, 36, ((a, 2),), cpu_times=(15, 18, 21))]
        mapping = {0: (4, 7)}, {(4, 7): 13}
        timing = {(4, 9): 'third', (5, 8): 'other'}
        row, = leading(parts, mapping, timing, a, 30, 40, [29, 30, 60, 61], 10)
        self.assertEqual(row, ((4, 7), 30, 2, [30, 60], [None, None, 'third']))
        self.assertEqual(list(leading(parts, mapping, timing, a, 10, 30, [], 10)), [])
