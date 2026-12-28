# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buffer_detail import Event
from late_geometry import milestones, timeline


class LateGeometry(unittest.TestCase):
    def setUp(self):
        self.lookup = Event(65, 120, 3, (8, 1, 0))
        self.stages = [Event(k, 121 + i, 3, (8,)) for i, k in enumerate([50, 53, 54, 59, 57])]
        self.head = Event(49, 70, 3, (501, 10, 20))
        self.parts = [Event(20, 180, 3, (1, 501)), Event(20, 300, 3, (2, 501))]
        self.commits = [Event(27, 225, 3, (1, 501, 190)), Event(27, 325, 3, (2, 501, 310))]
        self.gpu = [Event(21, 600, 7, (2, 501, 0, 0, 441, 540)),
                    Event(21, 504, 8, (1, 501, 0, 0, 402, 440))]

    def test_crossing_after_preparation_is_not_an_early_hit(self):
        d = milestones(self.lookup, self.stages, 124, 180)
        self.assertEqual((d["lookup_ns"], d["prepared_ns"], d["begin_ns"],
                          d["preload_ns"], d["commit_ns"]), (-4, -1, 0, 1, 56))

    def test_no_cross_pass_or_second_draw_join(self):
        for invalid in [self.lookup._replace(tid=2), self.lookup._replace(v=(7, 1, 0)),
                        self.lookup._replace(v=(8, 2, 0)), self.lookup._replace(v=(8, 1, 1))]:
            with self.assertRaises(ValueError):
                milestones(invalid, self.stages, 124, 180)

    def test_do_not_reorder_or_substitute_a_later_pass(self):
        for stages in [self.stages[:-1], self.stages[::-1],
                       self.stages[:-1] + [self.stages[-1]._replace(time=119)]]:
            with self.assertRaises(ValueError):
                milestones(self.lookup, stages, 124, 180)

    def test_negative_slack_is_retained_not_clamped(self):
        self.assertEqual(timeline(self.head, self.parts, self.commits, self.gpu),
                         dict(lead_ns=77, shift_ns=110, margin_ns=-33))

    def test_no_estimate_for_an_incomplete_command(self):
        for incomplete in (self.gpu[:1], self.gpu[:1] * 2,
                           [self.gpu[0], self.gpu[1]._replace(v=(1, 502, 0, 0, 402, 440))]):
            with self.assertRaises(ValueError):
                timeline(self.head, self.parts, self.commits, incomplete)

    def test_reject_post_after_runtime_entry(self):
        with self.assertRaises(ValueError):
            timeline(self.head, [self.parts[0]._replace(time=201), self.parts[1]],
                     self.commits, self.gpu)
