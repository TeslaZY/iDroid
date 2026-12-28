# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from command_stages import Event, clock_bounds, fixed_rate, page_sequence, resources, split_wait, stages
from stall_windows import MS


def event(k, t, *v, tid=42):
    return Event(k, t*MS, 80, tid, (*v, *(0 for _ in range(11-len(v)))))


def batch():
    # Two buffers, wait on the second one, finish the frame in a third.
    trace = [event(44, 0, 22, 0, 0, 1), event(44, 50, 22, 0, 0, 0)]
    for obj, start in ((1, 3), (2, 10), (3, 35)):
        trace.extend([event(40, start, 100, 0, obj, 64),
                      event(46, start, obj, 2, 9, 0, 55, 3408, 2272, 80),
                      event(47, start, obj, 9, 0, 1, 1, 0),
                      event(51, start+1, obj),
                      event(42, start+2, 100, 90+obj, obj),
                      event(44, start+3, 3, obj, 0, 0),
                      event(44, start+4, 3, obj, 0, 1)])
    trace.extend([event(44, 15, 1, 2, 0, 0),
                  event(43, 21, 1, 1, 91, 0, 0, 0, 10*MS, 20*MS, tid=55),
                  event(43, 29, 2, 1, 92, 0, 0, 0, 22*MS, 28*MS, tid=55),
                  event(43, 30, 2, 3, 92, 0, 0, tid=55),
                  event(44, 31, 1, 2, 0, 1)])
    return sorted(trace, key=lambda e: e.time)


def analyze(events):
    return stages(events, 0, [MS, 44*MS], 42, [], [], [], (3408, 2272), [])


class CommandStagesTest(unittest.TestCase):
    def test_exclusive_budget(self):
        rows, skipped = analyze(batch())
        row, = rows
        self.assertFalse(skipped)
        self.assertEqual([row[k] for k in ('prep', 'wait', 'resume')], [14, 16, 13])
        self.assertEqual(row['cycle_pages'], 1)
        self.assertEqual(row['gpu1'], 10)
        self.assertEqual(row['first'], 5)
        self.assertEqual(sum(row[k] for k in
                             ('before', 'first', 'between', 'second', 'residual', 'delivery')), 16)

    def test_ambiguous_swap_wake(self):
        trace = [e for e in batch() if e.kind != 42 or e.v[2] == 1]
        rows, skipped = analyze(trace)
        self.assertEqual(rows, [])
        self.assertEqual(skipped[1], 1)

    def test_wrong_queue_or_receipt(self):
        for marker in (42, 43):
            events = batch()
            i = next(i for i, e in enumerate(events) if e.kind == marker)
            e = events[i]
            v = list(e.v)
            v[0 if marker == 42 else 2] += 1
            events[i] = e._replace(v=tuple(v))
            with self.assertRaises(ValueError):
                analyze(events)

    def test_no_double_count(self):
        with self.assertRaises(ValueError):
            split_wait(12, 40, (10, 20), (18, 28), 34)
        with self.assertRaises(ValueError):
            split_wait(12, 40, (10, 20), (21, 28), 27)

    def test_rate_boundaries(self):
        rates = [(5, 100), (9, 100), (11, 200)]
        self.assertIsNone(fixed_rate(rates, 3, 9))
        self.assertEqual(fixed_rate(rates, 5, 11), 100)
        self.assertIsNone(fixed_rate(rates, 6, 12))

    def test_clock_uses_tid_not_process_id(self):
        events = [event(43, 2, 8, 1, 7, 0, 0, 0, MS, 2*MS)]
        edges = [(2*MS-5, False, 0, 42), (2*MS+5, False, 42, 0)]
        self.assertEqual(clock_bounds(events, edges, 0), (-1005, 1005))
        with self.assertRaises(ValueError):
            clock_bounds(events, [], 0)

    def test_repeated_target_is_not_an_extra_page(self):
        tags = [event(46, 1, 99, 3, 9, 0, 55, 3408, 2272, 80),
                event(47, 2, 99, 9, 0, 1, 1, 0),
                event(47, 3, 99, 9, 0, 1, 1, 0),
                event(47, 4, 99, 9, 0, 1, 1, 1)]
        self.assertEqual(resources(tags, (3408, 2272))[:5], (2, 2, 1, {9}, {9}))

        meta = resources(tags, (3408, 2272))[-1]
        self.assertEqual(page_sequence(tags, meta, (3408, 2272)), ({9}, 'BLL'))

    def test_no_attachment_data(self):
        with self.assertRaises(ValueError):
            analyze([e for e in batch() if e.kind != 47])
