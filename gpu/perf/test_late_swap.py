# SPDX-License-Identifier: GPL-3.0-or-later
"""Conditions for applying S9 feedback to a single in-flight presentation."""
from pathlib import Path
import tempfile
import unittest

from late_swap import analyze, budget
import swap_pressure as q


class LateSwap(unittest.TestCase):
    def test_bounds(self):
        for hz in (90, 120, 144):
            period = 1_000_000_000 // hz
            for age, limit in ((-1, 0), (period, 0), (period + 1, 1), (3 * period, period)):
                self.assertEqual(budget(age, 1, 2, hz), limit)
        for old, new, hz in ((0, 2, 120), (1, 0, 120), (1, 1, 120), (1, 2, 60)):
            self.assertEqual(budget(90_000_000, old, new, hz), 0)

    def trace(self, at, begin, generation=1):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            events = [(0, q.END, 1, 1), (1, q.TAKE, 1),
                      (2, q.QUEUE, 3, 2_000_000, 4), (3, q.END, 3, 1),
                      (12, q.TAKE, 3, 2_000_000), (13, q.POST, 3, 1, 2_000_000, 4),
                      (14, q.QUEUE, 6, 14_000_000, 5), (15, q.END, 6, 1)]
            raw = bytearray(q.RECORD.size)
            for i, (t, *fields) in enumerate(events):
                raw += q.RECORD.pack(i + 1, t * q.MS, *fields, *([0] * (5 - len(fields))), 1)
            (d / 'ring').write_bytes(raw)
            (d / 'swaps.csv').write_text(
                'swap,queued_ms,present_id,reply_ms,reply,writer_gpu_begin_ms\n'
                f'3,2,{generation},{at},drawn,{begin}\n6,14,,,,\n')
            (d / 'run.gpu').write_text(
                'op=present surface=4 swap_ns=2000000 wait=0:0 release=0:0 '
                f'seq=1 state=drawn result=0 ns=1,2,3,4,{at * q.MS}\n')
            return analyze(d, 120)

    def test_gpu_measurement_does_not_control_admission(self):
        for begin in (11, 18, ''):
            n, busy, rows = self.trace(15, begin)
            self.assertEqual((n, busy), (2, 1))
            self.assertEqual(rows[0][:4], (3, 6, 1_666_667, 1_000_000))

    def test_already_notified_is_excluded(self):
        self.assertEqual(self.trace(13, 19), (2, 0, []))

    def test_reject_different_host_submission(self):
        with self.assertRaisesRegex(ValueError, "generation"):
            self.trace(15, 12, 2)

