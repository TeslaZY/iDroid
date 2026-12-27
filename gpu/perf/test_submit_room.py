# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for offline queue reconstruction."""

import io
from contextlib import redirect_stdout
from dataclasses import replace
import unittest

import submit_room as q

MS = q.MS


def part(start, duration=1, commit=None, snapshots=0):
    if commit is None:
        commit = start - 1
    return q.Part(
        start * MS,
        duration * MS,
        commit * MS,
        commit * MS,
        (start + duration) * MS,
        snapshots,
        0,
        0,
    )


class SubmissionTests(unittest.TestCase):
    def test_merged_end_omits_hole(self):
        a, b = part(2), part(8, 2)
        self.assertEqual(q.align([a, b], {1: (a.start, 3 * MS)}), {1: [a, b]})
        self.assertFalse(q.align([a, b], {1: (a.start, b.end - a.start)}))

    def test_ambiguous_duplicate_or_overlapping_parts(self):
        a, b = part(2, 3), part(4)
        self.assertFalse(q.align([a, b], {1: (a.start, 4 * MS)}))
        self.assertFalse(q.align([a, a], {1: (a.start, a.ns)}))
        b = part(7)
        self.assertFalse(q.align([a, b], {1: (a.start, 4 * MS), 2: (b.start, b.ns)}))

    def test_frequency_needs_both_edges_and_no_change(self):
        events = [(0, 1), (MS, 2), (2 * MS, 1), (4 * MS, 1)]
        self.assertTrue(q.stable(events, 3 * MS, 3 * MS, 1))
        self.assertFalse(q.stable(events, MS // 2, 3 * MS, 1))
        self.assertFalse(q.stable(events, 2 * MS, 3 * MS, 1))
        self.assertFalse(q.stable(events, 3 * MS, 5 * MS, 1))

    def test_queue_cost_and_feedback_window(self):
        self.assertEqual(q.next_run(9, 4), 7)
        self.assertEqual(q.next_run(4, 9), 9)
        history = {i: [part(i * 2)] for i in range(1, 53)}
        history[53] = [part(106, 2)]
        history[54] = [part(110, 12)]
        history[55] = [part(123, 8, 111), part(132, 11, 112)]
        _, rows, singles = q.audit(history, {55: 125 * MS}, {55})
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["estimated"], row["measured"]), (4 * MS, 19 * MS))
        self.assertEqual(row["high"], 24 * MS)
        self.assertEqual(row["gap"], MS)
        # A retirement on a scheduled boundary makes the stage estimate ambiguous.
        self.assertFalse(
            q.audit({**history, 55: [part(123, 8, 111), part(132, 11, 122)]}, {55: 125 * MS}, {55})[
                1
            ]
        )
        del history[52]
        self.assertFalse(q.audit(history, {55: 125 * MS}, {55})[1])

    def test_class_uses_only_retired_parts_before_first_commit(self):
        groups = {i: [part(i * 2)] for i in range(1, 53)}
        for i, duration in enumerate((8, 9, 10)):
            groups[i + 53] = [replace(part(106 + i * 12, duration), whole=4)]
        groups[56] = [part(144)]
        groups[57] = [replace(part(146, 20), whole=4)]
        groups[58] = [replace(part(167, 16, 151), whole=4), part(184, 3, 153)]
        _, rows, singles = q.audit(groups, {58: 178 * MS}, {58})
        # The 20 ms part was still running. Only 8, 9, 10 are available.
        self.assertEqual(singles[-2]["by_count"], 9 * MS)
        self.assertEqual(rows[0]["by_count"], 10 * MS)
        self.assertEqual(rows[0]["plain"], 18 * MS)

    def test_no_double_count_or_self_attribution(self):
        groups = {
            1: [part(2)],
            2: [part(5, 10)],
            3: [part(14, 8, 6)],
            4: [part(22, 8, 7), part(31, 2, 9)],
        }
        waits, _, _ = q.audit(groups, {4: 30 * MS}, {4})
        self.assertEqual(waits, [(4, 21 * MS, 13 * MS, True)])

    def test_intermediate_gpu_work_and_missing_sequences(self):
        groups = {1: [part(10, 5, 3)], 2: [part(16, 2, 5)], 3: [part(19, 1, 7)]}
        self.assertEqual(
            list(q.cycles(groups, {1, 3}, [], None)), [(1, 3, 4 * MS, 7 * MS, 2 * MS, 5 * MS)]
        )
        del groups[2]
        self.assertFalse(list(q.cycles(groups, {1, 3}, [], None)))

    def test_attachment_reuse_needs_matching_source_and_load(self):
        a = replace(part(2), targets=("1",))
        b = replace(part(4, snapshots=2), targets=("2",), sources=("im",))
        c = replace(part(6), targets=("1",))
        for load, image, count in [(True, "im", 1), (False, "im", 0), (True, "new", 0)]:
            d = replace(part(8), targets=("2",), sources=(image,), load=load)
            groups = {1: [a], 2: [b], 3: [c], 4: [d]}
            with redirect_stdout(io.StringIO()) as text:
                q.cycle_report(list(q.cycles(groups, {1, 3}, [], None)), groups, 2)
            self.assertIn(f"ABA_with_one=1 next_load_same_source={count}", text.getvalue())

    def test_log_requires_one_consistent_writer(self):
        text = """PGATE push id=7 t=100 depth=0 raw=[(9, 8)]
PGATE check id=7 t=109 ready=true fill=None signal=None writers=[(9, 8, false, true, false)]
PGATE submitted q=9 seq=8 cb=f t=104
PGATE finished q=9 seq=8 gpu=(5, 15) t=117
m2v-passes start=5 ns=10 truncated=false recording=1 commit=2 scheduled=3 retiring=16 R8x8/0#1,BGRA8,Private,Load+Store>1+0@0=1 Snapshot8x8/8x8/img/tmp/transfer@0=4 SeedAndDraw8x8/img@0=3
"""
        parts, _, sent, writers = q.read(text, 9, 100, "8x8")
        self.assertEqual((sent, writers), ({8: 4}, {8}))
        p = parts[0]
        self.assertTrue(p.load)
        self.assertEqual((p.snapshots, p.snapshot_ns, p.full_ns), (1, 4, 7))
        self.assertEqual(p.whole, 1)
        self.assertEqual((p.targets, p.sources), (("1",), ("img",)))
        for bad in [
            text + text,
            text.replace("truncated=false", "truncated=true"),
            text.replace("writers=[(9, 8,", "writers=[(9, 7,"),
        ]:
            with self.assertRaises(ValueError):
                q.read(bad, 9, 100, "8x8")
