# SPDX-License-Identifier: GPL-3.0-or-later

import unittest

from stall_windows import (SECOND, active_periods, first_lane_wakes, gaps,
                           overlap, replay, scheduler, split_intervals)


class WindowsTest(unittest.TestCase):
    def test_full_gap_and_clipped_overlap(self):
        runs = active_periods([(0, 8, 8), (8, 10, 2), (80, 120, 40)])
        self.assertEqual(gaps(runs, 5, 110), [(10, 80)])
        self.assertEqual(overlap([(10, 80)], 30, 110), 50)
        self.assertEqual(overlap(runs, 30, 110), 30)
        self.assertEqual(gaps(runs, 30, 110), [])  # left edge is truncated
        with self.assertRaises(ValueError):
            gaps(runs, 5, 125)

    def test_uncertain_occupancy(self):
        for periods in ([(0, 8, 6)], [(0, 8, 8), (7, 9, 2)], [(0, 0, 0)]):
            with self.assertRaises(ValueError):
                active_periods(periods)

    def test_replay_requires_contiguous_moves(self):
        lines = ["100"] + [f"{i} {100+i} {101+i}" for i in range(1, 121)]
        start, end, moves = replay(lines)
        self.assertEqual((start, end, len(moves)), (100, 100+SECOND, 120))
        with self.assertRaises(ValueError):
            replay(lines[:-1])
        lines[20] = lines[19]
        with self.assertRaises(ValueError):
            replay(lines)

    def test_no_double_count_on_swap_boundary(self):
        waits = [(2, 10, 8), (15, 22, 21), (23, 26, 25), (31, 33, 32), (34, 37, 36)]
        self.assertEqual(list(split_intervals([0, 10, 20, 30, 40], waits)),
                         [((0, 2), (2, 10), (10, 10))])

    def test_lane_must_wake_an_already_sleeping_thread(self):
        self.assertEqual(first_lane_wakes([(20, 40)], [(21, 25, 30)]), [])
        self.assertEqual(first_lane_wakes([(20, 40)], [(10, 19, 30)]), [])
        self.assertEqual(first_lane_wakes([(20, 40)], [(10, 25, 40)]), [])
        self.assertEqual(first_lane_wakes([(20, 40)], [(10, 25, 26)]), [(5, 1, 14)])


class WakeTest(unittest.TestCase):
    # Main, display, submit. TIDs 4 to 8 form the completion delivery chain.
    actors = 1, 2, 3, {4: "ws", 5: "ws", 6: "client", 7: "gpu-service", 8: "m2v-complete"}

    def setUp(self):
        self.events = []

        def switch(t, old, new, cpu=0, name="", state=1):
            self.events.append((100+t, False, old, new, cpu, state, name))

        def wake(t, old, new, cpu=0):
            self.events.append((100+t, True, old, new, cpu, 0, ""))

        for tid in range(2, 8):
            switch(tid, tid, 0, tid)
        switch(8, 0, 1)
        switch(9, 0, 3, 1)
        switch(11, 3, 9, 1, "rvg-lane-0x1000")
        switch(12, 1, 8)
        for t, tid in zip(range(20, 40, 4), range(8, 3, -1)):
            dst = tid - 1 if tid > 4 else 1
            wake(t, tid, dst)
            switch(t+1, tid, dst)
        wake(31, 9, 3, 1)
        switch(33, 9, 3, 1)
        wake(38, 1, 2)
        switch(50, 1, 0)
        switch(50, 3, 0, 1)

    def run_trace(self):
        return scheduler(self.events, 100, self.actors, 10, 45, 8)

    def test_exact_chain_and_clock_offset(self):
        marks, waits, ws, submit, lanes, ready = self.run_trace()
        self.assertEqual(marks, [38])
        self.assertEqual(waits, [(12, 36, 20)])
        self.assertEqual(lanes, [(11, 31, 33)])
        self.assertEqual(ready, [(36, 37)])
        self.assertEqual(overlap(ws, 12, 36), 0)
        self.assertEqual(overlap(submit, 10, 45), 13)

    def test_preemption_breaks_chain(self):
        self.events.extend([(126, False, 6, 0, 0, 0, ""), (127, False, 0, 6, 0, 1, "")])
        self.assertEqual(self.run_trace()[1], [])

    def test_unrelated_wake_is_not_a_completion(self):
        self.events.append((119, True, 9, 7, 1, 0, ""))
        self.assertEqual(self.run_trace()[1], [])

    def test_missing_wake_stream_fails_closed(self):
        self.events = [e for e in self.events if not e[1]]
        with self.assertRaisesRegex(ValueError, "sched_waking"):
            self.run_trace()
