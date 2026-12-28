# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from collections import defaultdict

from buffer_detail import (Binding, CHUNK, Event, RECORD, allocation, binding_details,
                           bindings, decode, expansion, use_rows)


def span(start, end, site=10):
    return Binding(1, 9, 4*CHUNK, start, end, site, 42, 0, 71, 0, 0, 0)


def event(kind, *v):
    return Event(kind, 30, 3, v + (0,)*(12-len(v)))


class Detail(unittest.TestCase):
    def test_two_stage_numbering_schemes(self):
        s = span(0, 1)._replace(extra=(1 << 40) | (28 << 20) | 38,
                               stage=(1 << 52) | (1 << 47) | (1 << 32) | 4)
        r = binding_details(s)
        self.assertEqual((r["stage"], r["slot"], r["fmt"], r["width"], r["height"]),
                         ("fragment", 4, 1, 28, 38))
        r = binding_details(s._replace(source=5, stage=(1 << 32) | 4, extra=96))
        self.assertEqual((r["stage"], r["slot"], r["slot_offset"]), ("vertex", 4, 96))

    def test_full_scan_does_not_imply_unbounded_use(self):
        b = span(0, 1)._replace(size=CHUNK)
        self.assertEqual(expansion(b), "page-rounding")
        self.assertEqual(expansion(b._replace(length=CHUNK)), "bounded-full")
        self.assertEqual(expansion(span(1, 4, 5)), "bounded-union")
        self.assertEqual(expansion(span(1, 4)._replace(flags=1)), "range-overflow")
        self.assertEqual(expansion(span(1, 4, 14)._replace(flags=1)), "unbounded")
        self.assertFalse(expansion(span(4, 4)))

    def test_shadow_and_scan_have_distinct_scopes(self):
        g = defaultdict(list)
        g[20] = [event(20, 21, 917)]
        g[4] = [event(4, 917, 80, 1809)]
        g[22] = [event(22, 21, 1, 9, 4*CHUNK, 5, 0, CHUNK, 0, 0, 1)]
        g[23] = [event(23, *span(0, 1)._replace(extra=(1 << 40) | (28 << 20) | 38))]
        g[24] = [event(24, 1, 9, CHUNK)]
        g[25] = [event(25, 1, 9, 0, 0, 0, 0, CHUNK, 0, 1)]
        g[16] = [event(16, 917, 200, 8192, 42, 501, 28, 38, 1, 0, 64)]
        g[15] = [event(15, 917, 6, 200, 1, 8192)]
        row, = use_rows(g)
        self.assertEqual((row["seq"], row["cb"], row["shadow"], row["parent"]),
                         (1809, 917, 200, 501))
        self.assertEqual((row["scan"], row["shadow_size"]), (4096, 8192))
        g[16].append(event(16, 917, 202, 8192, 42, 502, 28, 38, 1))
        row, = use_rows(g)
        self.assertEqual(row["shadow"], "")
        g[23] = [event(23, *span(0, 4))]
        row, = use_rows(g)
        self.assertEqual((row["site"], row["scan"]), ("", CHUNK))

    def test_not_charged_twice(self):
        a, b, c = span(0, 1), span(1, 1), span(1, 4, 5)
        self.assertEqual(allocation([a, b, c], 4*CHUNK, 4*CHUNK), [(a, CHUNK), (c, 3*CHUNK)])

    def test_partial_scan_is_unknown(self):
        self.assertEqual(allocation([span(0, 4)], 4*CHUNK, CHUNK), [])
        self.assertEqual(allocation([span(1, 4)], 4*CHUNK, 4*CHUNK), [])
        self.assertEqual(allocation([span(0, 2), span(1, 3)], 4*CHUNK, 3*CHUNK), [])

    def test_stopped_window(self):
        good = RECORD.pack(117, 22, 10, 20, *([0]*12))
        self.assertEqual(decode(good, 116, 1)[22][0].time, 10)
        for buf, first in [(good[:-1], 116), (good, 0), (good, 524160), (bytes(128), 116)]:
            with self.assertRaises(ValueError):
                decode(buf, first, 1)

    def test_scan_shape(self):
        g = defaultdict(list)
        g[23] = [event(23, *span(0, 1)), event(23, *span(1, 4, 5))]
        g[22] = [event(22, 21, 1, 9, 4*CHUNK, 5, 11, 4*CHUNK, 0, 0, 4)]
        g[24] = [event(24, 1, 9, 4*CHUNK, 11, 2, 2, 1, 0, 4099, 2, 0, 11)]
        g[25] = [event(25, 1, 9, 2, 0, 0, 0, 4*CHUNK, 11, 455)]
        counters = {16: 11, 17: 4*CHUNK, 32: 4*CHUNK, 33: 11}
        totals, sources, _, _ = bindings(g, counters)
        self.assertEqual(totals["expanded_by_buffer-slot"], 3*CHUNK)
        self.assertEqual(sources["texture-span"], CHUNK)
        g[24] *= 2
        with self.assertRaises(ValueError):
            bindings(g, counters)
        g[24] = [event(24, 1, 9, 4*CHUNK, 11, 2, 2, 2, 0, 4099, 2, 0, 11)]
        with self.assertRaises(ValueError):
            bindings(g, counters)


if __name__ == "__main__":
    unittest.main()
