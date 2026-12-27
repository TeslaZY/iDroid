# SPDX-License-Identifier: GPL-3.0-or-later
import io
import unittest

try:
    import numpy as np
except ImportError:
    np = None
else:
    from black_rows import frames, matches, samples


@unittest.skipIf(np is None, "numpy required for video analysis")
class BlackRowsTest(unittest.TestCase):
    def torn(self, row, x):
        page = np.full((80, 512), 60, dtype=np.uint8)
        page[row, x:] = 0
        page[row + 1:] = 0
        return page.reshape(40, 2, 256, 2).mean(axis=(1, 3)).astype(np.uint8)

    def test_both_source_rows(self):
        for y in (16, 17):
            with self.subTest(y=y):
                frame = self.torn(y, 128)
                self.assertEqual(list(samples([frame])), [(0, ((128, y),))])

    def test_page_aligned_at_padded_pitch_only(self):
        frame = self.torn(15, 272)
        [(n, points)] = samples([frame, frame])
        self.assertEqual(n, 0)
        self.assertTrue(matches(points, 2112, 4096))
        self.assertFalse(matches(points, 2048, 4096))

    def test_full_dark_no_edge_and_distinct_runs(self):
        frame = self.torn(17, 128)
        dark = np.zeros_like(frame)
        bright = np.full_like(frame, 80)
        rows = list(samples([dark, bright, frame, frame, bright, self.torn(20, 0)]))
        self.assertEqual(rows, [(2, ((128, 17),)), (5, ())])

    def test_short_read(self):
        with self.assertRaises(ValueError):
            list(frames(io.BytesIO(b'123'), 2, 2))
