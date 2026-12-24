# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from swap_path import analyze, caller_times, gpu_spans, overlap


TAKE = "frame take: swap=42 queued_ns=10 waits=0 signals=0 composed=0"
HOST = ("frame: op=present surface=9 swap_ns=10 wait=0:0 release=0:0 seq=55 "
        "state=drawn result=0 ns=11,11,12,13,17,18,19 swap=42")
SENT = "frame sent: swap=42 display=7 sure=1 awaited=1 ns=16 period=10"
FEEDBACK = "frame feedback: swap=42 display=7 timed=1 glass=20 lead=1 age=2"
PANEL = ["10", "1 10 8", "2 20 19", "3 30 28"]


def check(take=TAKE, host=HOST, sent=SENT, feedback=FEEDBACK, extra=(), panel=PANEL):
    return analyze([take], [feedback, sent, host, *extra], panel, 11, 30)


class SwapPathTest(unittest.TestCase):
    def test_caller_and_phase_join_requires_unique_stages(self):
        calls = [f"frame caller: swap=42 stage={stage} tid=20 ns={t} cpu_ns={c}"
                 for stage, t, c in (("return", 13, 7), ("end", 8, 6), ("begin", 1, 3))]
        phases = {"post_notice": [], "notice_next_swap": []}
        stats, rows = analyze([TAKE, *calls], [HOST, SENT, FEEDBACK], PANEL, 11, 30, phases)
        self.assertEqual(stats["caller_matched"], 1)
        self.assertEqual(rows[0]["begin_end_cpu"], 3)
        self.assertEqual(phases, {"post_notice": [(13, 17)], "notice_next_swap": []})
        stats, rows = analyze([TAKE, *calls, calls[0]], [HOST, SENT, FEEDBACK], PANEL, 11, 30)
        self.assertEqual(stats["joined"], 1)
        self.assertEqual(stats["caller_matched"], 0)
        self.assertNotIn("begin_end_cpu", rows[0])

    def test_caller_clocks_are_per_thread(self):
        calls = {(1, "return"): (12, 5, 2), (3, "begin"): (12, 10, 4),
                 (3, "end"): (12, 30, 15), (3, "return"): (12, 45, 21)}
        self.assertEqual(caller_times(calls, 3, 40, 1), dict(
            begin_end=20, begin_end_cpu=11, end_queued=10, queued_return=5,
            end_return=15, end_return_cpu=6, return_next_begin=5, return_next_begin_cpu=2))
        calls[3, "begin"] = (22, 10, 4)
        row = caller_times(calls, 3, 40, 1)
        self.assertNotIn("begin_end_cpu", row)
        self.assertNotIn("return_next_begin_cpu", row)
        self.assertEqual(row["end_return_cpu"], 6)
        self.assertEqual(caller_times(calls, 3, 46, 1), {})
        calls[3, "begin"] = None
        self.assertEqual(caller_times(calls, 3, 40, 1), {})

    def test_phase_overlap_uses_union_and_strict_pre_scheduling(self):
        windows = [(10, 20), (25, 35), (45, 55)]
        spans = [(0, 10, 0), (9, 13, 8), (11, 27, 10), (12, 15, 9), (27, 32, 25), (55, 57, 53)]
        self.assertEqual(overlap(windows, reversed(spans)), dict(
            windows=3, window_ns=30, all_windows=2, all_ns=17, prior_windows=2, prior_ns=7))
        with self.assertRaises(ValueError):
            overlap([(0, 4), (3, 6)], [])

    def test_pass_filter_keeps_only_calibrated_matching_buffers(self):
        line = ("m2v-passes start=15 ns=9 truncated=false recording=3 commit=6 scheduled=11 "
                "retiring=25 R3840x2160/0#15,BGRA8Unorm,Private,Load+Store>0+0@0=5 C1x1x1@0=3")
        samples = [line, line.replace("false", "true"), line.replace("25", "21"),
                   line.replace("15", "?"), line.replace("11", "16"), line.replace("ns=9", "ns=0")]
        self.assertEqual(list(gpu_spans(samples, "R3840x2160")), [(15, 24, 11)])
        self.assertEqual(list(gpu_spans(samples, "R3840x216")), [])

    def test_join_across_reordered_logs(self):
        stats, rows = check()
        self.assertEqual(stats, {"panel": 1, "joined": 1, "eventless_direct": 1})
        self.assertEqual(rows, [dict(queued_host=1, host_post=2, post_notice=4, queued_sent=6,
                                     sent_glass=4, queued_glass=10, ready_glass=1)])

    def test_other_requests(self):
        stats, rows = check(take=TAKE.replace("waits=0", "waits=1"), host=HOST.replace("present", "swap"),
                            panel=PANEL + ["4 20 17"])
        self.assertEqual(stats, {"panel": 1, "joined": 1})
        self.assertNotIn("ready_glass", rows[0])

    def test_duplicates(self):
        for extra in (HOST, FEEDBACK, SENT, FEEDBACK.replace("42", "41"),
                      SENT.replace("42", "44"), HOST.replace("42", "44")):
            self.assertEqual(check(extra=[extra]), ({"panel": 1, "ambiguous": 1}, []))

    def test_adjacent_presentations_only(self):
        kernel = [TAKE, TAKE.replace("42", "45").replace("10", "16")]
        gpu = [HOST, SENT, FEEDBACK,
               HOST.replace("42", "45").replace("55", "56").replace("ns=10", "ns=16")
               .replace("11,11,12,13,17,18,19", "19,20,21,22,23,24,25"),
               SENT.replace("42", "45").replace("display=7", "display=8").replace("16", "27"),
               FEEDBACK.replace("42", "45").replace("display=7", "display=8").replace("20", "30")]
        panel = PANEL + ["4 40 38"]
        stats, rows = analyze(kernel, gpu, panel, 11, 40)
        self.assertEqual(stats["queued_before_previous_notice"], 1)
        self.assertEqual(rows[1]["notice_next_swap"], -1)
        self.assertEqual(rows[1]["swap_interval"], 6)
        _, rows = analyze(kernel, gpu, panel + ["5 25 24"], 11, 40)
        self.assertNotIn("notice_next_swap", rows[1])

    def test_no_approximate_joins(self):
        for key, change in [
            ("incomplete", dict(take=TAKE.replace("42", "41"))),
            ("no_exact_feedback", dict(feedback=FEEDBACK.replace("20", "21"))),
            ("id_mismatch", dict(sent=SENT.replace("display=7", "display=8"))),
            ("id_mismatch", dict(take=TAKE.replace("10", "9"))),
            ("unconfirmed", dict(feedback=FEEDBACK.replace("timed=1", "timed=0"))),
            ("unconfirmed", dict(sent=SENT.replace("sure=1", "sure=0"))),
            ("unconfirmed", dict(sent=SENT.replace("awaited=1", "awaited=0"))),
            ("unconfirmed", dict(host=HOST.replace("drawn", "pending"))),
            ("invalid_clock", dict(host=HOST.replace("12,13", "14,13"))),
            ("invalid_clock", dict(sent=SENT.replace("16", "21"))),
        ]:
            with self.subTest(change=change):
                self.assertEqual(check(**change), ({"panel": 1, key: 1}, []))

    def test_coverage(self):
        with self.assertRaisesRegex(ValueError, "bracket"):
            check(panel=PANEL[:-1])
