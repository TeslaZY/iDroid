# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from collections import defaultdict

from buffer_detail import Event
from buffer_timeline import a8_footprint, cycles, shadow_sources, union_duration
from completion_edges import ordered_durations


def trace():
    g = defaultdict(list)

    def add(kind, t, *values):
        g[kind].append(Event(kind, t*1000000, 9, values + (0,)*(12-len(values))))

    for i, t, stop in [(0, 2, 10), (1, 5, 15), (2, 19, 24)]:
        obj, ticket = 100+i, 200+i
        add(1, t, obj, 3)
        add(4, t+1, obj, 3, 700+i)
        add(5, stop+1, obj, 700+i)
        add(6, stop+2, obj)
        add(20, t+1, ticket, obj)
        add(26, t+2, ticket, obj, (t+1)*1000000)
        add(21, stop+1, ticket, obj, 0, 0, (stop-4)*1000000, stop*1000000)
    add(7, 18, 101, 8000000)
    add(30, 21, 81, 0, 1, 0, 1)
    add(31, 21, 81, 3, 702)
    add(32, 21, 81, 0, 1)
    add(33, 22, 81, 3, 702, 0, 1)
    add(34, 24, 81, 0, 1)
    return g


class Timeline(unittest.TestCase):
    def test_guest_strided_ranges_are_not_a_safe_mask(self):
        # Two declared footprints overlap. The middle hole in a different
        # layout must not be hidden by simply taking a bounding box.
        a = (80, 7, 28, 38, 1, 0, 64, 0, 1)
        b = (81, 7, 28, 38, 1, 2048, 64, 0, 1)
        c = (82, 7, 28, 38, 1, 4096, 64, 0, 1)
        self.assertEqual(a8_footprint([a, b], 8192, (0, 4479)), (4480, False))
        self.assertEqual(a8_footprint([a, c], 8192, (2432,)), (4864, True))
        self.assertIsNone(a8_footprint([a, c], 4096, ()))
        self.assertIsNone(a8_footprint([a, c[:7]+(1, 1)], 8192, ()))
        self.assertIsNone(a8_footprint([a, (82, 8)+c[2:]], 8192, ()))

    def test_poster_filtered_or_display_changed(self):
        for k, values in [(30, (81, 0, 2)), (32, (81, 0, 0)), (34, (81, 1, 1)),
                          (33, (81, 3, 703))]:
            g = trace()
            g[k][0] = g[k][0]._replace(v=values+(0,)*(12-len(values)))
            row, = cycles(g, 0, 9, [0, 22000000])
            self.assertNotIn("present_key", row)

    def test_ordinary_time_is_nested_not_additive(self):
        g = trace()
        g[22] = [Event(22, 3900000, 9, (200, 77, 8, 4096, 3400000, 1, 4096, 0, 0, 1, 0, 0))]
        g[24] = [Event(24, 3890000, 9, (77, 8, 4096, 1, 1, 1, 0, 3, 4, 1, 0, 1))]
        g[25] = [Event(25, 3895000, 9, (77, 8, 1, 0, 0, 0, 4096, 1, 480000, 0, 0, 0))]
        row, = cycles(g, 0, 9, [0, 22000000])
        self.assertEqual((row["ordinary_pre"], row["ordinary_wait"], row["copy_pre"]),
                         (0.5, 0, 2))
        self.assertEqual((row["ordinary_delta1"], row["ordinary_unknown_bytes1"]), (1, 4096))
        g[22][0] = g[22][0]._replace(time=4000001)
        with self.assertRaises(ValueError):
            list(cycles(g, 0, 9, [0, 22000000]))

    def test_ranges(self):
        self.assertEqual(union_duration([(1, 8), (3, 9), (11, 15)], 2, 12), 8)
        self.assertEqual(ordered_durations([0, 1000000, 3000000]), [1, 2])
        with self.assertRaises(ValueError):
            ordered_durations([10, 9])

    def test_identity(self):
        g = trace()
        row, = cycles(g, 0, 9, [0, 22000000])
        self.assertEqual((row["first"], row["wait"], row["gpu_wait"]), (700, 10, 6))
        self.assertEqual((row["delivery"], row["resume"], row["copy_wait"]), (1, 1, 0))
        self.assertEqual((row["writer_blocked"], row["signal_blocked"], row["queue_ms"]),
                         (1, 1, 3))
        g[31].clear()
        row, = cycles(g, 0, 9, [0, 22000000])
        self.assertNotIn("present_key", row)

    def test_mismatched_receipt(self):
        g = trace()
        g[5][1] = Event(5, 16000000, 9, (101, 999, 0, 0, 0))
        with self.assertRaises(ValueError):
            list(cycles(g, 0, 9, [0, 22000000]))

    def test_mixed(self):
        g = trace()
        g[15].append(Event(15, 3, 9, (100, 2, 300, 1, 65536, 0, 0, 65536, 0, 0)))
        g[16].append(Event(16, 1, 9, (100, 300, 65536, 80, 7, 28, 38, 1, 0, 64, 0, 1)))
        self.assertEqual(shadow_sources(g)[1, "A8"]["bytes"], 65536)
        g[16].append(Event(16, 2, 9, (100, 300, 65536, 7, 0, 0, 0, 0, 0, 0, 0, 0)))
        self.assertEqual(shadow_sources(g)[1, "mixed"]["bytes"], 65536)
        g[17].append(Event(17, 2, 9, (100, 300, 65536)))
        self.assertEqual(shadow_sources(g)[1, "resident+explicit"]["bytes"], 65536)


if __name__ == "__main__":
    unittest.main()
