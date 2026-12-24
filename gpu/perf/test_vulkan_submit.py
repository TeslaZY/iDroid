# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from dataclasses import replace

from completion_passes import Part
from vulkan_submit import Submit, by_creation, capture, marked, prefix_groups


def line(start, first=105):
    return (f"m2v-passes start={start} ns=12 truncated=false recording=50 commit=90 "
            f"scheduled=100 retiring=600 R1856x896@0=7 vk_submit {first} 110 112 120 150 "
            "1 0 1 1 2 0 1")


class SubmitTest(unittest.TestCase):
    def test_prefix_signed_overlap_and_totals(self):
        parts, meta = capture([line(170) + " own_vk 1 0 0 0 0 1 0 1 0 0 0 0 0 1 30 40"])
        tag = (True, 0, "upload")
        timing = [((1, 2), 0, {"begin_after_previous": 0})]
        groups = prefix_groups(parts, {0: (1, 2)}, meta, timing)
        self.assertEqual(groups[tag], [dict(before_prefix=-10, prefix=40, tail=-10, total=20)])
        s = meta[0]
        for field in ("calls", "members", "segments", "parts", "waits"):
            changed = {0: replace(s, **{field: 2})}
            self.assertEqual(prefix_groups(parts, {0: (1, 2)}, changed, timing), {})

    def test_prefix_requires_exact_head_and_queries(self):
        text = line(220) + " own_vk 0 1 0 0 0 0 0 0 0 0 5 1 0 "
        for suffix in ("2 0 0", "1 7 5", "0 7 5"):
            _, data = capture([text + suffix])
            self.assertIsNone(data[0].prefix.breakdown(data[0], 220))
        _, data = capture([text + "2 -3 4gpu-host: the frame hint: 42"])
        self.assertEqual(data[0].prefix.breakdown(data[0], 220)["tail"], -7)
        for suffix in ("2 3", "2 3 4 5", "3 3 4", "2 ? 4"):
            with self.assertRaises(ValueError):
                capture([text + suffix])

    def test_interleaved_hint_keeps_only_complete_metadata(self):
        _, data = capture([line(144) + "gpu-host: the frame hint: 60 frames"])
        self.assertEqual(data[0].segments, 1)
        with self.assertRaises(ValueError):
            capture([line(144)[:-1] + "gpu-host: the frame hint: 60 frames"])

    def test_creation_class_never_substitutes_later_segment(self):
        parts, data = capture([line(120), line(140)])
        owners = {1: (1, 2), 0: (1, 2)}
        timing = [((1, 2), 0, {"begin_after_previous": 0, "gap": 30})]
        (tag, row), = by_creation(parts, owners, data, timing)
        self.assertEqual(tag, (True, 0, False, False))
        self.assertEqual(row["after_call"], -30)
        self.assertEqual(list(by_creation(parts, owners, {1: data[1]}, timing)), [])

    def test_reordered_records_and_original_pass_targets(self):
        parts, meta = capture([line(240, 109), line(144)])
        self.assertEqual(parts[0].passes, (((1856, 896), 7),))
        self.assertEqual([meta[i].batch for i in range(2)], [105, 109])
        row = meta[0].breakdown(100, 144)
        self.assertEqual(row["after_call"], -6)
        self.assertEqual(row["driver"], 30)
        self.assertEqual(sum(row.values()) - row["scheduled_to_gpu"], 44)

    def test_exclude_retries_multipart_and_multisegment(self):
        s = Submit(10, 20, 30, 40, 60, 1, 0, 1, 2, 2, 1, 1)
        self.assertEqual(s.breakdown(65, 100)["to_batch"], -55)
        for field in ("calls", "parts", "segments"):
            with self.assertRaises(ValueError):
                replace(s, **{field: 2}).breakdown(65, 100)

    def test_duplicate_or_malformed_metadata(self):
        for raw in [[line(220)]*2, [line(190, 120)], [line(200)[:-1]],
                    [line(230).split(" vk_submit")[0]]]:
            with self.assertRaises(ValueError):
                capture(raw)

    def test_marker_uses_queue_and_first_part_without_filling_holes(self):
        x = Part(100, 20, 130, (((1856, 896), 2),))
        y = Part(160, 20, 190, (((32, 8), 2),))
        owners = {1: (4, 7), 0: (4, 7), 2: (3, 8), 3: (4, 9)}
        self.assertEqual(list(marked([x, x, y, y], owners, (1856, 896))),
                         [(4, 7, [0, None, 3])])
