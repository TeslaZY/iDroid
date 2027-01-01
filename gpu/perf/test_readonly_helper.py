# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from types import SimpleNamespace

from readonly_helper import arms, checked_helper


class ReadOnlyHelper(unittest.TestCase):
    def setUp(self):
        self.row = dict(tag=25, full_preload=False, interrupts=0, preloads=[1], pixels=30720)
        def record(*v):
            return SimpleNamespace(v=(25, *v))
        self.tab = {71: {25: [record(1)]}, 62: {25: [record(1, 0, 1)]},
                    65: {25: [record(1, role, 0, 0, 0, 0, 0) for role in (0, 2, 3)]},
                    64: {25: [record(5)]}}

    def test_proof_is_specific_to_candidate_and_input_roles(self):
        self.assertTrue(checked_helper(self.row, 2, self.tab, False))
        for arm, reject in [(0, False), (2, True)]:
            with self.assertRaises(ValueError):
                checked_helper(self.row, arm, self.tab, reject)
        self.tab[65][25].pop()
        with self.assertRaises(ValueError):
            checked_helper(self.row, 2, self.tab, False)

    def test_no_proof_only_permits_conservative_area(self):
        self.tab[71].clear()
        self.tab[64].clear()
        with self.assertRaises(ValueError):
            checked_helper(self.row, 2, self.tab, False)
        self.row.update(full_preload=True, pixels=3408*2272)
        self.assertFalse(checked_helper(self.row, 2, self.tab, True))

    def test_incomplete_write_trial_cannot_pass(self):
        with self.assertRaises(ValueError):
            arms(['test result: ok. 1 passed; 0 failed'], 'alias')
