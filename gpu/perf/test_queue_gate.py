# SPDX-License-Identifier: GPL-3.0-or-later
from collections import Counter
import unittest

from completion_passes import Part
from queue_gate import (CACHE, DEEP, ROW, begin_spans, cache_counts, cache_spans,
                        gate_rows, samples, spans)


def record(post=55):
    return ROW.pack(4, 6, post, *range(100, 270, 10), 0, 1, 2, 3, 80, 1, 0, 0)


class Clock:
    @staticmethod
    def offset(t):
        return 51 if t == 140 else None


class QueueGateTest(unittest.TestCase):
    def test_source_walk_counters_have_different_scopes(self):
        row = [*ROW.unpack(record()), *([0] * 68)]
        row[80:90] = [1, 0, 0, 18022400, 2, 0, 0, 0, 1, 2]
        self.assertNotIn('fault_probe', cache_counts(row))
        row[90:] = [1, 0, 0, 0, 4401, 0]
        self.assertEqual(cache_counts(row)['fault_probe'], 'control')
        row[90:] = [2, 900000, 4400, 4381, 19, 0]
        counts = cache_counts(row)
        self.assertEqual(counts['fault_probe'], 'source')
        self.assertEqual(counts['walk_thread_minor'], 4381)
        self.assertEqual(counts['copy_process_minor'], 19)
        row[90] = 3
        self.assertEqual(cache_counts(row)['pages_populated'], 4400)
        self.assertNotIn('touches', cache_counts(row))
        for index in (80, 90, 95):
            bad = row.copy()
            bad[index] += 1
            self.assertEqual(cache_counts(bad)['fault_probe'], 'excluded')

    def test_read_source_and_bytes_are_not_message_size_or_duration(self):
        row = [*ROW.unpack(record()), *([0] * 68)]
        row[80:90] = [1, 0, 0, 18022400, 2, 0, 0, 0, 1, 2]
        data = cache_counts(gate_rows(CACHE.pack(*row), cache=True)[4, 6, 55])
        self.assertEqual(data['page_reads'], 1)
        self.assertEqual(data['read_bytes'], 18022400)
        self.assertEqual(data['read_spans'], 2)
        self.assertNotIn('read_bytes', cache_spans(row))
        row[85:88] = [1, 4, 1]
        self.assertEqual(cache_counts(row)['page_reads'], 0)
        self.assertEqual(cache_counts(row)['carried_workers_sum'], 4)
        for bad in (row[:-1], row + [0], row[:85] + [2] + row[86:],
                    row[:84] + [0] + row[85:], row[:87] + [2] + row[88:]):
            with self.assertRaises(ValueError):
                cache_counts(bad)

    def test_cache_partition_keeps_nested_work_separate(self):
        row = list(ROW.unpack(record()))
        row.extend([191]*28 + [199]*2 + [0]*6 + list(range(192, 198)) + [0]*26)
        row[78] = 1
        cache = gate_rows(CACHE.pack(*row), cache=True)[4, 6, 55]
        times = cache_spans(cache)
        self.assertEqual(begin_spans(cache)['cache_uses'], 8)
        self.assertEqual(times['drop_state'], 1)
        self.assertEqual(times['read_copy'], 1)
        self.assertEqual(times['return_cache'], 2)
        row[65] = 198
        with self.assertRaises(ValueError):
            gate_rows(CACHE.pack(*row), cache=True)

    def test_optional_cache_path_is_not_zero_time(self):
        row = list(ROW.unpack(record()))
        row.extend([191] * 15 + [0] * 13 + [198, 199] + [0] * 6)
        deep = gate_rows(DEEP.pack(*row), deep=True)[4, 6, 55]
        times = begin_spans(deep)
        self.assertNotIn('cache_uses', times)
        self.assertNotIn('cache_lock', times)
        self.assertEqual(times['surface_order'], 1)
        self.assertEqual(times['prepared'], 1)
        self.assertEqual(times['pending_and_turn'], 1)
        row[46] = 205
        with self.assertRaises(ValueError):
            gate_rows(DEEP.pack(*row), deep=True)

    def test_complete_begin_partition(self):
        row = list(ROW.unpack(record()))
        row.extend([190+i//3 for i in range(30)] + [0] * 6)
        deep = gate_rows(DEEP.pack(*row), deep=True)[4, 6, 55]
        self.assertEqual(sum(begin_spans(deep).values()), row[13]-row[12])
        with self.assertRaises(ValueError):
            begin_spans(ROW.unpack(record()))

    def test_clock_conversion_and_signed_intervals(self):
        row = gate_rows(record())[4, 6, 55]
        values = spans(row, 51, 192)
        self.assertEqual(values['post_to_take'], 4)
        self.assertEqual(values['dependencies'], 10)
        self.assertEqual(values['finish_to_record'], -38)
        self.assertEqual(values.pop('post_to_record'), 86)
        self.assertEqual(sum(values.values()), 86)

    def test_no_pair_by_sequence_alone_or_duplicate_fallback(self):
        p = Part(300, 5, 310, (((64, 64), 4),), cpu_times=(180, 260, 270))
        mapping = {1: (4, 6), 0: (4, 6)}, {(4, 6): 140}
        parts = [p, Part(320, 5, 330, p.passes, cpu_times=(210, 270, 281))]
        guest = {(4, 6): (22, 33, 55)}
        for raw in [record(54), record()*2, record()*2+record(54)]:
            counts = Counter()
            self.assertFalse(list(samples(parts, mapping, guest, Clock(), gate_rows(raw), 0, 350, counts)))
            self.assertEqual(counts['unmatched_gate'], 1)
        data = gate_rows(record(54)+record(55))
        row, = samples(parts, mapping, guest, Clock(), data, 0, 350, Counter())
        self.assertEqual(row[3]['post_to_record'], 74)
        self.assertFalse(list(samples(parts, mapping, guest, Clock(), data, 315, 350, Counter())))

    def test_missing_calibration(self):
        p = Part(300, 5, 310, (((64, 64), 4),), cpu_times=(180, 260, 270))
        counts = Counter()
        self.assertFalse(list(samples([p], ({0: (4, 6)}, {(4, 6): 130}),
                                      {(4, 6): (22, 33, 55)}, Clock(), gate_rows(record()),
                                      0, 350, counts)))
        self.assertEqual(counts['missing_clock'], 1)

    def test_reject_incomplete_or_reversed_time(self):
        for raw in (b'', record()[:-1]):
            with self.assertRaises(ValueError):
                gate_rows(raw)
        for field, value in ((2, 0), (6, 9999), (21, 2), (22, 9), (27, 1)):
            row = list(ROW.unpack(record()))
            row[field] = value
            with self.assertRaises(ValueError):
                gate_rows(ROW.pack(*row))
