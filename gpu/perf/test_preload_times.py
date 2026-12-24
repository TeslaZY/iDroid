# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from preload_times import collect

HEAD = "m2v-passes start=600 ns=800 truncated=false recording=10 commit=20 scheduled=30 retiring=1500 "
P2 = "R3840x2160/0#1!P2@0=500 X1:P2,1,2,100,2,210,5,180"


class PreloadTest(unittest.TestCase):
    def test_full_count_keeps_probe_and_buffer_samples_together(self):
        valid = HEAD + "C@0=20 " + P2
        more = HEAD + "R3840x2160/0!P0@0=20 " + P2
        broken = HEAD + "R3840x2160/0!P0@1=20 " + P2
        g, dropped = collect([valid, more, broken], isolated=True, full_count=1)
        self.assertEqual(g["buffer.full_ns"], [500])
        self.assertEqual(g["P2.paired_delta"], [-30])
        self.assertNotIn("P0.total", g)
        self.assertEqual(dropped["outside_cohort"], 2)
        with self.assertRaises(ValueError):
            collect([], full_count=0)

    def test_isolated_retains_negative_delta_and_absolute_index(self):
        g, skipped = collect([HEAD + "C@0=100 " + P2], isolated=True)
        self.assertFalse(skipped)
        self.assertEqual(g["P2.paired_delta"], [-30])
        self.assertEqual(g["buffer.schedule_to_start"], [570])
        self.assertEqual(g["buffer.full_ns"], [500])

    def test_inline_does_not_report_a_seed_measurement(self):
        g, _ = collect([HEAD + "C@0=100 " + P2])
        self.assertNotIn("P2.paired_delta", g)
        self.assertNotIn("P2.seed_store_probe", g)
        self.assertEqual(g["P2.inline"], [5])

    def test_mismatched_or_missing_queries(self):
        for detail in ("", " X0:P2,1,2,3,4,5,6,7", " X0:P1,1,2,3,4,5", " X0:P1,500"):
            g, skipped = collect([HEAD + "R3840x2160/0!P1@0=500" + detail])
            self.assertFalse(g)
            self.assertEqual(sum(skipped.values()), 1)

    def test_exclude_partial_interrupted_and_truncated(self):
        g, skipped = collect([HEAD + "R3840x2160/0!T0@0=1 R3840x2160/0!P0@1=4 R3840x2160/0!P0@0=55",
                              HEAD.replace("false", "true") + "R3840x2160/0!P0@0=45"])
        self.assertEqual(g["P0.total"], [55])
        self.assertEqual(sum(skipped.values()), 2)
