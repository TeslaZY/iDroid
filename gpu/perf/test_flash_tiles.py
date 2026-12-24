# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

try:
    import numpy as np
except ImportError:
    np = None
else:
    from flash_tiles import Stripe, compare_region, events, stripe_present, tiles


@unittest.skipIf(np is None, "numpy required for video analysis")
class FlashTest(unittest.TestCase):
    def test_two_frame_translucent_stripe(self):
        region = (2, 2, 32, 1, 255, 32)
        single = Stripe(region, drop=12)
        wider = Stripe(region, drop=12, lag=2)
        frame = self.white.copy()
        for value in (200, 200, 188, 188, 200, 200, 200):
            frame[2, 2:34] = value
            single.add(frame)
            wider.add(frame)
        self.assertEqual(single.hits, [False]*5)
        self.assertEqual(wider.hits, [True, True, False])
        self.assertEqual(wider.fixed, ({2}, set()))
        with self.assertRaises(ValueError):
            Stripe(region, lag=2)
        with self.assertRaises(ValueError):
            Stripe(region, drop=12, lag=0)

    def test_stripe_drop_counts_only_middle_frames_at_absolute_coordinates(self):
        stripe = Stripe((10, 4, 6, 8, 95, 8), drop=15)
        flash = self.white.copy()
        flash[4:12, 11] = 94
        other = flash.copy()
        other[4:12, 11] += 15
        for frame in (flash, other, flash, self.white, flash, flash, self.white, flash):
            stripe.add(frame)
        self.assertEqual(stripe.hits, [False, True, False, False, False, False])
        self.assertEqual(stripe.fixed, (set(), {11}))
        self.assertIn("drop=15 evaluated=6", stripe.summary())

    def test_stripe_drop_needs_both_neighbours_and_the_absolute_threshold(self):
        stripe = Stripe((2, 2, 32, 1, 95, 32), drop=15)
        # Reuse a decode buffer. A brightening must not wrap around as a drop.
        frame = self.white.copy()
        for value in (0, 90, 105, 95, 200, 80, 94, 79, 94):
            frame[2, 2:34] = value
            stripe.add(frame)
        self.assertEqual(stripe.hits, [False] * 6 + [True])
        self.assertEqual(stripe.fixed, ({2}, set()))

    def test_fixed_positions_are_absolute_and_skip_frames_without_hits(self):
        stripe = Stripe((10, 4, 6, 8, 20, 8))
        stripe.add(self.white)
        self.assertIsNone(stripe.fixed)
        for x in (11, 15):
            frame = self.white.copy()
            frame[4:12, [x, 12, 14]] = 0
            stripe.add(frame)
            stripe.add(self.white)
        self.assertEqual(stripe.fixed, (set(), {12, 14}))
        self.assertIn("frames=2 transitions=4", stripe.summary())
        self.assertIn("fixed_column_count=2 column_min=12 column_max=14", stripe.summary())

    def test_moving_stripe_has_no_fixed_row(self):
        stripe = Stripe((10, 2, 50, 2, 50, 50))
        for y in (2, 3):
            frame = self.white.copy()
            frame[y, 10:60] = 0
            stripe.add(frame)
        self.assertEqual(stripe.hits, [True, True])
        self.assertEqual(stripe.fixed, (set(), set()))

    def test_thin_lines_can_persist_or_alternate(self):
        frame = self.white.copy()
        frame[3, 10:60] = 49
        frame[4:, 63] = 0
        top = (10, 2, 50, 2, 50, 50)
        side = (61, 4, 4, 9, 1, 9)
        self.assertTrue(stripe_present(frame, top))
        self.assertTrue(stripe_present(frame, side))
        frame[3, 10] = 50
        self.assertFalse(stripe_present(frame, top))
        self.assertFalse(stripe_present(self.white, side))

    def test_invalid_stripe_region_and_thresholds(self):
        for r in [(0, 0, 66, 2, 1, 3), (0, 0, 2, 3, 1, 4), (1, 1, 1, 1, 0, 1)]:
            with self.assertRaises(ValueError):
                stripe_present(self.white, r)

    def test_displaced_flipped_patch_and_last_position(self):
        frame = np.zeros((15, 28), dtype=np.uint8)
        stamp = np.array([[255, 3, 0], [71, 15, 45]], dtype=np.uint8)
        frame[6:8, 5:8] = stamp
        frame[11:13, 19:22] = stamp[::-1]
        results = compare_region(frame, (19, 11, 3, 2), (1, 2, 7, 6))
        self.assertEqual(results["flip_y"], (0, 5, 6, 1))
        self.assertGreater(results["upright"][0], 0)

    def test_disallow_self_match_and_invalid_regions(self):
        for search in [(16, 4, 17, 5), (-1, 0, 4, 5), (0, 0, 2, 3), (64, 4, 4, 4)]:
            with self.assertRaises(ValueError):
                compare_region(self.dark, (15, 4, 4, 4), search)
        with self.assertRaises(ValueError):
            compare_region(self.white, (15, 4, 4, 4), (0, 0, 4, 4))

    def test_residuals_are_signed_and_clipped(self):
        data = np.array([[0, 255, 255, 243]], dtype=np.uint8)
        scores = compare_region(data, (0, 0, 2, 1), (2, 0, 2, 1))
        self.assertEqual(scores["upright"], (26, 2, 0, 0.5))

    def setUp(self):
        self.white = np.full((13, 65), 220, dtype=np.uint8)
        self.dark = self.white.copy()
        self.dark[4:8, 16:64] = 0

    def test_transient_and_partial_edges(self):
        seq = [self.white, self.white, self.dark, self.white]
        self.assertEqual(list(events(seq)), [(3, 3, (16, 4, 64, 8))])
        self.assertFalse(list(events(seq, 4)))

    def test_static_region_and_endpoints(self):
        seq = [self.dark, self.white, self.dark, self.dark, self.white, self.dark]
        self.assertFalse(list(events(seq)))

    def test_threshold_and_size(self):
        self.dark[4, 16:20] = 16
        self.assertTrue(tiles(self.dark)[1, 1])
        self.dark[4, 20] = 16
        self.assertFalse(tiles(self.dark)[1, 1])
        with self.assertRaises(ValueError):
            list(events([self.white, self.dark[:, :16]]))
        with self.assertRaises(ValueError):
            tiles(self.white[:3])
