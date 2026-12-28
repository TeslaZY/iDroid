# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from command_stages import Event
from composition_cycles import common_tail, lead, prefix_uses, targets
from stall_windows import MS


def tag(k, *v):
    return Event(k, 1, 1, 1, (99, *v))


class Cycles(unittest.TestCase):
    def test_ordered_geometry_not_counts(self):
        self.assertEqual(common_tail('dcdxy', 'didcdxy'), 5)
        self.assertEqual(common_tail('dddxy', 'dddxyx'), 0)
        self.assertEqual(common_tail([], []), 0)

    def test_binding_in_gap_and_after_last(self):
        page = tag(46, 2, 8, 0, 17, 20, 30, 80)
        load = tag(47, 8, 0, 1, 1, 0)
        bind = tag(46, 3, 8, 0, 17, 20, 30, 80)
        small = [tag(46, 2, 9, 0, 0, 1, 1, 80), tag(47, 9, 0, 0, 1, 0)]
        tags = [page, load, *small, bind, bind, load, load, bind]
        obj, shapes, loads, binds, gaps = targets(tags, (20, 30))
        self.assertEqual((obj, len(shapes), loads, binds, gaps), (8, 4, [0, 2, 3], [2, 2, 4], 1))

    def test_multiple_pages_cannot_be_combined(self):
        tags = [tag(46, 2, 8, 0, 17, 20, 30, 80), tag(47, 8, 0, 1, 1, 0),
                tag(46, 2, 9, 0, 22, 20, 30, 80), tag(47, 9, 0, 1, 1, 0)]
        with self.assertRaises(ValueError):
            targets(tags, (20, 30))

    def test_prefix_follows_each_generation_into_the_shared_tail(self):
        load = tag(47, 7, 0, 1, 1, 0)
        clear = tag(47, 7, 0, 2, 1, 0)
        bind = tag(46, 3, 7, 0, 0, 64, 64, 80)
        tags = [bind, load, bind, bind, load, clear, tag(47, 9, 0, 1, 1, 0), load, bind]
        self.assertEqual(prefix_uses(tags, 4), dict(prefix_bound=1, prefix_reload=1,
                         prefix_clear=1, prefix_open=1, prefix_other=0))
        with self.assertRaises(ValueError):
            prefix_uses(tags, 6)

    def test_receipt_partition_is_not_an_extra_wait(self):
        cpu = [(0, 3*MS), (5*MS, 8*MS)]
        ready = [(4*MS, 5*MS)]
        sleeps = [(3*MS, 4*MS, 'WindowManager')]
        for stamp, expected in [(0, 0), (3, 2), (4, 2), (6, 3), (10, 4)]:
            row = lead(MS, 7*MS, stamp*MS, 10*MS, cpu, ready, sleeps, [(MS, 6*MS)])
            self.assertEqual(row['cpu_before_receipt'], expected)
            self.assertEqual(row['cpu_after_receipt'], 4-expected)
            self.assertEqual(row['created_before_receipt'], int(stamp > 7))
            self.assertEqual(row['cpu']+row['ready']+row['wake_wm'], 6)
            self.assertEqual(row['other'], 0)
            self.assertEqual(row['gpu_active'], 5)
            self.assertEqual((row['wakes'], row['tail_wall'], row['tail_cpu']), (1, 3, 2))

    def test_no_wake_does_not_hide_cpu_time(self):
        row = lead(MS, 4*MS, 2*MS, 3*MS, [(MS, 4*MS)], [], [], [])
        self.assertEqual((row['wakes'], row['tail_wall'], row['tail_cpu']), (0, 3, 3))

    def test_inconsistent_times(self):
        with self.assertRaises(ValueError):
            lead(1, 8, 6, 5, [], [], [], [])
        with self.assertRaises(ValueError):
            lead(1, 8, 4, 5, [(1, 8)], [(3, 6)], [], [])
