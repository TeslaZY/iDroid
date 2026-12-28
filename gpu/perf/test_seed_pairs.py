# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from seed_pairs import pairs, spans


def line(t, mode, n):
    return (f"m2v-passes start={t} ns=10 truncated=false recording=1 commit=2 scheduled=3 "
            f"retiring=80 R64x32/0#2,BGRA8Unorm,Private,Load+Store>0+0^{mode}:0:0:64x32@1={n}")


class SeedPairs(unittest.TestCase):
    def setUp(self):
        self.rows = [line(10, 'L', 8), line(20, 'D', 7), line(40, 'D', 5), line(50, 'L', 6)]

    def test_order_and_boundary(self):
        result = list(pairs(list(spans(self.rows)), [(5, 100), (30, 200)]))
        self.assertEqual(result, [(100, 8, 7), (200, 6, 5)])

    def test_no_clock_and_clock_change_within_pair(self):
        result = list(pairs(list(spans(self.rows)), [(15, 100), (50, 200)]))
        self.assertEqual(result, [(None, 8, 7), (None, 6, 5)])

    def test_cannot_shift_over_missing_or_wrong_arm(self):
        for rows in (self.rows[:-1], [self.rows[0], self.rows[-1]], []):
            with self.assertRaises(ValueError):
                list(pairs(list(spans(rows)), []))

    def test_shape_and_interruption(self):
        for value in ('#3', '@0'):
            self.rows[1] = line(20, 'D', 6).replace('#2' if value[0] == '#' else '@1', value)
            with self.assertRaises(ValueError):
                list(pairs(list(spans(self.rows)), []))

    def test_reject_unusable_timestamps_and_incomplete_coverage(self):
        for bad in (line(15, 'D', 6), line(20, 'D', 11), line(20, 'D', 0),
                    self.rows[1].replace('false', 'true'), self.rows[1].replace(':64x32', ':32x32'),
                    self.rows[1].replace('^D', ''), self.rows[1] + ' C=8'):
            with self.assertRaises(ValueError):
                list(spans([self.rows[0], bad]))
