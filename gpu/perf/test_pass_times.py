# SPDX-License-Identifier: GPL-3.0-or-later

import unittest

from pass_times import overlap, summarize


SAMPLE = ("gpu-host: m2v-passes start=100 ns=20 truncated=false recording=10 commit=25 "
          "scheduled=40 retiring=130 R3840x2160/0#6,BGRA8Unorm,Private,Load+Store>0+0~0@1=11 "
          "C8x8x1@0=2\n")


class PassTimesTest(unittest.TestCase):
    def test_gpu_window_excludes_partial_or_uncalibrated_samples(self):
        counts, _, spans, _ = summarize([
            SAMPLE, SAMPLE.replace("100", "99"), SAMPLE.replace("100", "101"),
            SAMPLE.replace("100", "?"), SAMPLE.replace("ns=20", "ns=?"),
            SAMPLE.replace("130", "119"),
        ], window=(100, 120))
        self.assertEqual(counts, {"buffers": 1, "clock_mismatch": 1})
        self.assertEqual(spans["R3840x2160"], [11])

    def test_stage_boundaries_and_exact_target(self):
        counts, stages, spans, buffers = summarize([SAMPLE, SAMPLE.replace("2160", "21600")],
                                                   "R3840x2160")
        self.assertEqual(buffers, [(25, 40, 130)])
        self.assertEqual(counts, {"buffers": 1})
        self.assertEqual(stages, {
            "record to commit": [15], "commit to scheduled": [15],
            "scheduled to GPU": [60], "GPU span": [20],
            "GPU end to retire": [10], "commit to retire": [105],
        })
        self.assertEqual(spans, {"R3840x2160": [11], "C8x8": [2]})

    def test_missing_clock_and_query(self):
        line = SAMPLE.replace("100 ns=20", "? ns=?").replace("@0=2", "@0=?")
        counts, stages, spans, _ = summarize([line])
        self.assertEqual(counts, {"buffers": 1, "uncalibrated": 1, "missing_pairs": 1})
        self.assertNotIn("scheduled to GPU", stages)
        self.assertEqual(stages["commit to retire"], [105])
        self.assertEqual(spans, {"R3840x2160": [11]})

    def test_invalid_or_incomplete_measurements(self):
        counts, stages, spans, _ = summarize([
            "unrelated", SAMPLE.replace("false", "true"), SAMPLE.replace("commit=25", "commit=0"),
            SAMPLE.replace("start=100", "start=30"), SAMPLE.replace("ns=20", "ns=60"),
        ])
        self.assertEqual(counts, {"buffers": 2, "incomplete": 1, "invalid_cpu": 1,
                                  "clock_mismatch": 2})
        self.assertNotIn("GPU span", stages)
        self.assertEqual(spans["R3840x2160"], [11, 11])

    def test_overlap_handles_out_of_order_and_equal_commits(self):
        buffers = [(30, 40, 50), (10, 25, 30), (20, 22, 45), (20, 24, 40)]
        self.assertEqual(overlap(buffers), {
            "older_unscheduled": 2, "older_unretired": 3, "peak_older_unretired": 2,
        })
