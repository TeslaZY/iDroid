# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_pairs import clock_bounds, pairs, pattern, split_wait, targets
from guest_times import Event


def event(kind, t, *fields):
    return Event(kind, t, 9, 4, fields + (0,) * (11 - len(fields)))


def sample():
    return [
        event(40, 10, 7, 10, 40), event(42, 12, 7, 1, 40),
        event(40, 14, 7, 14, 41), event(42, 15, 7, 2, 41),
        event(44, 17, 1, 41, 0, 0), event(43, 19, 40, 1, 1, 0, 1, 0, 116, 118),
        event(43, 31, 41, 1, 2, 0, 1, 0, 119, 129), event(44, 35, 1, 41, 0, 1),
        event(50, 37, 41, 4)
    ]


class CompletionTest(unittest.TestCase):
    def test_clip_first(self):
        row, = pairs(sample(), 100, (10, 10))
        keys = 'lead_ns gpu1_in_wait_ns gap_ns gpu2_in_wait_ns residual_ns callback_ns'
        parts = [row[k] for k in keys.split()]
        self.assertEqual(parts, [0, 1, 1, 10, 2, 4])
        self.assertEqual(sum(parts), row['wait_ns'])
        self.assertEqual(row['stack_depth'], 4)

    def test_already_finished_first(self):
        self.assertEqual(split_wait(9, 21, (1, 2), (8, 16), 20), [0, 0, 0, 7, 4, 1])

    def test_pending_first(self):
        self.assertEqual(split_wait(1, 21, (3, 7), (8, 16), 20), [2, 4, 1, 8, 4, 1])

    def test_reject_overlap_or_missing(self):
        for first in [(2, 9), (0, 0), (2, 2)]:
            with self.assertRaises(ValueError):
                split_wait(1, 21, first, (8, 16), 20)

    def test_no_other_queue_or_duplicate(self):
        for other in [event(42, 12, 8, 1, 40), sample()[1]]:
            with self.assertRaises(ValueError):
                list(pairs(sample() + [other], 100, (10, 10)))

    def test_unique_clock(self):
        events = [event(42, 2), event(43, 9)]
        edges = {4: [(100, True), (105, False), (111, True), (113, False)]}
        self.assertEqual(clock_bounds(events, edges, 90, 120, 0), (102, 103))
        with self.assertRaises(ValueError):
            clock_bounds(events[:1], edges, 90, 120, 0)
        with self.assertRaises(ValueError):
            clock_bounds(events, {}, 90, 120, 0)

    def test_texture_reuse_and_loads(self):
        def group(o):
            return [event(46, 1, 22, 2, o, 0, 3, 10, 9, 80),
                    event(47, 2, 22, o, 0, 1, 1, 0), event(47, 3, 22, o, 0, 2, 1, 0)]
        self.assertEqual(pattern([group(1)]), pattern([group(2)]))
        self.assertNotEqual(pattern([group(1), group(1)]), pattern([group(1), group(2)]))
        self.assertEqual(targets(group(1), (10, 9)), (2, 1, 1))
        self.assertEqual(targets(group(1), (10, 8)), (2, 0, 0))

