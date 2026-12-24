# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_passes import Part, SCREEN, buffers, burst, match, read_parts
from completion_flow import ROW
from compare_passes import compare, stable_rate


def run(parts, end=130, targets=(SCREEN, (2624, 1792))):
    return match(parts, [p.start for p in parts], 100, end, 170, targets)


class PassTest(unittest.TestCase):
    def setUp(self):
        self.first = Part(100, 10, 115, ((SCREEN, 9),), ("6",))
        self.other = Part(111, 5, 130, (((64, 32), 4),))
        self.last = Part(121, 20, 160, (((2592, 1792), 17),))
        self.parts = [self.first, self.other, self.last]

    def test_interleaved_work_and_clipped_target(self):
        # Completion end 130 includes the work but omits the gap before 121.
        self.assertEqual(run(self.parts), (0, 2))
        self.assertIsNone(run(self.parts, 131))
        self.assertIsNone(run(self.parts, targets=(SCREEN, (128, 32))))
        self.assertIsNone(run(self.parts, targets=(SCREEN, SCREEN)))
        self.assertIsNone(run(self.parts[1:]))
        self.assertIsNone(run(self.parts, targets=(SCREEN,)))

    def test_reject_multiple_exact_subsequences(self):
        extra = Part(118, 20, 165, (((512, 512), 19),))
        self.assertIsNone(run([self.first, extra, self.last]))
        self.assertIsNone(run([self.first, *self.parts]))

    def test_overlapping_calibration_caps_end_without_tolerance(self):
        overlapping = Part(109, 20, 150, self.last.passes)
        self.assertEqual(run([self.first, overlapping], 129), (0, 1))
        self.assertIsNone(run([self.first, overlapping], 130))
        self.assertIsNone(run([self.first, overlapping], 128))

    def test_reject_late_retirement(self):
        late = Part(121, 20, 171, self.last.passes)
        self.assertIsNone(run([self.first, late]))

    def test_reject_partial_or_interrupted_passes(self):
        line = ("m2v-passes start=100 ns=10 truncated=false recording=1 commit=2 "
                "scheduled=3 retiring=115 R3840x2160/0#6,BGRA8Unorm,Private,Load+Store>0+0@0=9")
        self.assertEqual(read_parts([line]), [self.first])
        for old, new in (("false", "true"), ("@0=", "@1="), ("=9", "=?"),
                         ("commit=2", "commit=4"), ("=9", "=9 Cindirect@0=5")):
            self.assertFalse(read_parts([line.replace(old, new)])[0].passes)

    def test_accounting_and_missing_targets(self):
        rows = [(7, 80, 17, 1, 40, 1200, 0, 0),
                (9, 82, 17, 1, 40, 3840 << 32 | 2160, 5, 0),
                (9, 83, 17, 1, 40, 2624 << 32 | 1792, 2, 0),
                (3, 170, 17, 1, 40, 100, 130, 500)]

        def parse(data):
            raw = ROW.pack(len(data), 0, 0, 0, 0, 0, 0, 0) + b"".join(ROW.pack(*r) for r in data)
            return dict(buffers(raw, self.parts, 160, 200))

        self.assertEqual(parse(rows)[17, 40],
                         dict(draws=7, parts=2, passes=2, screen=1, gpu=30, screen_ns=9,
                              large_ns=0, rg_size_ns=17, residual_ns=4, screen_slot=6))
        self.assertIsNone(parse(rows[1:])[17, 40])
        self.assertIsNone(parse(rows[:2] + rows[3:])[17, 40])
        other = [(*r[:4], 41, *r[5:]) for r in rows]
        self.assertEqual(parse(rows + other), {(17, 40): None, (17, 41): None})
        with self.assertRaises(ValueError):
            parse(rows + rows)

    def test_target_key_uses_local_slots_load_actions_and_draws(self):
        def key(second="6", load="Load", draws=(2, 3), timing=8):
            prefix = "R2786x1972/0#"
            line = ("m2v-passes start=100 ns=20 truncated=false recording=1 commit=2 "
                    f"scheduled=3 retiring=125 {prefix}6,BGRA8Unorm,Private,Clear+Store>1+0@0=8 "
                    f"{prefix}{second},BGRA8Unorm,Private,{load}+Store>0+0@0={timing}")
            parts = read_parts([line], group_work=True)
            size = 2786 << 32 | 1972
            events = (ROW.pack(4, 0, 0, 0, 0, 0, 0, 0) + ROW.pack(7, 81, 1, 1, 2, 1200, 0, 0)
                      + ROW.pack(9, 82, 1, 1, 2, size, draws[0], 0)
                      + ROW.pack(9, 83, 1, 1, 2, size, draws[1], 0)
                      + ROW.pack(3, 130, 1, 1, 2, 100, 120, 0))
            row = next(buffers(events, parts, 110, 140, group_work=True))[1]
            self.assertEqual(row["interval"], (100, 120))
            self.assertEqual(row["large_load_ns"], timing if load == "Load" else 0)
            self.assertEqual(row["large_clear_ns"], 8 + (timing if load == "Clear" else 0))
            self.assertEqual(row["next_screen_ns"], 0)
            return row["work"]

        self.assertEqual(key("12"), key("8", timing=9))
        self.assertNotEqual(key(), key("7"))
        self.assertNotEqual(key(), key(load="Clear"))
        self.assertNotEqual(key(), key(draws=(3, 2)))

    def test_next_screen_is_only_the_immediate_render_across_a_split(self):
        head = "m2v-passes start={} ns=10 truncated=false recording=1 commit=2 scheduled=3 retiring={}"
        parts = read_parts([
            head.format(100, 115) + " R2786x1972/0#3,BGRA8Unorm,Private,Load+Store>0+0@0=7",
            head.format(120, 140) + " R3840x2160/0#1,BGRA8Unorm,Private,Load+Store>0+0@0=4"
            + " R3840x2160/0#1,BGRA8Unorm,Private,Load+Store>0+0@0=5",
        ], group_work=True)
        data = [(5, 0, 0, 0, 0, 0, 0, 0), (7, 81, 1, 1, 2, 1200, 0, 0),
                (9, 82, 1, 1, 2, 2786 << 32 | 1972, 1, 0),
                (9, 83, 1, 1, 2, 3840 << 32 | 2160, 5, 0),
                (9, 84, 1, 1, 2, 3840 << 32 | 2160, 3, 0),
                (3, 155, 1, 1, 2, 100, 120, 0)]
        events = b"".join(ROW.pack(*row) for row in data)
        row = next(buffers(events, parts, 110, 160, group_work=True))[1]
        self.assertEqual(row["next_screen_ns"], 4)
        self.assertEqual(row["screen_ns"], 9)
        self.assertEqual(row["interval"], (100, 130))

    def test_matched_group_delta_is_not_weighted_by_frequency(self):
        def rows(n, count):
            return [dict.fromkeys(("gpu", "large_ns", "large_clear_ns", "large_load_ns",
                                   "next_screen_ns", "rg_size_ns", "screen_ns", "residual_ns"), n)] * count
        a = {1: rows(10, 100), 2: rows(7, 3), 3: rows(99, 1)}
        b = {1: rows(9, 10), 2: rows(9, 5), 3: rows(1, 20)}
        groups, counts, results = compare(a, b, 3)
        self.assertEqual((groups, counts), (2, [103, 15]))
        self.assertEqual(results["gpu"], (8.5, 9, 0.5, 1))
        with self.assertRaises(ValueError):
            compare(a, b, 11)

    def test_clock_transition_between_parts_is_excluded(self):
        events = [(0, 1), (200_000, 1), (400_000, 2), (500_000, 1), (800_000, 1)]
        self.assertEqual(stable_rate(events, 100_000, 300_000), 1)
        self.assertIsNone(stable_rate(events, 100_000, 600_000))
        self.assertIsNone(stable_rate(events, 100_000, 375_000))
        self.assertIsNone(stable_rate(events, 10, 200_000))
        self.assertIsNone(stable_rate(events, 600_000, 850_000))

    def test_burst_needs_the_following_observation_and_excludes_its_work(self):
        data = ROW.pack(6, 0, 0, 0, 0, 0, 0, 0)
        rows = {}
        for i, offset in enumerate((3, 7, 11)):
            t = 100 + 10*i
            data += ROW.pack(7, t, 2, 1, i, 20, 0, 0)
            data += ROW.pack(3, t+30, 2, 1, i, t+offset, t+offset+12, 0)
            rows[2, i] = dict(screen=3, gpu=12, screen_ns=8, screen_slot=6+i)
        self.assertEqual(burst(data, rows, 0, 1),
                         dict(host_span_ns=20, start_offset_change_ns=8,
                              gpu_ns=24, screen_ns=16, screen=6, slots=[6, 7]))
        with self.assertRaises(ValueError):
            burst(data, rows, 0, 2)
