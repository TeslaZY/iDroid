# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buffer_detail import Event
from preload_audit import bounded_tail, last_commit, prefix_reason, tail_clocks


class PreloadAudit(unittest.TestCase):
    def setUp(self):
        self.first = dict(tag=10, part=1, chunk=0, cb=77)
        self.full = (0, 0, 640, 480)
        self.row = dict(tag=11, part=2, chunk=1, cb=77, reach=self.full,
                        draws=[(11, 4103, self.full), (16, 4104, (625, 0, 15, 480))])
        self.index = dict(byte=0, block_offset=4096, width=2, indices=6, length=512, copy=8)
        self.lookup = Event(65, 60, 1, ())
        self.begins = {10: [Event(50, 25, 1, ())], 11: [Event(50, 65, 1, ())]}
        self.commit = Event(27, 55, 1, (1, 77, 45))
        self.use = Event(22, 40, 1, (1, 9, 8, 0, 0, 0, 0, 0, 0))
        self.bind = Event(23, 38, 1, (9, 8, 0, 0, 0, 0, 0, 4096, 12))

    def reason(self):
        return prefix_reason(self.row, self.index, self.lookup, [self.first, self.row],
                             (self.begins, {1: [self.commit]}, {1: [self.use]}, {9: [self.bind]}))

    def test_later_small_instanced_draw_does_not_imply_full_coverage(self):
        self.assertEqual(self.reason(), "prefix-candidate")
        for op, box in [(4104, self.full), (4104, None), (4104, (639, 0, 2, 1)),
                        (4104, (0, 0, 0, 1)), (4109, (0, 0, 1, 1))]:
            self.row["draws"][-1] = (16, op, box)
            self.assertFalse(bounded_tail(self.row))

    def test_owner_must_have_returned_before_lookup(self):
        self.commit = self.commit._replace(time=60)
        self.assertEqual(self.reason(), "prefix-pending")
        self.lookup = self.lookup._replace(tid=2)
        self.assertEqual(self.reason(), "helper")

    def test_reject_fold_or_missing_commit(self):
        self.commit = self.commit._replace(v=(1, 78, 45))
        self.assertEqual(self.reason(), "unknown-commit")
        self.row["part"] = 1
        self.assertEqual(self.reason(), "folded")

    def test_require_read_only_evidence_for_whole_index_span(self):
        self.index["byte"] = 2
        self.assertEqual(self.reason(), "unknown-range")
        self.index["byte"] = 0
        self.use = self.use._replace(v=self.use.v[:-2] + (1, 0))
        self.assertEqual(self.reason(), "writer-or-alias")

    def test_compare_only_complete_physical_submissions(self):
        posts = [Event(20, 10, 2, (1, 77)), Event(20, 20, 2, (2, 77))]
        last = Event(27, 90, 2, (2, 77, 70))
        self.assertEqual(last_commit(posts, [last, self.commit]), (70, 90))
        for bad in ([last], [last, last], [last, self.commit._replace(v=(1, 88, 30))],
                    [self.commit, last._replace(time=40)]):
            self.assertIsNone(last_commit(posts, bad))

    def test_final_copy_must_belong_to_the_last_ticket_and_precede_rt(self):
        posts = [Event(20, 10, 2, (1, 77)), Event(20, 20, 2, (2, 77))]
        last = Event(27, 90, 2, (2, 77, 70))
        copy = Event(26, 63, 2, (2, 77, 58))
        def lookup(e):
            return tail_clocks(posts, {e.v[0]: [e]}, [last, self.commit], [14, 5])
        self.assertEqual(lookup(copy), ([5, 14], 20, 58, 63, 70, 90))
        self.assertIsNone(lookup(copy._replace(v=(1, 77, 58))))
        self.assertIsNone(lookup(copy._replace(v=(2, 78, 58))))
        self.assertIsNone(lookup(copy._replace(time=75)))
