# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from critical_spans import observed_wakes
from stall_windows import MS
from wake_cycles import WakeCycles, quartiles


def switch(t, src, dst, state=0):
    return (t*MS, False, src, dst, 1, state, '')


def wake(t, src, dst):
    return (t*MS, True, src, dst, 1, 0, '')


class WakeCyclesTest(unittest.TestCase):
    def setUp(self):
        self.events = [wake(1, 1, 2), switch(2, 1, 2, 1), wake(3, 2, 1),
                       switch(4, 2, 1), wake(5, 1, 2), switch(6, 1, 3, 1),
                       wake(7, 3, 1), switch(8, 3, 1)]
        self.cpu = [(0, 2*MS), (4*MS, 6*MS), (8*MS, 9*MS)]
        self.owners = {2: 'Calculator', 3: 'WindowManager'}

    def measure(self, end=9, sends=()):
        timeline = WakeCycles(self.events, 0, 1, self.cpu, sends, self.owners)
        return timeline.span(0, end*MS, list(observed_wakes(self.events, 0, 1)))

    def test_half_open_windows_and_independent_returns(self):
        r = self.measure(sends=[3*MS, 6*MS])
        self.assertEqual((r['first_run_ms'], r['between_wakes_ms']), (2, 2))
        self.assertEqual((r['main_to_calculator'], r['calculator_to_main']), (2, 1))
        self.assertEqual((r['direct_returns'], r['between_runs']), (1, 1))
        self.assertEqual((r['sends_3ms'], r['peers_5ms']), (0, 1))
        self.assertEqual((r['same_tid_repeats'], r['repeats_without_new_send']), (1, 0))
        self.assertEqual(self.measure()['repeats_without_new_send'], 1)

    def test_no_return_if_interrupted(self):
        self.events.extend([switch(2.2, 2, 7), switch(2.8, 7, 2)])
        self.assertEqual(self.measure()['direct_returns'], 0)

    def test_no_wake_and_missing_coverage(self):
        r = self.measure(2)
        self.assertEqual((r['first_run_ms'], r['between_wakes_ms']), (0, 0))
        self.assertIsNone(r['sends_3ms'])
        self.assertIsNone(r['peers_5ms'])
        self.owners = {}
        self.assertIsNone(self.measure()['first_peer_ms'])
        self.assertEqual(self.measure()['same_tid_repeats'], 0)

    def test_no_repetition_across_different_threads_of_one_process(self):
        self.owners[4] = 'Calculator'
        self.events[4] = wake(5, 1, 4)
        self.assertEqual(self.measure()['same_tid_repeats'], 0)

    def test_quartiles_ignore_middle_and_keep_rank_explicit(self):
        rows = [dict(before=i, cycle=6-i) for i in range(5)]
        self.assertEqual(quartiles(rows), ([rows[0]], [rows[-1]]))
        self.assertEqual(quartiles(rows, 'cycle'), ([rows[-1]], [rows[0]]))
        with self.assertRaises(ValueError):
            quartiles(rows[:3])
