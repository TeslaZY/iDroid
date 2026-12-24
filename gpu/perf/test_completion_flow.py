# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from completion_flow import Completions, ROW


def pack(rows):
    return b"".join(ROW.pack(*r) for r in rows)


class CompletionTest(unittest.TestCase):
    def setUp(self):
        self.host = [(3, 36, 17, 1, 81, 12, 31, 640),
                     (4, 37, 17, 1, 22, 640, 81, 0),
                     (5, 38, 1, 1, 22, 21, 11, 0)]
        self.calls = [(20, 1, 10, 54, 39, 21, 22, 0)]

    def capture(self, count=None):
        if count is None:
            count = len(self.host)
        return Completions(pack([(count, 0, 0, 0, 0, 0, 0, 0)] + self.host), pack(self.calls))

    def test_unique_in_flight_completion(self):
        self.host.insert(0, (1, 9, 19, 1, 81, 0, 0, 640))
        result = self.capture(9).latest(54, 13, 40)
        self.assertEqual(result, dict(queue=17, cb=81, counter=22, gpu_ns=19,
                                      observed_after_end_ns=5, wake_to_return_ns=2,
                                      return_to_post_ns=1))
        self.assertIsNone(self.capture().latest(54, 39, 40))
        self.assertIsNone(self.capture().latest(54, 13, 38))
        self.assertIsNone(self.capture().latest(99, 13, 40))

    def test_mixed_or_missing_batch(self):
        self.host.insert(0, (2, 33, 17, 1, 80, 0, 0, 640))
        self.assertIsNone(self.capture().latest(54, 13, 40))
        self.host.pop(1)
        self.assertIsNone(self.capture().latest(54, 13, 40))
        self.host.pop(0)
        self.assertIsNone(self.capture().latest(54, 13, 40))

    def test_stale_notification_or_multi_increment(self):
        for previous, acquired in ((21, 38), (20, 11)):
            self.calls[0] = (20, 1, 10, 54, 39, previous, 22, 0)
            self.host[-1] = (5, 38, 1, 1, 22, previous, acquired, 0)
            self.assertIsNone(self.capture().latest(54, 13, 40))

    def test_shared_reply_or_multiple_replies(self):
        self.calls.append((20, 1, 9, 55, 40, 21, 22, 0))
        self.assertIsNone(self.capture().latest(54, 13, 40))
        self.calls.pop()
        self.host.append(self.host[-1])
        self.assertIsNone(self.capture().latest(54, 13, 40))

    def test_no_fallback_to_earlier_match(self):
        self.calls.append((20, 1, 40, 54, 44, 22, 23, 0))
        self.assertIsNone(self.capture().latest(54, 13, 45))

    def test_window_excludes_gaps_and_rejects_overlap_or_reuse(self):
        self.assertIsNone(self.capture().window(17, 81, 2))
        self.host.insert(0, (3, 11, 17, 1, 80, 2, 10, 512))
        self.assertEqual(self.capture().window(17, 81, 2),
                         dict(cb_count=2, sum_ns=27, span_ns=29))
        self.host[0] = (3, 14, 17, 1, 80, 2, 13, 512)
        self.assertIsNone(self.capture().window(17, 81, 2))
        self.host.append((3, 48, 17, 1, 81, 40, 45, 736))
        self.assertIsNone(self.capture().window(17, 81, 2))
        self.assertIsNone(self.capture().latest(54, 13, 40))

    def test_incomplete_or_mixed_trace(self):
        with self.assertRaises(ValueError):
            self.capture(2)
        with self.assertRaises(ValueError):
            Completions(b"x", b"")
        self.host.append(self.host[1])
        with self.assertRaises(ValueError):
            self.capture()
        self.host[-1] = (4, 43, 17, 2, 23, 740, 82, 0)
        with self.assertRaises(ValueError):
            self.capture()
