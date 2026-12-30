# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from swap_intervals import intervals, requests, window


class SwapIntervalsTest(unittest.TestCase):
    def test_deduplicate_and_trim(self):
        rows = ['10', '1 20 10', '2 30 10', '10', '2 30 10', '3 40 10',
                '4 50 41', '5 60 51', '6 70 61', '7 80 71']
        self.assertEqual(window(rows, 40e-9, 10e-9), (10, [60, 70, 80], 60, 80))
        rows[3] = '20'
        with self.assertRaises(ValueError):
            window(rows, 40e-9, 10e-9)

    def test_signed_overlap_and_gaps_in_control_numbers(self):
        lines = ['frame: op=present swap_ns=10 seq=1 state=drawn result=0 ns=11,12,13,14,21,22,23',
                 'frame: op=present swap_ns=20 seq=301 state=drawn result=0 ns=24,25,26,27,28,29,30']
        self.assertEqual(list(intervals(requests(lines, 10, 20))), [(10, 1, 3, 7, 2, -3)])
        for before, after in [('drawn', 'pending'), ('present', 'swap'),
                              ('seq=301', 'seq=1'), ('27,28', '28,27')]:
            with self.assertRaises(ValueError):
                requests([lines[0], lines[1].replace(before, after)], 10, 20)
