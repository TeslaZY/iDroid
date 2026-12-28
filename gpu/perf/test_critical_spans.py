# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from types import SimpleNamespace

from critical_spans import observed_wakes, prelude, thread_span, waiting, split_evidence


class CriticalSpans(unittest.TestCase):
    def test_only_wakes_from_observed_sleeps_partition_running_time(self):
        events = [(10, False, 4, 7, 0, 1, ''), (12, True, 7, 4, 0, 0, ''),
                  (13, True, 8, 4, 0, 0, ''), (14, False, 7, 4, 0, 0, ''),
                  (17, False, 4, 8, 0, 0, ''), (18, True, 8, 4, 0, 0, ''),
                  (19, False, 8, 4, 0, 0, '')]
        wakes = list(observed_wakes(events, 2, 4))
        self.assertEqual(wakes, [(8, 10)])
        cpu = [(0, 8), (12, 15), (17, 25)]
        self.assertEqual(prelude(cpu, wakes, 3, 21), (1, 5, 7))
        self.assertEqual(prelude(cpu, wakes, 9, 21), (0, 0, 7))
        self.assertEqual(prelude(cpu, wakes, 3, 10), (0, 0, 5))

    def test_cpu_distinguishes_runnable_from_sleep(self):
        self.assertEqual(thread_span([(1, 4), (7, 12)], [(6, 7)], 2, 10), (5, 1, 2))
        with self.assertRaises(ValueError):
            thread_span([(1, 6)], [(4, 7)], 1, 9)

    def test_overlap_is_charged_once_and_gaps_are_retained(self):
        times = waiting(5, 25, [(3, 7), (4, 10), (12, 14)], [(13, 19)], 20, 23)
        self.assertEqual(times, dict(first_only=6, second_only=5, overlap=1,
                                     gaps=2, to_receipt=1, handlers=3, resume=2))
        self.assertEqual(sum(times.values()), 20)

    def test_wait_starts_after_the_last_gpu_interval(self):
        times = waiting(12, 20, [(1, 4)], [(5, 10)], 14, 18)
        self.assertEqual(times["gaps"], 0)
        self.assertEqual(times["to_receipt"], 2)
        self.assertEqual(sum(times.values()), 8)

    def test_excludes_unusable_completion(self):
        for parts in ([], [(3, 3)], [(3, 21)]):
            with self.assertRaises(ValueError):
                waiting(2, 25, [(1, 3)], parts, 20, 24)
        with self.assertRaises(ValueError):
            waiting(2, 25, [(1, 3)], [(4, 9)], 23, 22)

    def test_only_pairs_the_same_buffer_on_the_same_target(self):
        full = (0, 0, 512, 512)
        desc = dict(command=2, is_display=True, load=1, store=1, target=33, reach=full,
                    draws=[(2, 4103, full), (4, 4103, (1, 1, 8, 8))], gpu_ns=170)
        passes = [dict(desc, chunk=i, tag=i+1) for i in range(2)]
        def inputs(second):
            return {1: SimpleNamespace(v=(1, 1, 0, 14, 0, 2, 3, 24), time=75),
                    2: SimpleNamespace(v=(2, 1, 0, second, 0, 2, 3, 20), time=90)}
        self.assertEqual(split_evidence(passes, inputs(17), 80, 100)['paired'], 0)
        result = split_evidence(passes, inputs(14), 80, 100)
        self.assertEqual(result, dict(paired=2, predecessor=1, before_prior_return=1,
                                      later_chunk=1, before_first_return=1, later_pass_ns=170))
        self.assertEqual(split_evidence(passes, inputs(14), 75, 90)['before_first_return'], 0)
        passes[1]['target'] = 31
        self.assertEqual(split_evidence(passes, inputs(14), 80, 100)['paired'], 0)
