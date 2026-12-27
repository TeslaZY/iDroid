# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from canvas_delivery import coverage, report


def trace(ctx, start, size, image, source=''):
    return (f'm2v-passes start={start} ns=300000 truncated=false recording=1 commit=2 '
            f'scheduled=100 retiring={start+400000} cb={ctx:x}0000000002 '
            f'R{size}:{size}+0+0/0#1:{image},BGRA8Unorm,Private,Load+Store>0+0'
            f';0,0,8,8,1/1/false/false/false/false{source}@0=100')


def read(rows):
    return report(rows, 23, 1, '8x8', '2x2')


class CanvasDelivery(unittest.TestCase):
    def test_clip_and_union_per_wait(self):
        self.assertEqual(coverage(20, 40, [(28, 31), (18, 28), (23, 25), (37, 70)]), 14)
        self.assertEqual(coverage(20, 40, [(0, 20), (40, 44)]), 0)

    def setUp(self):
        self.canvas = trace(23, 5000100, '8x8', '70.4.1')
        self.tile = trace(23, 6000000, '2x2', '80.1.1', ',2:8x8:70.4.1')
        self.consumer = trace(1, 7000000, '10x10', '1.1.1', ',9:2x2:80.1.1')

    def test_repeated_read_and_logging_out_of_order(self):
        second = self.consumer.replace('7000000', '7000010')
        row = read([self.consumer, self.tile, self.canvas, second])
        self.assertEqual(row['linked_refs'], 2)
        self.assertEqual(row['linked_canvases'], 1)
        self.assertEqual(row['wait_p95_ms'], 5)
        self.assertEqual(row['command_p95_ms'], 0.3)

    def test_matching_size_is_not_a_link(self):
        for broken in (self.tile.replace('70.4.1', '70.5.1'), self.tile.replace('80.1.1', '80.1.2'),
                       self.tile.replace('false recording', 'true recording'),
                       self.tile.replace('6000000', '3000000'), self.tile.replace('@0=', '@1=')):
            self.assertEqual(read([self.canvas, broken, self.consumer])['linked_refs'], 0)

    def test_ambiguous_or_missing_writes(self):
        for rows in ([self.tile, self.tile, self.canvas], [self.tile],
                     [self.canvas, self.canvas, self.tile]):
            self.assertEqual(read([*rows, self.consumer])['linked_refs'], 0)
        self.assertIsNone(read([])['wait_p95_ms'])
