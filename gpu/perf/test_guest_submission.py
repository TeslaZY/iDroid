# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_flow import ROW
from completion_passes import Part, read_parts
from guest_submission import Calibration, MARK, guest_times, preceding_syncs, shadow_samples, stages


def sample(t, ticks, width=2):
    return ROW.pack(21, 1, t-1, 10, t-1+width, ticks, 125, 3)


class GuestTest(unittest.TestCase):
    def test_preceding_window_requires_both_gaps_and_consecutive_sequence(self):
        # 48 ticks = 2000 ns, 24 ticks = 1000 ns. Only 1 -> 2 skips both.
        pace = {i: (0, 1, 0, i*3000, 0, target, ticks, 0)
                for i, target, ticks in [(1, 1000, 24), (2, 3000, 72), (3, 4000, 120),
                                         (4, 6000, 144), (6, 8000, 192)]}
        xs = [dict(sync_return=t) for t in (3001, 3000, 2000, 2001)]
        gaps = [(1, 2), (2, 3), (3, 4), (4, 6), (6, 7)]
        self.assertEqual(list(preceding_syncs(xs, pace, gaps, 1000)), [(1, [xs[3], xs[1]])])

    def test_shadow_records_require_exact_cb_and_nested_timestamps(self):
        r = [0]*40
        r[16:18] = 3, 7
        r[0], r[1], r[5], r[39], r[6], r[14], r[15] = 10, 12, 13, 20, 22, 25, 28
        raw = MARK.pack(*r)
        args = {(3, 7): (1, 11, 26)}, {(3, 7): 40, (3, 8): 55}, 30, 50
        result, = shadow_samples(raw, *args)
        self.assertEqual((result["sync"], result["upload"], result["commit"]), (7, 2, 15))
        clock = Calibration(sample(1000, 12)+sample(1500, 24))
        with self.assertRaisesRegex(ValueError, "missing calibration"):
            shadow_samples(raw, *args, clock=clock)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            shadow_samples(raw, args[0], {(3, 7): 40, (3, 8): None}, 30, 50)
        r[39] = 24
        for malformed in (b"", raw[:-1], raw*2, MARK.pack(*r)):
            with self.assertRaises(ValueError):
                shadow_samples(malformed, *args)

    def test_clock_brackets_and_discards_slow_or_drifting_pairs(self):
        c = Calibration(sample(1000, 12)+sample(1250, 18, 3000)+sample(1500, 24))
        self.assertEqual(c.offset(1270), 500)
        self.assertIsNone(c.offset(999))
        self.assertIsNone(c.offset(1501))
        self.assertIsNone(Calibration(sample(1000, 12)+sample(9500, 24)).offset(1100))
        self.assertIsNone(Calibration(sample(1000, 12)+sample(101001000, 2424012)).offset(1100))
        with self.assertRaises(ValueError):
            Calibration(sample(1000, 12)+sample(950, 24))

    def test_guest_records(self):
        msg = ROW.pack(10, 1270, 1, 3, 4, 520, 620, 700)
        header = ROW.pack(2, 0, 0, 0, 0, 0, 0, 0)
        self.assertEqual(guest_times(header+msg), {(1, 4): (520, 620, 700)})
        for data in [header, header+msg+msg, header+msg[:-1],
                     header+msg+ROW.pack(7, 1280, 1, 4, 5, 0, 0, 0),
                     header+ROW.pack(10, 1270, 1, 3, 4, 520, 720, 700)]:
            with self.assertRaises(ValueError):
                guest_times(data)

    def test_overlap_and_split_previous_buffer(self):
        c = Calibration(sample(1000, 12)+sample(1500, 24))
        parts = [Part(t, 20, t+25, (((16, 16), 19),)) for t in (1020, 1090, 1210, 1240)]
        owners = {0: (1, 3), 1: (1, 3), 2: (1, 4), 3: (1, 4)}
        data = {(1, 4): (520, 620, 700)}
        mapping = owners, {(1, 4): 1270}
        self.assertEqual(list(stages(parts, mapping, data, c, (16, 16))), [
            ((1, 4), 2, dict(begin_after_previous=-90, encode=100, commit_to_stamp=80,
                             scan_after_stamp=70, gpu_after_stamp=10, span=50, gap=100))])
        owners[0] = owners[1] = (2, 3)
        self.assertEqual(list(stages(parts, mapping, data, c, (16, 16))), [])

    def test_cpu_timestamps_split_first_part_not_last_or_host_scan(self):
        c = Calibration(sample(1000, 12)+sample(1500, 24))
        lines = [f"m2v-passes start={t} ns=10 truncated=false recording={t-60} "
                 f"commit={t-40} scheduled={t-35} retiring={t+20} R16x16@0=9"
                 for t in (1100, 1300, 1360)]
        parts = read_parts(lines, with_cpu=True)
        mapping = ({2: (2, 3), 0: (2, 2), 1: (2, 3)}, {(2, 3): 1320})
        (_, hits, row), = stages(parts, mapping, {(2, 3): (520, 620, 700)}, c, (16, 16))
        self.assertEqual(hits, 2)
        self.assertEqual(row["stamp_to_record"], 40)
        self.assertEqual(row["record_to_submit"], 20)
        self.assertEqual(row["scheduling"], 5)
        self.assertEqual(row["scheduled_to_gpu"], 35)
        self.assertEqual(row["gpu_after_stamp"], 100)
        self.assertEqual(row["scan_after_stamp"], 120)
