# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from drag_phase import HZ, SECOND, SECONDS, Send, drag, gaps, position, stable_window, summary


class DragPhaseTest(unittest.TestCase):
    def test_changed_refresh_rejects_shared_history(self):
        def snapshot(period, *ticks):
            return [str(period)] + [f"1 {t} {t-1}" for t in ticks]
        rows = (snapshot(10, 10, 20, 30) + snapshot(10, 30, 40, 50) +
                snapshot(20, 40, 50, 70) + snapshot(20, 70, 90, 110))
        self.assertEqual(stable_window(rows, 10, 30)[0], 10)
        self.assertEqual(stable_window(rows, 70, 110)[0], 20)
        for bounds in ((20, 40), (40, 50), (50, 90), (10, 100), (90, 120)):
            with self.assertRaises(ValueError):
                stable_window(rows, *bounds)
        with self.assertRaises(ValueError):
            stable_window(rows + snapshot(20, 130, 150), 70, 110)

    def test_summary_uses_actual_refresh_and_excludes_stop(self):
        end = 100 + SECOND*SECONDS
        data = [Send(101, 101, 111, 0), Send(125, 126, 130, 1)]
        times = [90, 100, 115, 131, end]
        result = summary(100, data, 10, times)
        self.assertEqual(result['send_late_periods'], 1)
        self.assertEqual(result['presentations'], 3)
        self.assertEqual(result['fps'], 3/SECONDS)
        self.assertEqual(result['over_1_5_periods'], 1)
        self.assertEqual(result['p95_ms'], 16/1e6)
        for bad in (times[:-1], [90, 100, end]):
            with self.assertRaises(ValueError):
                summary(100, data, 10, bad)

    def test_high_rate_preserves_path_and_wall_clock(self):
        trace = [str(SECOND)]
        for i in range(1, SECONDS*120+1):
            if not i % 2:
                self.assertAlmostEqual(position(i, 120), position(i//2))
            at = SECOND+i*SECOND//120
            trace.append(f"{i} {at} {at+15} {position(i, 120):.6f}")
        _, sends = drag(trace, 120)
        self.assertEqual(len(sends), 15840)
        self.assertEqual(sends[-1].intended, (SECONDS+1)*SECOND)
        for rate in (60, 90):
            with self.assertRaises(ValueError):
                drag(trace, rate)

    def test_segments_return_and_reverse(self):
        for i, center in enumerate((-32, 10, 57, 57, 10, -32)):
            start = 22*i*HZ
            self.assertAlmostEqual(position(start+HZ), center)
            self.assertAlmostEqual(position(start+75), center+28)
            self.assertAlmostEqual(position(start+105), center-28)
            self.assertAlmostEqual(position(start+22*HZ), 0)

    def test_input_order_and_coverage(self):
        def line(i):
            at = SECOND+i*SECOND//HZ
            return f"{i} {at} {at+15} {position(i):.6f}"
        start = str(SECOND)
        _, sends = drag([start] + [line(i) for i in range(1, SECONDS*HZ+1)])
        self.assertEqual(sends[-1].after, (SECONDS+1)*SECOND+15)
        for invalid in [[], [start, line(2)], [start, line(1)], [start, "1 3 4 0"],
                        [start, "1 1100000000 1100000001 nan"],
                        [start, "1 1100000000 1100000001 5"]]:
            with self.assertRaises(ValueError):
                drag(invalid)

    def test_last_send_not_nearest_in_future(self):
        data = [Send(111, 119, 120, 1), Send(120, 120, 122, 2)]
        end = 100 + SECOND*SECONDS
        out = list(gaps(100, data, 10, [80, 100, 120, 135, 151, end]))
        self.assertEqual(out, [(100, 120, 0, None), (135, 151, 2, data[1])])
        self.assertEqual(list(gaps(100, data, 10, [80, 120, 140, end])),
                         [(120, 140, 1, data[0])])
        with self.assertRaises(ValueError):
            list(gaps(100, data, 10, [90, 120, end-1]))
