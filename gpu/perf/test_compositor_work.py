# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from compositor_work import counters
from science_groups import chains, stable_frequency


class CompositorWorkTest(unittest.TestCase):
    def test_use_only_on_cpu_portions(self):
        self.assertEqual(list(counters([3, 9, 15, 24], [(1, 5), (11, 17), (20, 27)])),
                         [(3, 0), (9, 2), (15, 6), (24, 12)])

    def test_invalid_timeline_is_not_reordered(self):
        for points, runs in [
            ([0, 2], [(1, 3)]), ([1, 4], [(1, 3)]),
            ([2, 1], [(1, 3)]), ([1, 1], [(1, 3)]),
            ([1, 4], [(1, 3), (2, 4)]), ([1, 4], [(1, 1), (2, 4)]),
        ]:
            with self.assertRaises(ValueError):
                list(counters(points, runs))

    def test_frequency_requires_an_unbroken_observed_clock(self):
        events = [(10, 100), (14, 120), (18, 100)]
        self.assertIsNone(stable_frequency(events, 9, 13))
        self.assertIsNone(stable_frequency(events, 10, 14))
        self.assertIsNone(stable_frequency(events, 10, 20))
        self.assertEqual(stable_frequency(events, 14, 17), 120)

    def test_identify_only_the_full_pattern(self):
        screen = (0, 0, 3408, 2272)
        rows = []
        for w, h in [(138, 94), (136, 92)] * 2:
            rows.extend(dict(reach=(0, 0, x, y)) for x, y in [
                (156, 128), (156, 128), (138, 94), (156, 128)])
            rows.append(dict(reach=screen, load=1, store=1, samples=1, interrupts=0,
                             target=7, preloads=[screen],
                             draws=[(11, 4103, screen), (18, 4103, (4, 5, 6, 7)),
                                    (25, 4103, (6, 7, w, h))]))
        self.assertEqual(chains(rows), [4, 9, 14, 19])
        self.assertFalse(chains(rows[:-1]))
        for change in [dict(target=8), dict(store=0), dict(samples=4),
                       dict(draws=[]), dict(interrupts=1), dict(preloads=[])]:
            self.assertFalse(chains(rows[:-1] + [dict(rows[-1], **change)]))


if __name__ == "__main__":
    unittest.main()
