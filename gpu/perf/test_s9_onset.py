# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from s9_onset import MS, active_runs, drops, frequency, gaps, slow_pairs


class S9Test(unittest.TestCase):
    def test_adjacent_work(self):
        runs = active_runs([(30, 50, 20), (0, 30, 30), (70, 90, 20)])
        self.assertEqual(runs, [(0, 50), (70, 90)])
        self.assertEqual(gaps(runs, 0, 90), [(50, 70)])
        self.assertEqual(gaps(runs, 0, 60), [])

    def test_ambiguous_activity(self):
        for rows in [[(1, 5, 3)], [(1, 6, 5), (5, 9, 4)]]:
            with self.assertRaises(ValueError):
                active_runs(rows)

    def test_residency(self):
        events = [(1, 400), (2, 400), (4, 200), (6, 300)]
        self.assertEqual(drops(events), [4])
        self.assertEqual(frequency(events, 3, 7), 275)
        with self.assertRaises(ValueError):
            frequency(events, 0, 1)

    def test_no_credit_for_idle_after_next_swap(self):
        pairs = [(0, 7), (16 * MS, 9)]
        self.assertEqual(list(slow_pairs(pairs, [(13 * MS, 24 * MS)], [], 4 * MS)), [])

    def test_drop_order_and_boundary(self):
        pairs = [(0, 7), (16 * MS, 9)]
        idle = [(10 * MS, 20 * MS)]
        for when, before, after in [(9, True, False), (11, False, True), (16, False, False)]:
            rows = list(slow_pairs(pairs, idle, [when * MS], 4 * MS))
            self.assertEqual(rows, [(7, 10 * MS, 6 * MS, before, after)])
