# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from upload_profile import CHUNK, PAGE, checked_delta, summarize


class UploadProfile(unittest.TestCase):
    def setUp(self):
        self.start = [0] * 2048
        self.start[12] = 2  # Tagged buffers can predate the drag.
        self.start[17] = CHUNK
        self.end = self.start.copy()
        self.end[3] = 2
        self.end[16:20] = [13, 5 * CHUNK, 7, CHUNK]
        self.end[32:35] = [CHUNK, 6, 113]
        self.end[36:39] = [CHUNK, 1, 109]
        self.end[40:43] = [CHUNK, 2, 107]
        self.end[44:47] = [CHUNK, 4, 103]
        self.end[56:59] = [CHUNK, 7, 101]

    def delta(self):
        return checked_delta(PAGE.pack(*self.start), PAGE.pack(*self.end))

    def test_both_directions_without_charging_mixed_pages_to_uploads(self):
        row = summarize(self.delta(), 3)
        self.assertEqual(row["scan"], 5 * CHUNK)
        self.assertEqual(row["upload_scan"], 3 * CHUNK)
        self.assertEqual(row["mixed_scan"], CHUNK)
        self.assertEqual(row["other_scan"], CHUNK)
        self.assertEqual(row["upload_stored"], 10)
        self.assertEqual(row["upload_ns"], 317)

    def test_zero_changed_bytes_still_count_as_scanned(self):
        for index in (16, 18, 33, 37, 41, 45, 57):
            self.end[index] = 0
        row = summarize(self.delta(), 3)
        self.assertEqual(row["stored"], 0)
        self.assertEqual(row["upload_scan"], 3 * CHUNK)

    def test_reject_incomplete_or_unattributed_captures(self):
        for index, value in ((0, 1), (12, 1), (3, 0), (16, 14), (19, 0), (40, 13)):
            with self.subTest(index=index):
                old = self.end[index]
                self.end[index] = value
                with self.assertRaises(ValueError):
                    self.delta()
                self.end[index] = old
        with self.assertRaises(ValueError):
            checked_delta(b"", PAGE.pack(*self.end))
