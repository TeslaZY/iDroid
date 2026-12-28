# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from collections import defaultdict

from buffer_detail import Event as Sample
from command_stages import Event
from commit_inputs import archive, paired
from completion_edges import shadow_envelope


def old(kind, at, *v):
    return Event(kind, at, 80, 9, tuple(v)+(0,)*(11-len(v)))


class CommitInputs(unittest.TestCase):
    def test_surface_check_needs_both_markers_in_the_same_commit(self):
        events = [old(46, 1, 10, 3, 2, 0, 0, 22, 38, 1), old(51, 2, 10),
                  old(44, 3, 13, 10, 34, 0), old(44, 6, 13, 10, 34, 1),
                  old(43, 7, 10, 7), old(42, 8, 4, 19, 10)]
        row, = archive(events, False)
        self.assertEqual((row["surface_checks"], row["surface_ms"], row["checked_surfaces"]),
                         (1, 3e-6, "34"))
        for wrong in (old(44, 6, 13, 11, 34, 1), old(44, 6, 13, 10, 35, 1),
                      old(44, 9, 13, 10, 34, 1), old(44, 6, 13, 10, 34, 0)):
            events[3] = wrong
            with self.assertRaises(ValueError):
                list(archive(events, False))
        del events[2:4]
        row, = archive(events, False)
        self.assertEqual(row["surface_checks"], 0)

    def test_commit_envelope(self):
        begin, flags, post = old(51, 12000, 77), old(43, 20000, 77, 7), old(42, 26000, 3, 4, 77)
        cpu = [(11000, 13500), (18000, 24000)]
        self.assertEqual(shadow_envelope(begin, flags, post, 9, cpu, 0, 100), (.008, .0056))
        for wrong in (old(43, 20000, 78, 7), old(43, 9000, 77, 7), flags._replace(tid=11)):
            with self.assertRaises(ValueError):
                shadow_envelope(begin, wrong, post, 9, cpu, 0, 0)

    def test_older_encoder_marker_is_not_a_commit(self):
        events = [old(46, 1, 99, 3, 4, 0, 0, 28, 38, 1),
                  old(46, 2, 99, 3, 5, 0, 0, 2048, 1536, 80),
                  old(46, 3, 99, 3, 6, 6, 25, 2048, 1536, 80),
                  old(47, 4, 99, 9), old(51, 5, 99), old(43, 8, 99, 7), old(42, 9, 1, 1, 99)]
        s11, = archive(events, False)
        p4, = archive(events, True)
        self.assertEqual(s11["large_bgra"], "2048x1536/0x5/0 2048x1536/0x6/25")
        self.assertEqual((s11["envelope_ms"], p4["envelope_ms"]), (3e-6, 4e-6))

    def test_input_pair_disambiguated_by_surface_and_shadow_ids(self):
        g = defaultdict(list)

        def record(kind, at, *v):
            g[kind].append(Sample(kind, at, 9, v+(0,)*(12-len(v))))

        record(9, 1, 90, 1, 2048, 1536, 80, 300, 0, 0)
        record(9, 2, 90, 2, 2048, 1536, 80, 301, 2, 34)
        record(16, 3, 90, 600, 4096, 1, 300)
        record(13, 8, 90, 6, 34, 2048, 1)
        record(12, 10, 90, 5, 34, 2048)
        record(10, 11, 90, 4)
        record(11, 14, 90, 12)
        record(15, 19, 90, 16, 600, 1, 4096, 1, 20)
        record(15, 20, 91, 16, 600, 1, 4096, 1, 30)
        record(3, 21, 90, 15)
        record(4, 25, 90, 10, 11)
        regular, io = paired(g)
        self.assertEqual((regular["shadow"], regular["merge_ns"], regular["changed"]), (600, 3, 20))
        self.assertEqual((regular["surface_checks"], regular["requested_bytes"]), (0, 0))
        self.assertEqual((io["shadow"], io["surface_ns"], io["requested_bytes"]), ("", 5, 2048))
        g[3][0] = g[3][0]._replace(tid=10)
        with self.assertRaises(ValueError):
            list(paired(g))


if __name__ == "__main__":
    unittest.main()
