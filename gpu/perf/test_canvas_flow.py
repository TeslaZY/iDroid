# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from canvas_flow import intervals
from test_canvas_delivery import trace


class CanvasFlow(unittest.TestCase):
    def setUp(self):
        self.records = [
            trace(22, 1_700_000, '8x8', '50.2.1'),
            trace(22, 40_000_000, '2x2', '60.3.1', ',9:8x8:50.2.1')
            .replace('160000000002', '160000000003')
            .replace('recording=1 commit=2 scheduled=100',
                     'recording=32000000 commit=33000000 scheduled=34000000'),
            trace(1, 50_000_000, '10x10', '70.4.1', ',7:2x2:60.3.1'),
            'gpu-host: flow cb 1 100 producer aa 50 160000000002',
            'gpu-host: flow cb 2 100 producer aa 51 160000000003',
            'gpu-host: flow cb 3 200 reader bb 40 10000000002',
            'gpu-host: flow write 4 aa 51 987',
            'gpu-host: flow op 1000000 14000000 8 4 109 0',
            'gpu-host: flow view 14100000 14200000 8 100 producer 987 5',
            'gpu-host: flow op 15000000 35000000 8 4 101 0',
            'gpu-host: flow op 15000000 35000000 10 4 102 0',
        ]

    def rows(self, records):
        return list(intervals(reversed(records), 22, 1, '8x8', '2x2'))

    def test_clips_spans_and_matches_reordered_records(self):
        row, = self.rows(self.records)
        self.assertEqual(row, dict(queue='aa', canvas=50, tile=51, reader=('bb', 40),
                                   gap_ms=30, read_ms=48, surface_ms=12, alloc_ms=17, free_ms=0))

    def test_ambiguous_tag_and_wrong_queue_are_rejected(self):
        self.assertFalse(self.rows(self.records + [self.records[3]]))
        self.records[6] = self.records[6].replace('aa', 'bb')
        self.assertFalse(self.rows(self.records))

    def test_unknown_surface_or_stale_view_does_not_get_credit(self):
        for view in (self.records[8].replace('987', '777'),
                     self.records[8].replace('14100000 14200000', '20100000 20200000')):
            row, = self.rows(self.records[:8] + [view])
            self.assertEqual(row['surface_ms'], 0)

    def test_thread_reuse_drops_attribution_and_missing_reader_is_ok(self):
        self.records.pop(2)
        row, = self.rows(self.records + ['flow view 20 21 8 200 reader 987 1'])
        self.assertIsNone(row['reader'])
        self.assertIsNone(row['read_ms'])
        self.assertEqual((row['surface_ms'], row['alloc_ms']), (0, 0))
