# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from collections import defaultdict

from buffer_detail import Event
from owner_pipeline import pairs, evidence, report, wait_sites


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.ab = ["FLOW 0 102 0 10 13 40 50 0 0 0 0", "FLOW 0 105 2 12 25 45 49 1 1 1 8"]
        self.ba = ["FLOW 1 108 2 11 30 35 47 0 1 0 0", "FLOW 1 111 0 9 31 37 43 0 0 1 3"]
        self.passed = ["test result: ok. 1 passed; 0 failed"]
        self.runs = self.ab + self.ba + self.passed

    def test_reversed_order_preserves_each_pair(self):
        result = pairs(self.runs, 0)
        self.assertEqual([[t.cb for t in row] for row in result], [[102, 105], [111, 108]])
        self.assertEqual(pairs(self.runs, 1), result[1:])
        stats, diff = report(result)
        self.assertEqual([s["slept"] for s in stats], [1, 1])
        self.assertEqual((diff["faster"], diff["wait_added"], diff["wait_removed"]), (1, 1, 1))

    def test_invalid_output_excludes_whole_comparison(self):
        for lines in [self.runs[:-1], self.ab + self.passed, self.runs[1:],
                      self.ab + self.ba[::-1] + self.passed,
                      [line.replace("108", "102") for line in self.runs],
                      [line.replace("50 0 0 0 0", "50 0 0 1 80") for line in self.runs]]:
            with self.assertRaises(ValueError):
                pairs(lines, 1)

    def test_site_counts_require_matching_pending_trial(self):
        rows = pairs(self.runs, 0)
        sites = ["SITE 102 0 0", "SITE 105 1 8", "SITE 108 0 0", "SITE 111 0 0"]
        self.assertIsNone(wait_sites(self.runs, rows))
        self.assertEqual(wait_sites(sites, rows), (1, 1))
        for bad in [sites[1:], sites + sites, sites[:-1] + ["SITE 111 1 3"],
                    [sites[0], "SITE 105 1 12", *sites[2:]]]:
            with self.assertRaises(ValueError):
                wait_sites(bad, rows)

    def fixture(self, merged=False):
        g = defaultdict(list)
        for k in (0, 1):
            tag = k + 7
            part = 11 if merged else 11 + k
            g[53].append(Event(53, 5, 1, (tag, 102, part)))
            g[50].append(Event(50, 4, 1, (tag, k, 0)))
            if not merged or not k:
                g[20].append(Event(20, 10+k, 1, (part, 102)))
                g[21].append(Event(21, 25+k, 1, (part, 102)))
        g[55].append(Event(55, 26, 1, (7, 0, 0, 1, 512, 0, 600, 0, 0, 0, 1)))
        g[57].append(Event(57, 6, 1, (7, 1, 0, (32 << 32) | 16)))
        g[64].append(Event(64, 2, 1, (7,)))
        return g

    def test_accept_explicit_merged_part_but_not_reordered_submissions(self):
        trial = pairs(self.runs, 0)[0][0]
        for merged in (False, True):
            self.assertEqual(evidence(self.fixture(merged), [trial]), [(512, 600, merged)])
        wrong = self.fixture()
        wrong[20][1] = wrong[20][1]._replace(time=9)
        with self.assertRaises(ValueError):
            evidence(wrong, [trial])

    def test_no_claim_from_hint_alone(self):
        trial = pairs(self.runs, 0)[0][0]
        for k in (20, 21, 55, 57, 64):
            g = self.fixture()
            g[k] = []
            with self.assertRaises(ValueError):
                evidence(g, [trial])
