# SPDX-License-Identifier: GPL-3.0-or-later
"""Queue replay must bind a collision to the worker, not the latest enqueue."""
from collections import defaultdict
import unittest

import swap_pressure as q


def replay(events):
    tagged = defaultdict(dict)
    records = []
    for n, event in enumerate(events, 1):
        tag, swap, *payload = event
        record = (n, n * 10, tag, swap, *(payload + [0] * (3 - len(payload))), 1)
        tagged[tag][swap] = record
        records.append(record)
    return list(q.replay(records, tagged))


class SwapPressure(unittest.TestCase):
    # P is in service. O and N reuse the same page numbers as other swaps.
    prefix = [(q.QUEUE, 10, 9, 4), (q.END, 10, 1), (q.TAKE, 10, 9),
              (q.QUEUE, 17, 39, 5), (q.END, 17, 1), (q.QUEUE, 24, 59, 4)]

    def test_success_with_explicit_pair(self):
        trace = self.prefix + [(q.PAIR, 24, 17, 83), (q.TAKE, 17, 39), (q.END, 24, 1)]
        self.assertEqual(replay(trace), [(10, 17, 24, 70, 90, False)])

    def test_eviction_does_not_advance_worker(self):
        trace = self.prefix + [(q.END, 24, 1, 1), (q.QUEUE, 25, 79, 5),
                               (q.TAKE, 24, 59), (q.END, 25, 1)]
        self.assertEqual(replay(trace), [(10, 17, 24, 60, 70, True), (10, 24, 25, 80, 100, False)])

    def test_no_wait_after_take(self):
        self.assertEqual(replay(self.prefix[:5] + [(q.TAKE, 17, 39), (q.QUEUE, 24, 69, 4),
                                                   (q.END, 24, 1)]), [])

    def test_refuse_ambiguous_sequences(self):
        for tail in ([(q.PAIR, 24, 10, 83), (q.END, 24, 1, 1)],
                     [(q.TAKE, 17, 38), (q.END, 24, 1)],
                     [(q.END, 24, 1)], [(q.QUEUE, 25, 69, 5)],
                     [(q.TAKE, 17, 39), (q.END, 24, 1, 1)]):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                replay(self.prefix + tail)

    def test_capture_ends_at_last_admission(self):
        def row(n, tag, swap, x=0):
            return q.RECORD.pack(n, n * 10, tag, swap, x, 0, 0, 3)
        trace = [bytes(q.RECORD.size), row(1, q.END, 3, 1), row(2, q.TAKE, 3),
                 row(3, q.QUEUE, 4, 29), row(4, q.END, 4, 1),
                 row(5, q.QUEUE, 5, 49), row(6, q.TAKE, 4, 29)]
        tags, stream = q.read_ring(b"".join(trace), [4])
        self.assertEqual(list(q.replay(stream, tags)), [])
        with self.assertRaises(ValueError):
            q.read_ring(b"".join(trace[:4] + [row(5, q.END, 4, 1)] + trace[5:]), [4])

    def test_reported_image_must_be_certain_and_match(self):
        tags = {q.IMAGE: {11: (1, 2, q.IMAGE, 11, 99, 1)}, q.GLASS: {}}
        for seq, expected in [(98, False), (99, True)]:
            tags[q.GLASS][11] = (2, 4, q.GLASS, 11, seq, 3)
            self.assertEqual(q.confirmed(tags, 11), expected)
        tags[q.IMAGE][11] = (1, 2, q.IMAGE, 11, 99, 0)
        self.assertFalse(q.confirmed(tags, 11))

    def test_host_timeout_and_exclusive_writer(self):
        text = ("frame: op=present surface=4 swap_ns=23 wait=0:0 release=0:0 "
                "seq=40 state=pending result=0 ns=31,32,33,34,40,41,42\n"
                "PGATE check id=40 t=34 ready=true fill=None signal=None "
                "writers=[(7, 8, false, true, false)]\n"
                "PGATE finished q=7 seq=7 gpu=(18, 29) t=37\n")
        notified, checks, spans = q.read_host(text)
        self.assertEqual(notified[40, 23, 4], (40, "pending"))
        self.assertEqual(spans[7], [(7, 18, 29)])
        self.assertTrue(q.single_writer(checks[40], 7, 8))
        self.assertFalse(q.single_writer(checks[40], 8, 7))
        for altered in (text.replace("fill=None", "fill=Some(true)"),
                        text.replace(")]", "), (7, 9, true, true, false)]")):
            self.assertFalse(q.single_writer(q.read_host(altered)[1][40], 7, 8))

    def test_gpu_spans_are_clipped_and_not_summed_twice(self):
        self.assertEqual(q.covered([(24, 42), (1, 13), (12, 20), (15, 16)], 10, 30), 16)
        self.assertEqual(q.covered([(1, 12), (40, 50)], 20, 30), 0)


if __name__ == "__main__":
    unittest.main()
