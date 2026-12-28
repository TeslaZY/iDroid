# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from compose_stages import budget, rate_integral, wake_sources


class StageTests(unittest.TestCase):
    def test_rate_integral_uses_the_state_at_each_slice(self):
        rates = [(1, 200), (3, 100), (6, 400)]
        self.assertEqual(rate_integral(rates, 2, 6), 500)
        self.assertEqual(rate_integral(rates, 3, 7), 700)
        with self.assertRaises(ValueError):
            rate_integral(rates, 0, 3)

    def test_only_first_wakeup_of_a_sleep_is_used(self):
        events = [
            (101, False, 1, 2, 1, 0, ''),  # runnable
            (102, True, 2, 1, 1, 0, ''),
            (103, False, 2, 1, 1, 1, ''),
            (104, False, 1, 2, 1, 1, ''),  # sleeps
            (106, True, 2, 1, 1, 0, ''),
            (107, True, 3, 1, 2, 0, ''),
            (109, False, 2, 1, 1, 1, ''),
        ]
        self.assertEqual(wake_sources(reversed(events), 100, 1, {2: 'client', 3: 'ws'}),
                         [(4, 6, 'client')])

    def test_only_cpu_states_are_exclusive(self):
        row = budget((4, 14), [(1, 6), (13, 17)], [(11, 13)],
                     [(6, 8, 'client'), (8, 9, 'ws'), (9, 11, None)],
                     [(0, 7), (10, 13)], [(0, 100), (8, 300)])
        self.assertEqual(row, (10, 3, 2, 2, 1, 2, 6, 200))
        self.assertEqual(sum(row[1:6]), row[0])

    def test_unknown_wakes_and_idle_gpu_stay_unknown(self):
        self.assertEqual(budget((2, 6), [], [], [(0, 8, None)], [], []),
                         (4, 0, 0, 0, 0, 4, 0, None))

    def test_inconsistent_accounting_stops_analysis(self):
        with self.assertRaises(ValueError):
            budget((0, 8), [(0, 7)], [(5, 8)], [], [], [])


if __name__ == '__main__':
    unittest.main()
