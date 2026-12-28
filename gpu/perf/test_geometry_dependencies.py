# SPDX-License-Identifier: GPL-3.0-or-later
from collections import defaultdict
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buffer_detail import Event
from geometry_dependencies import proof_times, old_coverage, negative_results, at_commit


class Dependencies(unittest.TestCase):
    def setUp(self):
        self.events = defaultdict(list)
        self.events.update({
            20: [Event(20, 61, 1, (100, 9))],
            27: [Event(27, 91, 1, (100, 9, 71))],
            50: [Event(50, 52, 2, (40, 0, 5))],
            53: [Event(53, 53, 2, (40, 10, 101))],
            55: [Event(55, 150, 1, (40, 0, 0, 1, 512, 0, 100, 0, 0, 0, 1))],
            62: [Event(62, 50, 2, (40, 1, 0, 1))],
            64: [Event(64, 51, 2, (40,))],
            65: [Event(65, 46, 2, (40, 1, role, 5, 0, 2, 0, 0, 0, 8, 0, 1024))
                 for role in (0, 2, 3)],
            66: [Event(66, 23, 1, (9, 2)), Event(66, 34, 2, (10, 1))],
            67: [Event(67, 43, 2, (40, 1))],
        })

    def times(self):
        with patch("geometry_dependencies.evidence", return_value=[(512, 100, False)]):
            return list(proof_times(self.events, [SimpleNamespace(cb=10)]))

    def test_joins_previous_submission_and_all_inputs(self):
        self.assertEqual(self.times()[0]["before_enter_ns"], 21)
        self.events[65].pop()
        with self.assertRaises(ValueError):
            self.times()

    def test_normal_late_success_is_not_an_early_proof(self):
        self.events[67] = []
        self.assertEqual(self.times(), [])

    def test_ignore_incomplete_or_mismatched_publication(self):
        self.events[66][0] = Event(66, 23, 1, (9, 0))
        with self.assertRaises(ValueError):
            self.times()
        self.events[66][0] = Event(66, 23, 1, (9, 2))
        self.events[27][0] = Event(27, 91, 1, (102, 9, 71))
        with self.assertRaises(ValueError):
            self.times()

    def test_rejected_parameter_must_not_shrink(self):
        g = self.events
        g[65][-1] = Event(65, 46, 2, (40, 1, 3, 5, 0, 4, 0, 27))
        with self.assertRaises(ValueError):
            list(negative_results(g, {10}))
        g[62] = [Event(62, 50, 2, (40, 1, 0, 0))]
        g[64] = []
        g[55] = [Event(55, 150, 1, (40, 0, 0, 1, 3408*2272, 0, 100, 0, 0, 0, 1))]
        self.assertEqual(list(negative_results(g, {10})), [(10, False, [(3, 27)])])

    def test_old_cycles_deduplicate_and_require_matching_queue_and_write(self):
        checks = [dict(queue=9, first=17, decision="predecessor")] * 2
        rows = [dict(queue=9, seq=i, cb=i, load=1, draws=[]) for i in (17, 18)]
        self.events[40] = [Event(40, 0, 2, (q, s, 0, 0, 0, 0, 0, flags))
                           for q, s, flags in [(9, 17, 1), (8, 18, 1), (9, 18, 0)]]
        with patch("geometry_dependencies.submission_audit", return_value=checks):
            values = old_coverage(self.events, rows)
        self.assertEqual((values["cycles"], values["refusals"]), (1, 2))
        self.assertEqual((values["cb1_surface_write"], values["cb2_surface_write"]), (1, 0))

    def test_commit_uses_are_joined_by_part_and_copy(self):
        g = self.events
        g[49] = [Event(49, 3, 1, (9, 2, 8))]
        g[26] = [Event(26, 4, 1, (20, 9, 0, 0, 0, 0))]
        g[22] = [Event(22, 6, 1, (20, 1, 8, 0, 0, 0, 0, 0)),
                 Event(22, 6, 1, (20, 2, 7, 0, 0, 0, 0, 1)),
                 Event(22, 6, 1, (21, 3, 8, 0, 0, 0, 0, 1))]
        checks = [dict(queue=2, first=8, tag=40, decision="predecessor")]
        counts = at_commit(g, checks)
        self.assertEqual((counts["same_copy"], counts["same_copy_write"]), (1, 0))
        g[26] = []
        self.assertEqual(at_commit(g, checks)["unknown"], 1)
