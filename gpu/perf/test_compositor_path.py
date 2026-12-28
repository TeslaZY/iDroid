# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from compositor_path import Pass, between, differences, occupant, page_edges, signature, wake_path


class Composition(unittest.TestCase):
    def test_latest_display_writer(self):
        render = [Pass(8, 1, 1, ()), Pass(4, 2, 1, [(3, 8), (3, 8)]),
                  Pass(8, 1, 1, ()), Pass(8, 1, 1, ()), Pass(2, 1, 1, [(3, 8)])]
        self.assertEqual(page_edges(render, 8), [(0, 1), (3, 4)])

    def test_renamed_objects_and_different_load(self):
        fmt = 0, 64, 64, 80
        meta = dict.fromkeys((4, 5, 6), fmt)
        a = [Pass(4, 2, 1, []), Pass(5, 1, 1, [(3, 4)])]
        b = [Pass(5, 2, 1, []), Pass(6, 1, 1, [(3, 5)])]
        self.assertEqual(signature(a, meta, 8), signature(b, meta, 8))
        b[1] = b[1]._replace(load=2)
        self.assertEqual(differences(([a[0]]+b, meta, 8), (a, meta, 8)), [2])
        a[1] = a[1]._replace(inputs=[(3, 5)])
        self.assertNotEqual(signature(a, meta, 8), signature(b, meta, 8))

    def test_no_link_through_overwritten_attachment(self):
        a = [Pass(2, 2, 1, []), Pass(3, 1, 1, []), Pass(8, 1, 1, [])]
        b = [Pass(2, 2, 1, [(3, 3)]), Pass(6, 1, 1, [(3, 2), (3, 8)])]
        self.assertEqual(between((a, {}, 8), (b, {}, 8)), [(1, 0)])

    def test_thread_ready_vs_running(self):
        roles = {1: "gpu-service", 2: "client"}
        events = [(1, False, 0, 7, 4, 0, "rvg-lane"),
                  (3, True, 1, 2, 1, 0, ""), (8, False, 7, 2, 4, 1, "gpu-client"),
                  (9, True, 2, 3, 4, 0, "")]
        self.assertEqual(wake_path(events, 2, 10, 3, roles), (3, 8, 9, 4, 2))
        self.assertEqual(occupant(events, 3, 8, 4), (7, "rvg-lane"))
        self.assertIsNone(wake_path(events, 4, 10, 3, roles))
        switched = events[:2]+[(6, False, 7, 9, 4, 0, "other")]+events[2:]
        self.assertIsNone(occupant(switched, 3, 8, 4))
        self.assertIsNone(wake_path(events[:-1]+[(9, True, 4, 3, 4, 0, "")], 2, 10, 3, roles))


if __name__ == "__main__":
    unittest.main()
