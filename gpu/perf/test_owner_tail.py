# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buffer_detail import Event
from owner_tail import episode, previous_end


class OwnerTail(unittest.TestCase):
    def test_match_waker_not_switch_in_source(self):
        events = [(100, False, 30, 22, 1, 1, ""), (110, True, 17, 30, 2, 0, ""),
                  (125, False, 88, 30, 0, 0, "")]
        self.assertEqual(episode(events, 30, 91, 130), (100, 110, 17, 125))
        for begin, end in [(101, 130), (90, 122), (140, 150)]:
            self.assertIsNone(episode(events, 30, begin, end))

    def test_preemption_or_waking_some_other_thread_is_not_a_match(self):
        out = (10, False, 1, 2, 3, 0, "")
        wake = (12, True, 9, 1, 4, 0, "")
        resume = (20, False, 3, 1, 0, 0, "")
        self.assertIsNone(episode([out, wake, resume], 1, 1, 25))
        asleep = (10, False, 1, 2, 3, 1, "")
        self.assertIsNone(episode([asleep, wake, resume], 2, 1, 25))
        self.assertIsNone(episode([asleep, wake, wake, resume], 1, 1, 25))

    def test_distinct_short_sleep_keeps_last_unambiguous_wakeup(self):
        events = [(10, False, 1, 2, 3, 2, ""), (12, True, 5, 1, 4, 0, ""),
                  (14, False, 7, 1, 0, 0, ""), (30, False, 1, 3, 0, 1, ""),
                  (32, True, 7, 1, 2, 0, ""), (41, False, 2, 1, 4, 0, "")]
        self.assertEqual(episode(events, 1, 1, 50), (30, 32, 7, 41))
        self.assertIsNone(episode(events[:-1], 1, 1, 50))

    def test_earlier_partial_wake_is_not_assigned_to_final_sleep(self):
        edges = [(10, True, 8, 1, 0, 0, ""), (11, False, 1, 3, 0, 2, ""),
                 (14, False, 3, 1, 0, 0, ""), (15, False, 1, 9, 0, 1, ""),
                 (18, True, 7, 1, 0, 0, ""), (19, False, 9, 1, 0, 0, "")]
        self.assertEqual(episode(edges, 1, 1, 20), (15, 18, 7, 19))
        self.assertIsNone(episode(edges[:3], 1, 1, 20))

    def test_last_commit_is_found_only_with_all_tickets(self):
        a, b = Event(27, 30, 1, (41, 3)), Event(27, 40, 2, (42, 3))
        jobs = {3: {41, 42}}
        self.assertEqual(previous_end({42: [b], 41: [a]}, jobs, 3), b)
        for events in ({41: [a]}, {41: [a], 42: [b, b]},
                       {41: [a], 42: [b._replace(v=(42, 5))]}):
            with self.assertRaises(ValueError):
                previous_end(events, jobs, 3)
