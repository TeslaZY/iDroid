# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from types import SimpleNamespace

from swap_origins import MS, NS, pairs, pressure, samples


class Origins(unittest.TestCase):
    def test_motion_is_half_open_and_uses_actual_send_time(self):
        self.assertEqual(0, samples([10, 18, 23], 18, 23, False))
        self.assertGreater(samples([10, 18, 23], 10, 23, False), 3)
        self.assertLess(samples([10, 18, 23], 10, 23, True), 1)

    def test_motion_phase_depends_on_replay(self):
        swaps = [(NS, 1), (NS+20*MS, 4)]
        idle = [(NS-5*MS, NS+6*MS)]
        a, = pairs(0, swaps, idle, [], True)
        b, = pairs(0, swaps, idle, [], False)
        self.assertTrue(a['turn'] and a['slow'])
        self.assertFalse(b['turn'])
        self.assertEqual(6*MS, a['size'])

    def test_short_idle_spans_not_added(self):
        r, = pairs(0, [(0, 1), (20*MS, 2)], [(0, 3*MS), (8*MS, 11*MS)], [], False)
        self.assertFalse(r['slow'])

    def test_no_extrapolation_past_a_gap(self):
        self.assertIsNone(pressure({}, {}, 10, 1, 2))
        self.assertIsNone(pressure({}, {}, 10, 2, 2))

    def test_partial_and_overlapping_segments(self):
        def part(start):
            return SimpleNamespace(start=start, end=start+10, ns=10, full_ns=7, snapshot_ns=4)

        g = {3: [part(0)], 4: [part(9)]}
        # Only earlier callbacks strictly inside the interval count.
        v = pressure(g, {3: 6, 4: 16, 5: 10, 6: 13}, 5, 1, 16)
        self.assertEqual((15, 1, 5, 10), (v['older'], v['overlap'], v['until_last'], v['remaining']))
        self.assertEqual((9, 14), (v['both_min'], v['both_max']))
        self.assertEqual((3, 8), (v['snapshot_min'], v['snapshot_max']))
        self.assertIsNone(pressure({4: g[4]}, {}, 5, 1, 16))

    def test_bad_pass_total(self):
        bad = SimpleNamespace(start=0, end=10, ns=10, full_ns=11, snapshot_ns=3)
        with self.assertRaises(ValueError):
            pressure({2: [bad]}, {}, 3, 0, 10)
