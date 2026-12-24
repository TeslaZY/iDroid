# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_passes import Part
from completion_flow import ROW
from target_bursts import command_rows, groups, next_offsets, ownership, summarize, window


TARGET = (2400, 1230)


def part(t, size=TARGET):
    return Part(t, 8, t+9, ((size, 2), (size, 4)))


class BurstTest(unittest.TestCase):
    def setUp(self):
        self.display = (10, [(t, t-8) for t in (50, 100, 110, 130, 140, 180, 210)])
        self.trace = ({}, {})
        for i, (t, _) in enumerate(self.display[1]):
            self.trace[0][i] = (1, 0, t-18, t-17, 0, 0, 0)
            self.trace[1][i] = (2, 0, t-8, t-6, t, 0, 0)

    def test_parts_and_presentation_interval_start_are_distinct(self):
        parts = [part(20), part(90), part(101), part(111), part(199), part(250)]
        count, gaps, report = summarize(parts, self.display, self.trace, 80, 200, TARGET, 20)
        self.assertEqual(count, 5)
        self.assertEqual(gaps, [(2, 3), (4, 5)])
        self.assertEqual(report, [(90, 111, 6, 18, [(2, 3, 20)]), (199, 199, 2, 6, [])])

    def test_exclude_cut_bursts_and_allow_exact_quiet_interval(self):
        parts = [part(70), part(81), part(101), part(198), part(211)]
        self.assertEqual(len(list(groups(parts, TARGET, 20))), 3)
        self.assertEqual(summarize(parts, self.display, self.trace, 80, 200, TARGET, 20)[2],
                         [(101, 101, 2, 6, [(2, 3, 9)])])

    def test_glass_only_reports_times_without_inventing_panel_ids(self):
        parts = [part(20), part(90), part(250)]
        self.assertEqual(summarize(parts, self.display, None, 80, 200, TARGET, 20),
                         (5, [(110, 130), (140, 180)], [(90, 90, 2, 6, [(110, 130, 20)])]))
        with self.assertRaises(ValueError):
            window(parts, self.display, None, 80, 230)

    def test_next_buffer_uses_actual_tail_same_queue_and_consecutive_ids(self):
        parts = [part(10), part(24), part(32), part(40), part(50)]
        owners = {1: (2, 3), 0: (2, 3), 2: (4, 4), 3: (2, 4), 4: (2, 6)}
        mapping = (owners, {(2, 4): 30, (2, 6): 45, (4, 4): 28})
        self.assertEqual(dict(next_offsets(parts, mapping)), {(2, 3): (-2, 8, 1)})

    def test_missing_coverage_or_inconsistent_panel_is_an_error(self):
        with self.assertRaises(ValueError):
            summarize([part(100)], self.display, self.trace, 80, 200, TARGET)
        with self.assertRaises(ValueError):
            window([], (10, self.display[1][:3]+self.display[1][4:]), self.trace, 80, 200)

    def test_split_buffer_offsets_use_first_part_and_report_missing_owner(self):
        parts = [part(80, (8, 8)), part(90), part(101), part(125), part(170)]
        rows = [(7, 75, 22, 1, 5, 1024, 0, 0)]
        for w, h in [(8, 8)]*2 + [TARGET]*4:
            rows.append((9, 76, 22, 1, 5, w << 32 | h, 1, 0))
        rows.append((3, 111, 22, 1, 5, 80, 104, 0))
        raw = ROW.pack(len(rows), 0, 0, 0, 0, 0, 0, 0) + b"".join(ROW.pack(*r) for r in rows)
        matches = ownership(raw, parts, 70, 160)
        self.assertEqual(list(command_rows(parts, matches, TARGET, [(90, 101), (125, 125)])),
                         [(90, (22, 5), 4, 12, 5), (125, None, 2, 6, None)])
