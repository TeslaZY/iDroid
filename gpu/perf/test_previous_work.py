# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from types import SimpleNamespace

from previous_work import command, covered, report
from submission_stream import bursts, guard, summary


class TestPreviousWork(unittest.TestCase):
    def test_coverage_unions_overlapping_intervals(self):
        self.assertEqual(covered([(15, 28), (10, 20), (29, 33), (13, 16)]), 22)
        for bad in [(0, 3), (3, 2)]:
            with self.assertRaises(ValueError):
                covered([bad])

    def test_timeline_requires_matching_buffers(self):
        def event(t, *v):
            return SimpleNamespace(time=t, v=v)
        rows = [dict(cb=55, tag=9, part=3, target=12, gpu_ns=80,
                     reach=(0, 0, 3408, 2272), full_preload=True)]
        table = {20: {3: [event(30, 3, 55)]}, 21: {3: [event(150, 3, 55, 45, 46, 52, 145)]},
                 26: {3: [event(39, 3, 55, 31)]}, 27: {3: [event(44, 3, 55, 40)]},
                 50: {9: [event(12, 9)]}}
        cmd = command(rows, table)
        self.assertEqual((cmd['sync_in'], cmd['all_gpu'], cmd['holes']), (8, 80, 0))
        table[26][3] = [event(39, 3, 54, 31)]
        with self.assertRaises(ValueError):
            command(rows, table)
        table[26][3] = [event(39, 3, 55, 25)]
        with self.assertRaises(ValueError):
            command(rows, table)

    def test_schedule_slack_is_signed(self):
        a = dict(first=10, last=60, all_gpu=20, small_gpu=1, full_gpu=19, large_gpu=15)
        b = dict(a, first=64, last=95, scheduled=61, submitted=48)
        stats = report([(a, b)])
        self.assertEqual(stats['scheduled'], (0, -1, -1))
        self.assertEqual(stats['submitted'], (1, 12, 12))
        self.assertEqual((stats['gap'], stats['span']), (4, 85))


class TestHostSubmission(unittest.TestCase):
    def setUp(self):
        self.lines = ['test result: ok. 1 passed; 0 failed']
        for k, side in enumerate((0, 2, 2, 0)):
            for j in (0, 1):
                cb = 100 + 4*k + 2*j
                self.lines.append(f'STREAM {k//2} {cb} {side} 99 {j} {12*j} {10+12*j} '
                                  f'{25+50*j} {40+50*j}')
                self.lines.append(f'FLOW {k//2} {cb} {side} 1 4 8 {40+38*j} 0 1 1 2')

    def test_exclude_initial_latency_from_completion_interval(self):
        data = bursts(self.lines, 2)
        self.assertEqual(len(data), 4)
        r = summary(data[1, 2])
        self.assertEqual((r['issue'], r['whole'], r['interval'], r['ready']), (11, 45, 50, 2))

    def test_reject_incomplete_and_reordered_samples(self):
        for lines in (self.lines[1:], self.lines[:-2], self.lines + self.lines[-1:],
                      [s.replace('STREAM 0 102', 'STREAM 0 112') for s in self.lines],
                      [s.replace('25 40', '55 40') for s in self.lines]):
            with self.assertRaises(ValueError):
                bursts(lines, 2)

    def test_only_transient_lock_failures_can_change(self):
        self.assertEqual(guard(1, 0, 1), (1, 0, 1))
        self.assertEqual(guard(2, 17, 1), (2, 17, 1))
        for row in [(1, 0, 0), (0, 0, 1), (10, 0, 1), (1, 1, 2)]:
            with self.assertRaises(ValueError):
                guard(*row)
