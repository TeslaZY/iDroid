# SPDX-License-Identifier: GPL-3.0-or-later
"""Only explicit load chains may link a target to a later display request."""

from dataclasses import replace
import unittest

import submit_room as room
import surface_reuse as audit


def part(start, duration=6, target="6"):
    return room.Part(
        start,
        duration,
        start - 2,
        start - 1,
        start + duration + 1,
        1,
        1,
        2,
        (target,),
        ("image",),
        True,
        1,
    )


def ops(target="6", image="image", shadow="shadow", action="Load", region="8x8", method="draw"):
    return [
        f"R8x8/0#{target},BGRA8Unorm,Private,{action}+Store>0+0@0=1",
        f"Snapshot{region}/8x8/{image}/{shadow}/{method}@0=1",
        f"SeedAndDraw{region}/{image}@0=1",
    ]


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        self.parts = [part(10), part(20, target="11"), part(30), part(40)]
        self.groups = {i: [p] for i, p in enumerate(self.parts, 1)}
        self.frames = {2: (5, 12, 19, "drawn"), 4: (4, 35, 39, "pending")}
        self.labels = {10: ops(), 20: ops("11", "other", "backup"), 30: ops(), 40: ops()}
        self.finished = {s: (p.start, p.ns) for s, (p,) in self.groups.items()}

    def path(self):
        return audit.chain(
            1,
            "8x8",
            self.frames,
            {"11": 5, "6": 4},
            self.groups,
            self.groups,
            self.finished,
            self.parts,
            [p.start for p in self.parts],
            self.labels,
        )

    def test_reads_before_later_present_and_partial_reload(self):
        self.labels[40] = ops(region="4x4", method="transfer")
        row = self.path()
        self.assertEqual((row["next_read"], row["next_present"], row["steps"]), (3, 4, 2))
        self.assertEqual(
            (row["match"], row["path"], row["next_state"]), ("exact", "exact", "pending")
        )

    def test_invalid_initial_dependency_never_claims_load(self):
        for labels in (
            ops(image="new"),
            ops(shadow="other"),
            ops(action="Clear"),
            ops(region="4x4", method="transfer"),
            ops()[:-1],
            ops(shadow="image"),
        ):
            with self.subTest(labels=labels):
                self.labels[30] = labels
                self.assertIsNone(self.path()["next_read"])

    def test_late_clear_preserves_first_read_only(self):
        self.labels[40] = ops(action="Clear")
        row = self.path()
        self.assertEqual(row["next_read"], 3)
        self.assertIsNone(row["next_present"])

    def test_other_queue_reference_breaks_chain(self):
        self.parts.insert(2, part(25, 1))
        self.labels[25] = ops(image="else", shadow="image")
        self.assertIsNone(self.path()["next_read"])

    def test_missing_or_mismatched_frame_breaks_chain(self):
        self.frames[4] = (5, 35, 39, "drawn")
        self.assertIsNone(self.path()["next_present"])
        with self.assertRaises(ValueError):
            audit.display_map({1: (4, 5, 8, "drawn"), **self.frames}, self.groups)
        del self.groups[3]
        self.assertIsNone(self.path()["next_read"])

    def test_clamped_end_requires_exact_match_and_correct_order(self):
        a, b, c = part(10, 6), part(15, 5), part(22)

        def recover(end, second=b):
            return audit.follow_group(
                1, {}, {1: (10, end - 10), 2: (22, 6)}, [a, second, c], [10, 15, 22]
            )

        self.assertEqual(recover(20), [a, b])
        self.assertFalse(recover(21))
        self.assertFalse(recover(20, replace(b, commit=4)))
        self.assertFalse(audit.follow_group(1, {}, {1: (10, 10)}, [a, b, c], [10, 15, 22]))

    def test_incomplete_feedback_is_only_a_span(self):
        text = "PGATE finished q=9 seq=1 gpu=(10, 20) t=interrupted"
        self.assertEqual(audit.span_headers(text, 9), {1: (10, 10)})
        self.assertFalse(audit.span_headers(text.replace(", 20)", ", x)"), 9))
        with self.assertRaises(ValueError):
            audit.span_headers(text + "\n" + text, 9)

    def test_host_match_requires_one_writer_and_matching_surface(self):
        text = """PGATE input id=12 sid=4 block=None
PGATE push id=12 t=1 depth=0 raw=[(9, 8)]
PGATE check id=12 t=2 ready=true fill=None signal=None writers=[(9, 8, false, true, false)]
gpu-host: frame: op=present surface=4 swap_ns=100 wait=0:0 release=0:0 seq=12 state=pending result=0 ns=101,102,103,104,105,106,107
"""
        self.assertEqual(audit.host(text, 9, {8}), {8: (4, 100, 105, "pending")})
        for bad in (
            text.replace("sid=4", "sid=7"),
            text.replace("signal=None", "signal=Some(3)"),
            text.replace("seq=12", "seq=2"),
        ):
            with self.assertRaises(ValueError):
                audit.host(bad, 9, {8})

    def test_episode_denominator_is_intervals_and_does_not_expand_at_followup(self):
        text = []
        for seq in (1, 2, 3, 4, 5):
            begin = seq * 10_000_000
            on_a = seq in (1, 4)
            work = ops("11", "other", "partner") if on_a else ops()
            text.extend(
                (
                    f"m2v-passes start={begin} ns=7 truncated=false recording=0 commit={begin - 10} "
                    f"scheduled={begin - 8} retiring={begin + 10} {' '.join(work)}",
                    f"PGATE finished q=9 seq={seq} gpu=({begin}, {begin + 7}) t={begin + 12}",
                    f"PGATE submitted q=9 seq={seq} cb=f t={begin - 2}",
                )
            )
            if seq in (1, 4, 5):
                sid = 5 if on_a else 4
                text.extend(
                    (
                        f"PGATE input id={seq} sid={sid} block=None",
                        f"PGATE push id={seq} t=1 depth=0 raw=[(9, {seq})]",
                        f"PGATE check id={seq} t=2 ready=true fill=None signal=None writers=[(9, {seq}, false, true, false)]",
                        f"gpu-host: frame: op=present surface={sid} swap_ns={begin - 3} wait=0:0 release=0:0 "
                        f"seq={seq} state=drawn result=0 ns=1,2,3,4,{begin + 1},{begin + 2},{begin + 3}",
                    )
                )
        rows, controls = audit.analyze(
            "\n".join(text), 9, "8x8", 1, 100, 0, [(0, 100), (60_000_000, 100)]
        )
        self.assertEqual(len(controls), 1)
        self.assertEqual(
            [(r["seq"], r["next_read"], r["next_present"]) for r in rows], [(2, 3, 5), (3, 5, 5)]
        )
        self.assertEqual(len({r["previous"] for r in rows}), 1)
