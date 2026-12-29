# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from compositor_gpu import merged
from compositor_phase import model


class CompositorPhaseTest(unittest.TestCase):
    def test_next_pulse_from_prior_anchor(self):
        # Use a clock with a 10 ms beat to keep integers exact.
        ms = 1_000_000
        training = [(4*ms, 8*ms, 1*ms), (9*ms, 18*ms, 1*ms)]
        phase, error = model(training, 2, 100)
        self.assertAlmostEqual(phase, -3)
        self.assertAlmostEqual(error((10*ms, 18*ms, ms)), 0)
        # A whole missed period is an error, not a phase match.
        self.assertAlmostEqual(error((10*ms, 28*ms, ms)), 10)
        with self.assertRaises(ValueError):
            error((10*ms, 18*ms, 11*ms))

    def test_merged_does_not_bill_holes_or_exceed_last_end(self):
        self.assertEqual(merged([(30, 45), (10, 20)]), (10, 35))
        self.assertEqual(merged([(10, 20), (18, 25)]), (10, 25))
        for invalid in ([], [(0, 5)], [(2, 1)], [(5, 5)]):
            with self.assertRaises(ValueError):
                merged(invalid)
