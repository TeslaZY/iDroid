# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from dataclasses import replace

from owner_pipeline import Trial
from preflight_cost import collect, orient, relative_timing, split_wait, stage_stats


class TestPreflightTiming(unittest.TestCase):
    def setUp(self):
        self.trial = Trial(9, 44, 2, 100, 150, 210, 300, 0, 1, 1, 80)
        self.lines = ["SCAN 1 43 5 4 9 6 1 100 1 1 0 0 0",
                      "SCAN 2 44 5 3 7 4 1 87 1 1 120 80 1",
                      "NAMES 1 43 0 0", "NAMES 2 44 0 0"]

    def test_wait_is_partitioned_without_double_counting(self):
        self.assertEqual(split_wait(self.trial, (44, 170, 120)), (30, 20, 30))
        self.assertEqual(split_wait(self.trial, (44, 155, 120)), (30, 5, 45))
        self.assertEqual(split_wait(self.trial, (44, 202, 120)), (30, 50, 0))
        self.assertEqual(split_wait(replace(self.trial, waits=0, blocked=0),
                                    (44, 151, 0)), (0, 0, 0))

    def test_no_guessing_missing_or_inconsistent_edges(self):
        for edge in [(45, 160, 115), (44, 145, 115), (44, 165, 90), (44, 190, 142)]:
            with self.assertRaises(ValueError):
                split_wait(self.trial, edge)
        with self.assertRaises(ValueError):
            split_wait(replace(self.trial, waits=2), (44, 150, 110))
        with self.assertRaises(ValueError):
            collect(self.lines + [self.lines[0]], 'SCAN')

    def test_skip_requires_validated_summary_and_empty_prefetch(self):
        def read(lines):
            return stage_stats((collect(lines, 'SCAN'), collect(lines, 'NAMES')), self.trial, 5)
        self.assertEqual(read(self.lines)[1][0].headers, 87)
        for first in ["SCAN 1 43 5 4 9 6 1 100 0 1 0 0 0",
                      "SCAN 1 43 3 4 9 6 1 100 1 1 0 0 0",
                      "SCAN 1 43 5 4 5 6 1 100 1 1 0 0 0"]:
            with self.assertRaises(ValueError):
                read([first, *self.lines[1:]])
        with self.assertRaises(ValueError):
            read([*self.lines[:-1], "NAMES 2 44 0 1"])

    def test_unflip_only_reversed_arms(self):
        both = [(11, 12), (19, 17)]
        self.assertEqual(orient(both, '05', '05'), both)
        self.assertEqual(orient(both, '55', '55'), both)
        self.assertEqual(orient(both, '50', '05'), [(12, 11), (17, 19)])
        for label, ref in [('02', '05'), ('55', '05'), ('2', '2'), ('21', '21')]:
            with self.assertRaises(ValueError):
                orient(both, label, ref)

    def test_earlier_arrival_can_make_a_faster_worker_wait_longer(self):
        before = self.trial
        after = replace(before, cb=46, released=145, blocked=85)
        edges = {44: (44, 155, 120), 46: (46, 150, 110)}
        diff = relative_timing(before, after, edges)
        self.assertEqual(diff, dict(release=-5, entered=0, to_wait=-10, start=-10,
                                    residual=0, blocked=5))
        ready = replace(after, waits=0, blocked=0)
        self.assertIsNone(relative_timing(before, ready, edges))
