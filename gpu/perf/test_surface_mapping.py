# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import patch

from buffer_detail import Event
from surface_mapping import downloads, early_proofs, observed


class SurfaceMapping(unittest.TestCase):
    def setUp(self):
        self.g = defaultdict(list)
        self.g[49] = [Event(49, 10, 1, (cb, 3, cb)) for cb in (9, 10)]
        self.g[40] = [Event(40, 10, 1, (3, cb, 800, 1, 1, 0, 0, 1, 16, 0))
                      for cb in (9, 10)]
        self.g[19] = [Event(19, 10, 1, (10, 15, 27))]
        self.g[9] = [Event(9, 10, 1, (10, 15, 0, 0, 0, 0, 0, 27))]
        self.g[68] = [Event(68, 10, 1, (cb, 1, 1, 0, 0, 0, 0, 0)) for cb in (9, 10)]
        self.g[53] = [Event(53, 10, 1, (100, 10, 1))]
        self.g[50] = [Event(50, 10, 1, (100, 0, 5))]
        self.g[65] = [Event(65, 10, 1, (100, 1, role, 2, 0, 2, 0, 0, 65552, 4, 65536, 262144))
                      for role in (0, 2, 3)]

    def claims(self):
        with patch("surface_mapping.proof_times", return_value=[{"cb": 10}]):
            return list(early_proofs(self.g, []))

    def test_gates_and_placement(self):
        self.assertEqual(self.claims(), [{"cb": 10}])
        for k, pos, value in ((68, 2, 0), (68, 3, 1), (40, 3, 2), (40, 2, 900),
                              (40, 7, 0), (65, 9, 999), (65, 10, 0), (65, 8, 0)):
            old = self.g[k][0]
            values = list(old.v)
            values[pos] = value
            self.g[k][0] = old._replace(v=tuple(values))
            with self.assertRaises(ValueError, msg=str((k, pos))):
                self.claims()
            self.g[k][0] = old

    def test_repeated_cycle_and_same_surface(self):
        checks = [dict(decision="predecessor", queue=3, first=9)] * 2
        with patch("surface_mapping.submission_audit", return_value=checks):
            result = observed(self.g, [])
            self.assertEqual((result["cycles"], result["refusals"]), (1, 2))
            self.assertEqual(result["reads_output_surface"], 1)
            self.g[40].append(self.g[40][1])
            self.assertEqual(observed(self.g, [])["same_written_block"], 0)

    def test_download_is_separate_and_follows_completion(self):
        trials = [(SimpleNamespace(cb=2, completed=20), SimpleNamespace(cb=4, completed=40))]
        good = ["DOWN 4 47", "DOWN 2 33"]
        self.assertEqual(downloads(good, trials), [(33, 47)])
        for bad in [good * 2, good[:1], ["DOWN 2 10", "DOWN 4 41"]]:
            with self.assertRaises(ValueError):
                downloads(bad, trials)
