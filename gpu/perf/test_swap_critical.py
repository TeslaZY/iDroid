# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from types import SimpleNamespace

from swap_critical import earlier, idle_parts, unique, wait_slices


class SwapCriticalTests(unittest.TestCase):
    def test_overlap_and_timeout(self):
        self.assertEqual(wait_slices(10, 20, 8, 16, 22, 26), [0, 6, 4, 0, 0])
        self.assertEqual(wait_slices(10, 20, 12, 9, 17), [2, 0, 5, 3])
        with self.assertRaises(ValueError):
            wait_slices(20, 19)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            unique([(3, 4), (3, 7)])

    def test_contiguous_history_excludes_current_and_counts_union(self):
        groups = {i: [SimpleNamespace(start=a, end=b)]
                  for i, a, b in [(1, 2, 5), (2, 4, 8), (3, 9, 12)]}
        self.assertEqual(earlier(groups, 3, 3, 11), 5)
        del groups[2]
        self.assertIsNone(earlier(groups, 3, 3, 11))

    def test_early_commit_for_later_work(self):
        parts = [SimpleNamespace(start=s, end=s+1, commit=c)
                 for s, c in [(2, 1), (10, 9), (12, 4)]]
        self.assertEqual(list(idle_parts(parts, [(5, 10)])), [(5, 10, parts[1], 4)])
        with self.assertRaises(ValueError):
            list(idle_parts(parts, [(1, 2)]))
