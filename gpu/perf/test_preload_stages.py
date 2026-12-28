# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from preload_stages import stages, three_indexed


class PreloadStages(unittest.TestCase):
    def setUp(self):
        full = (0, 0, 3408, 2272)
        self.row = dict(tag=11, gpu_ns=340, interrupts=0, preloads=[full], aligned=full,
                        full_preload=True, reach=full, full_consumers=[(0, 1, 4103)],
                        draws=[(1, 4103, full), (3, 4103, (4, 7, 50, 50)),
                               (6, 4103, (99, 61, 18, 6))])

    def test_retain_unsplit_control(self):
        self.assertEqual(stages(self.row, None, 0), (340,))
        outer = (11, 1, 1, 2, 1, 0, 185, 155)
        self.assertEqual(stages(self.row, outer, 1), (340, 0, 185, 155))
        with self.assertRaises(ValueError):
            stages(self.row, outer, 0)

    def test_coincident_points_must_remain_visible(self):
        for mode in (2, 3):
            self.assertEqual(stages(self.row, (11, mode, 1, 4, 1, 0, 151, 115, 0, 74), mode),
                             (340, 0, 151, 115, 0, 74))

    def test_check_total_retirement_route_and_point_count(self):
        good = [11, 1, 1, 2, 1, 0, 110, 230]
        for position, value in [(0, 10), (1, 3), (2, 8), (3, 0), (4, 0), (6, 91), (7, -1)]:
            bad = good.copy()
            bad[position] = value
            with self.assertRaises(ValueError):
                stages(self.row, bad, 1)
        for field, value in [('interrupts', 1), ('gpu_ns', None), ('preloads', []),
                             ('full_preload', False), ('aligned', (1, 2, 3, 4))]:
            with self.assertRaises(ValueError):
                stages(dict(self.row, **{field: value}), good, 1)

    def test_count_only_the_observed_pattern(self):
        self.assertTrue(three_indexed(self.row))
        self.assertFalse(three_indexed(dict(self.row, draws=self.row['draws'][:-1])))
        self.assertFalse(three_indexed(dict(self.row, full_consumers=[])))
        self.assertFalse(three_indexed(dict(self.row, draws=list(reversed(self.row['draws'])))))
