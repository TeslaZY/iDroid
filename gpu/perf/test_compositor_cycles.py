# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import compositor_cycles as cc


def event(k, *values):
    return SimpleNamespace(k=k, v=values, tid=101)


class Cycles(unittest.TestCase):
    def test_clips_and_sums(self):
        parts = cc.idle_parts([(4, 8), (18, 30)], 5, [0, 7, 8, 10, 20, 40], 25)
        self.assertEqual(parts, (0, 0, 0, 2, 8, 0, 0))
        self.assertEqual(sum(parts), 10)

    def test_next_encoding_can_overlap_writer(self):
        last = dict(begin_raw=4, encode=2, take_raw=7, take_to_stage=1)
        nxt = dict(begin_raw=9, encode=2, take_raw=12, take_to_stage=1)
        row = cc.cycle_parts([(1, 5), (8, 10)], [(2, 6), (9, 12)], 0, 1, 4, 10, 15, last, nxt)
        self.assertEqual(row[:4], (14, 6, 8, 3))
        self.assertEqual(row[4:], (0, 0, 1, 2, 0, 0, 1, 2, 2))

    def test_no_reclassification_of_hidden_work(self):
        row = dict(begin_raw=5, encode=1, take_raw=6, take_to_stage=1)
        result = cc.cycle_parts([(1, 20)], [], 0, 1, 1, 10, 20, row, row)
        self.assertEqual(result, (19, 19) + (0,)*11)

    def test_reordered(self):
        with self.assertRaises(ValueError):
            cc.idle_parts([], 2, [4, 3], 5)

    def test_outside_edges_are_not_cpu(self):
        self.assertEqual(cc.task_runs([(1, False, 5), (5, True, 2), (7, False, 2),
                                       (10, True, 3)]), [(5, 7)])
        for edges in [[(1, True, 0), (3, True, 0)], [(1, True, 1), (3, False, 0)]]:
            with self.assertRaises(ValueError):
                cc.task_runs(edges)

    def test_client_wake_order(self):
        events = [(3, 'ask'), (5, 'notice'), (8, 'reply')]
        self.assertEqual(cc.reply_bounds(events, 1, 4, 9), (2, 5, 8))
        self.assertIsNone(cc.reply_bounds(events, 1, 6, 9))
        self.assertIsNone(cc.reply_bounds(events + [(9, 'reply')], 1, 4, 10))
        self.assertIsNone(cc.reply_bounds(events[1:], 1, 4, 9))

    def test_bounds(self):
        cpu = [(0, 10), (15, 23), (27, 36)]
        prev, cur = (2, 1, 4, 8), (5, 20, 28, 32)
        row = cc.counters(cpu, prev, cur, 10)
        self.assertEqual((row['host_upper'], row['cpu_lower'], row['cpu_before']), (12, 11, 7))
        self.assertTrue(row['eligible'])
        self.assertFalse(cc.counters(cpu, prev, cur, 7)['eligible'])
        self.assertIsNone(cc.counters(cpu, prev, (8, 20, 28, 32), 10))
        self.assertIsNone(cc.counters(cpu[1:], prev, cur, 10))

    def test_cb_identity_and_sequence(self):
        host, guest, rows = [], [], []
        for i in (1, 2, 3):
            rows.append(dict(seq=i, queue=5, begin_raw=100*i))
            host.append(event(30, 5, i, 1, i*100))
            guest.extend([event(40, 5, i*100, i+10), event(42, 5, i, i+10),
                          event(43, i+10, 1, i, 0, 0, 0, i*100+1, i*100+2)])
        rows[0]['swap'], rows[2]['swap'] = 10, 15
        with patch.object(cc, 'analyze', return_value=(rows, {})):
            self.assertEqual(len(cc.batches(host, guest)[0]), 2)
            self.assertFalse(cc.batches(host, guest[:-1]))
            self.assertFalse(cc.batches(host, guest + [guest[-2]]))
            rows[1]['seq'] = 7
            self.assertFalse(cc.batches(host, guest))


if __name__ == '__main__':
    unittest.main()
