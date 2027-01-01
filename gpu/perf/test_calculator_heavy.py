# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from calculator_heavy import shaped


class MixedScissorsTest(unittest.TestCase):
    def test_explicit_mixed_scissors_keep_two_origin_draws(self):
        full = (0, 0, 3408, 2272)
        local = (150, 200, 100, 120)
        render = dict(load=1, store=1, colors=1, fallback=None, resolving=False,
                      sets=[(1, 4101, [full]), (4, 4101, [local])],
                      draws=[(2, 4103, full), (3, 4103, full), (5, 4103, local)])
        self.assertTrue(shaped(render))
        for changes in (dict(load=2), dict(colors=2), dict(resolving=True),
                        dict(draws=render['draws'][1:]),
                        dict(sets=[(1, 4100, [full])]),
                        dict(draws=[(2, 4103, 'default'), *render['draws']])):
            self.assertFalse(shaped({**render, **changes}))
