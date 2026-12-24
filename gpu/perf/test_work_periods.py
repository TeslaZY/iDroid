# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from work_periods import WorkPeriods, measure


class WorkPeriodTest(unittest.TestCase):
    def test_gaps_are_clipped_and_exclude_ambiguous_partial_activity(self):
        work = WorkPeriods([(1, 10, 7), (20, 30, 8), (30, 32, 1), (41, 52, 11)])
        self.assertEqual(list(work.gaps(13, 39)), [(13, 20), (32, 39)])
        self.assertEqual(list(work.gaps(9, 32)), [(10, 20)])
        self.assertEqual(list(work.gaps(10, 12)), [(10, 12)])
        self.assertEqual(list(work.gaps(20, 30)), [])
        with self.assertRaises(ValueError):
            list(work.gaps(9, 53))

    def test_clipping_does_not_assume_uniform_activity(self):
        work = WorkPeriods([(10, 110, 60)])
        self.assertEqual(work.bounds(10, 110), (60, 60))
        self.assertEqual(work.bounds(30, 100), (30, 60))
        self.assertEqual(work.bounds(10, 35), (0, 25))

    def test_gaps_and_touching_boundaries(self):
        work = WorkPeriods([(30, 40, 10), (10, 20, 8), (40, 50, 6)])
        self.assertEqual(work.bounds(20, 30), (0, 0))
        self.assertEqual(work.bounds(15, 45), (14, 20))

    def test_reject_bad_or_missing_data(self):
        for rows in [[(0, 10, 11)], [(0, 10, 5), (9, 20, 3)], [(1, 1, 0)]]:
            with self.assertRaises(ValueError):
                WorkPeriods(rows)
        for span in [(1, 3), (2, 5), (2, 2)]:
            with self.assertRaises(ValueError):
                WorkPeriods([(2, 4, 1)]).bounds(*span)

    def test_slow_intervals_use_lower_bound(self):
        panel = ["10"] + [f"1 {t} {t-1}" for t in (5, 10, 30, 50, 60, 80)]
        work = WorkPeriods([(0, 30, 29), (30, 60, 28), (60, 80, 20)])
        self.assertEqual(measure(work, panel, 10, 80)[-2:], (2, 1))
        with self.assertRaises(ValueError):
            measure(work, panel, 2, 80)
