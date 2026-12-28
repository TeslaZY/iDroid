# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buffer_detail import Event
from geometry_inputs import attach


class GeometryInputs(unittest.TestCase):
    def setUp(self):
        self.draw = dict(tag=11, draw=1, index_type=0)
        self.event = Event(65, 10, 3, (11, 1, 0, 87, 2, 2, 3, 0, (1 << 16) | 16, 31, 64, 4))

    def test_identifies_origin_and_heap_separately(self):
        item, = attach([self.event], [self.draw])
        self.assertEqual((item["origin"], item["heap"], item["storage"], item["copy_kind"]),
                         (0, 1, 0, 1))
        self.assertEqual((item["legacy"], item["decision"]), ("origin+heap", "accepted"))

    def test_no_inference_from_missing_tickets(self):
        self.assertEqual(list(attach([], [self.draw])), [])
        self.assertEqual(list(attach([self.event], [dict(self.draw, draw=2)])), [])
        with self.assertRaises(ValueError):
            list(attach([self.event], [self.draw, self.draw]))

    def test_reject_bad_width_and_impossible_success(self):
        with self.assertRaises(ValueError):
            list(attach([self.event], [dict(self.draw, index_type=1)]))
        v = self.event.v[:-1] + (3,)
        with self.assertRaises(ValueError):
            list(attach([self.event._replace(v=v)], [self.draw]))

    def test_distinguishes_predecessor_from_existing_base(self):
        for reason, expected in [(12, "base-present"), (20, "later-chunk"), (24, "predecessor"),
                                 (25, "prefix-not-synced"), (26, "unverified-backing"),
                                 (27, "pending-write-or-alias")]:
            v = self.event.v[:7] + (reason,) + self.event.v[8:]
            item, = attach([self.event._replace(v=v)], [self.draw])
            self.assertEqual(item["decision"], expected)
