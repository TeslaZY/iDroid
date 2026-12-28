# SPDX-License-Identifier: GPL-3.0-or-later
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from buffer_detail import Event, PAGE, RECORD
from pass_rects import (capture, classify, frame_index, full_consumers, inside_wait,
                        render_rows, scissor_state, writer_rows)


def event(kind, *fields):
    return Event(kind, 99, 1, fields + (0,)*(12-len(fields)))


def packed(x, y):
    return x << 32 | y


def command():
    g = defaultdict(list)
    g[49].append(event(49, 50, 2, 7, 2, 0))
    g[4].append(event(4, 50, 2, 7))
    g[19].append(event(19, 50, 4, 25, 3408, 2272, 80))
    full = packed(3408, 2272)
    for chunk in [1, 0]:
        tag = 8-chunk
        part = 80+chunk
        a, b = packed(129, 65), packed(74, 51)
        x, y = packed(128, 64), packed(128, 64)
        g[20].append(event(20, part, 50))
        g[21].append(event(21, part, 50, 0, 0, 10, 4000))
        g[50].append(event(50, tag, chunk, 0, 4, 1, 1, 1, 1, a, b, 2, 1))
        g[51].append(event(51, tag, 0, 4101, 1, 0, 129, 65, 74, 51))
        g[52].append(event(52, tag, 1, 4102, 0))
        g[53].append(event(53, tag, 50, part))
        g[54].append(event(54, tag, a, b, full, a, b, full, 0, 1, 1, 1))
        g[59].append(event(59, tag, a, b, x, y, packed(1, 1), 1))
        g[57].append(event(57, tag, 1, x, y))
        g[55].append(event(55, tag, x, y, 1, 8192, 0, tag*100, 10, 4000, 0, 1))
    return g


class PassRects(unittest.TestCase):
    def test_only_consumed_full_setters(self):
        full, local = (0, 0, 3408, 2272), (2330, 1090, 56, 26)
        sets = [(3, 4101, [full]), (13, 4101, [local]), (20, 4101, [full]),
                (22, 4101, [local]), (29, 4101, [full])]
        draws = [(11, 4103, full), (18, 4103, local), (25, 4103, local),
                 (33, 4103, full), (35, 4103, full)]
        self.assertEqual(full_consumers(sets, draws, None, full),
                         [(3, 11, 4103), (29, 33, 4103), (29, 35, 4103)])
        self.assertEqual(full_consumers(sets, draws, (33, "unbounded-draw"), full),
                         [(3, 11, 4103)])
        self.assertEqual(full_consumers([], [(1, 4103, "default")], None, full), [])

    def test_wait_clock_bounds(self):
        wait = event(7, 50, 30)  # guest [30,99], clock offset in [2,5]
        self.assertTrue(inside_wait(35, 101, wait, 2, 5))
        self.assertIsNone(inside_wait(34, 101, wait, 2, 5))
        self.assertIsNone(inside_wait(35, 102, wait, 2, 5))
        self.assertFalse(inside_wait(31, 101, wait, 2, 5))
        self.assertFalse(inside_wait(35, 105, wait, 2, 5))
        self.assertIsNone(inside_wait(35, 101, None, 2, 5))
        self.assertIsNone(inside_wait(0, 101, wait, 2, 5))

    def test_reorder_and_present(self):
        g = command()
        # Only the third submission is the named writer.
        for k, data in [(30, (81, 0, 1)), (31, (81, 2, 9)), (32, (81, 0, 1)),
                        (34, (81, 0, 1)), (36, (81, 25))]:
            g[k].append(event(k, *data))
        cycles = [dict(queue=2, first=7, count=3)]
        a, b = render_rows(g, frame_index(g, cycles))
        self.assertEqual((a["part"], a["index"], a["gpu_ns"]), (80, 0, 800))
        self.assertEqual((b["part"], b["index"], b["gpu_ns"]), (81, 1, 700))
        self.assertTrue(a["is_display"])
        self.assertEqual((a["frame_first"], a["present_key"], a["pixels"]), (7, 81, 8192))
        self.assertEqual(a["bounded_union"], (129, 65, 74, 51))
        self.assertEqual(a["aligned"], (128, 64, 128, 64))
        g[32] = [event(32, 81, 0, 0)]
        a, _ = render_rows(g, frame_index(g, cycles))
        self.assertIsNone(a["is_display"])

    def test_drop_whole_command(self):
        for k in [20, 21, 50, 52, 53, 54, 55, 57, 59]:
            g = command()
            g[k].pop()
            errors = []
            self.assertEqual(list(render_rows(g, errors=errors)), [])
            self.assertEqual(len(errors), 1)
        for k in (50, 53, 54, 55):
            g = command()
            g[k].append(g[k][0])
            with self.assertRaises(ValueError):
                list(render_rows(g))

    def test_absent_time_and_no_load(self):
        g = command()
        g[55][0] = event(55, 7, 0, 0, 0, 0, 0, (1 << 64)-1, 10, 4000, 0, 1)
        g[57].pop(0)
        _, row = render_rows(g)
        self.assertIsNone(row['gpu_ns'])
        self.assertEqual(row["pixels"], 0)

    def test_unknown_array_does_not_disqualify_earlier_bounded_draw(self):
        arr = [event(51, 7, 0, 1, 2, i, i, i, 8, 9) for i in range(2)]
        one = event(51, 7, 1, 1, 1, 0, 30, 40, 3, 12)
        draw = event(52, 7, 2, 2, 0)
        self.assertEqual(scissor_state(arr+[one, draw], 3, 1)[2:], ((30, 40, 3, 12), None))
        self.assertEqual(scissor_state(arr+[draw], 3, 1)[3], (2, "array"))
        with self.assertRaises(ValueError):
            scissor_state(arr[:1]+[draw], 3, 1)

    def test_classification(self):
        full = (0, 0, 3408, 2272)
        local = (1, 2, 3404, 2269)
        for r, u, invalid, h, m, p, a, why in [
                (full, full, None, full, full, full, full, "explicit-full"),
                ("default", None, (2, "default"), None, None, full, full, "default-full"),
                (local, local, (6, "late-store-resolve"), None, None, full, full, "decoder-fallback"),
                (local, local, None, local, None, full, full, "descriptor-mismatch"),
                (local, local, None, local, local, full, full, "runtime-fallback"),
                (local, local, None, local, local, local, full, "alignment-full"),
                (local, local, None, local, local, local, local, "partial")]:
            self.assertEqual(classify([(1, 1, r)], u, invalid, h, m, p, p, a, full), why)
        opposite = [(1, 1, (0, 0, 32, 32)), (4, 1, (3376, 2240, 32, 32))]
        for draws in [opposite, opposite+[(5, 1, full)]]:
            self.assertEqual(classify(draws, full, None, full, full, full, full, full, full),
                             "union-full")
        self.assertEqual(classify(opposite, full, (7, "late-store-resolve"),
                                  None, None, full, full, full, full), "union-full")

    def test_refuse_an_unconfirmed_prefix(self):
        a, b = render_rows(command())
        frames = [dict(r, frame_first=7, command=1, shown_surface=25,
                       present_key=81, is_display=True) for r in (a, b)]
        ref = dict(frames[1], frame_first=4, present_key=61)
        self.assertEqual(writer_rows(frames+[ref], 7, 2, 4), [frames[0]])
        for update in (dict(shown_surface=24), dict(present_key=None), dict(reach=(0,0,1,1)),
                       dict(load=2), dict(store=2), dict(samples=2), dict(resolving=1)):
            with self.assertRaises(ValueError):
                writer_rows(frames+[dict(ref, **update)], 7, 2, 4)

    def test_binary_bounds(self):
        with TemporaryDirectory() as name:
            path = Path(name)/"raw.bin"
            head = [0]*2048
            head[127:129] = [1, 1]
            record = RECORD.pack(1, 49, 12, 2, *([0]*12))
            path.write_bytes(PAGE.pack(*head)+record)
            self.assertEqual(len(capture(path)[49]), 1)
            for offset, value in ((0, 1), (127, 0), (128, 524161)):
                changed = head.copy()
                changed[offset] = value
                path.write_bytes(PAGE.pack(*changed)+record)
                with self.assertRaises(ValueError):
                    capture(path)


if __name__ == "__main__":
    unittest.main()
