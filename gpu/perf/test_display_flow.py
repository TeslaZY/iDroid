# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from display_flow import (PACE, RECORD, interval, pace_by_sequence, pace_counts,
                          producer_times, records, waker_times)


def apply(seq, when):
    return RECORD.pack(seq, 1, 0, when, when+1, 23, 1, 0)


def shown(seq, signal, latch, glass):
    return RECORD.pack(seq, 2, 0, signal, latch, glass, 0, 0)


class FlowTest(unittest.TestCase):
    def test_latest_post_for_multiple_permits_is_clipped_to_wait(self):
        windows = {(17, 4): (20, 54)}
        records = [PACE.pack(*row) for row in (
            (14, 0, 10, 17, 47, 100, 1, 4),
            (15, 23, 40, 17, 41, 10, 47, 4),
            (17, 46, 12, 17, 44, 10, 47, 4),
            (18, 77, 40, 17, 41, 77 << 32 | 77 << 16 | 4, 10, 4),
            (19, 119, 10, 17, 47, 4, 1 << 32 | 3, 4))]
        calls = (PACE.pack(9, 0x107, 15, 23, 31, 0, 0, 0)
                 + PACE.pack(9, 0x107, 32, 23, 39, 0, 0, 0)
                 + PACE.pack(9, 0x107, 20, 25, 40, 0, 0, 0))
        result = waker_times(b"".join(records), windows, calls)
        self.assertEqual(result, {"waker_sem_result_0": 27, "waker_to_last_post": 20,
                                  "waker_last_post_to_resume": 4, "last_poster_wait_completions": 18})
        for tail in (b"", records[-1] * 2, PACE.pack(19, 119, 10, 17, 47, 4, 2, 4),
                     PACE.pack(19, 247, 10, 17, 47, 4, 3, 4)):
            incomplete = b"".join(records[:-1]) + tail
            self.assertEqual(waker_times(incomplete, windows, calls), {"waker_sem_result_0": 27})

    def test_wake_split_uses_serial_and_entry_even_for_late_wake_return(self):
        pairs = {10: (1, 1, 0, 12, 1, 20, 30, 13),
                 11: (3, 1, 0, 42, 1, 50, 60, 43)}
        ends = PACE.pack(2, 1, 10, 12, 100, 15, 3, 30) + PACE.pack(2, 3, 40, 12, 106, 16, 4, 60)
        wait = PACE.pack(7, 4, 15, 12, 32, 0, 1, 0)
        wake = PACE.pack(8, 4, 30, 14, 35, 1, 1, 0)
        result = producer_times(ends + wait + wake, pairs, 11)
        self.assertEqual(result["to_wake_call"], 15)
        self.assertEqual(result["from_wake_call"], 2)
        calls = (PACE.pack(9, 0x107, 5, 14, 19, 0, 0, 0)
                 + PACE.pack(9, 0x107, 20, 14, 22, 0, 0, 0)
                 + PACE.pack(9, 8, 23, 14, 36, 0, 0, 0)
                 + PACE.pack(9, 5, 22, 17, 23, 0, 0, 0))
        overlap = producer_times(ends + calls + wake + wait, pairs, 11)
        self.assertEqual(overlap, {**result, "waker_host_0x107": 6, "waker_host_0x8": 7})
        for ambiguous in (b"", wake * 2, PACE.pack(8, 5, 30, 14, 35, 1, 1, 0),
                          PACE.pack(8, 4, 33, 14, 35, 1, 1, 0),
                          PACE.pack(8, 4, 30, 14, 35, 1, 2, 0),
                          PACE.pack(8, 4, 30, 14, 35, 2, 1, 0)):
            self.assertNotIn("to_wake_call", producer_times(ends + wait + ambiguous, pairs, 11))
        for incomplete in (PACE.pack(7, 4, 9, 12, 32, 0, 1, 0),
                           PACE.pack(7, 4, 15, 12, 32, 1, 1, 0)):
            self.assertNotIn("to_wake_call", producer_times(ends + incomplete + wake, pairs, 11))

    def test_waker_history_selects_thread_and_serial_and_clips_nested_calls(self):
        pairs = {10: (1, 1, 0, 12, 1, 20, 30, 13),
                 11: (3, 1, 0, 42, 1, 50, 60, 43)}
        ends = PACE.pack(2, 1, 10, 12, 100, 15, 3, 30) + PACE.pack(2, 3, 40, 12, 106, 16, 4, 60)
        wait = PACE.pack(7, 4, 15, 12, 32, 0, 1, 0)
        wake = PACE.pack(8, 4, 30, 14, 35, 1, 1, 0)
        result = producer_times(ends + wait + wake, pairs, 11)
        sem = PACE.pack(14, 0, 10, 14, 28, 100, 1, 4)
        history = (sem + PACE.pack(11, 38, 9, 14, 29, 0, 0, 4)
                   + PACE.pack(12, 515, 29, 14, 36, 0, 0, 4)
                   + PACE.pack(13, 2, 13, 14, 24, 0, 0, 5)
                   + PACE.pack(14, 49, 14, 16, 29, 0, 1, 4)
                   + PACE.pack(10, 4, 35, 14, 0, 104, 2, 4))
        self.assertEqual(producer_times(ends + wait + wake, pairs, 11, history),
                         {**result, "waker_mach_38": 14, "waker_sem_result_0": 13,
                          "waker_bsd_515": 1})
        for bad in (history[:-1], history + sem, PACE.pack(12, 301, 20, 14, 10, 0, 0, 4)):
            with self.assertRaises(ValueError):
                producer_times(ends + wait + wake, pairs, 11, bad)
        ambiguous = producer_times(ends + wait + wake + wake, pairs, 11, history)
        self.assertFalse(any(key.startswith("waker_") for key in ambiguous))

    def test_producer_clips_overlaps_and_distinguishes_nested_timings(self):
        pairs = {10: (1, 1, 0, 12, 1, 20, 30, 13),
                 11: (3, 1, 0, 42, 1, 50, 60, 43)}
        first = PACE.pack(2, 1, 10, 12, 100, 15, 3, 30)
        last = PACE.pack(2, 3, 40, 12, 106, 16, 4, 60)
        raw = (first + PACE.pack(5, 515, 8, 12, 18, 0, 0, 0)
               + PACE.pack(5, 515, 12, 13, 32, 0, 0, 0)
               + PACE.pack(4, 47, 20, 12, 35, 0, 0, 0)
               + PACE.pack(6, 2, 22, 12, 34, 0, 0, 0)
               + last + PACE.pack(5, 515, 38, 12, 44, 0, 0, 0))
        result = producer_times(raw, pairs, 11)
        self.assertEqual(result, dict(elapsed=30, running=6, runnable=1, bsd_515=10,
                                     bsd_515_max=8, mach_47=15, mach_47_max=15, ipc_2=12, ipc_2_max=12))
        for bad in (raw[:-1], raw + first, first, first + PACE.pack(2, 3, 40, 13, 106, 16, 4, 60)):
            with self.assertRaises(ValueError):
                producer_times(bad, pairs, 11)

    def test_pace_requires_unique_nonzero_targets(self):
        def entry(target):
            return PACE.pack(4, 0, 95, 20, 12, target, 48, 24)

        applied = {i: (1, target, 30, 31, 23, 1, 0)
                   for i, target in enumerate([0, 100, 110, 120, 120, 130])}
        raw = b"".join(entry(n) for n in (0, 100, 110, 110, 120))
        self.assertEqual(list(pace_by_sequence(raw, applied)), [1])
        with self.assertRaises(ValueError):
            pace_by_sequence(raw[:-1], applied)
        with self.assertRaises(ValueError):
            pace_by_sequence(raw, {1: (1, 100, 22, 30, 23, 1, 0)})

    def test_pace_counts_separate_guest_ticks_from_extra_depth(self):
        # At a 1 ms period exactly 36000 guest ticks is the 1.5-period boundary.
        pairs = {1: (3, 0, 0, 1, 0, 1, 100, 2),
                 2: (4, 1, 0, 1000001, 0, 2000001, 36100, 1000002),
                 4: (7, 1, 0, 3000001, 0, 4000001, 72101, 3000002)}
        first = pace_counts(pairs, 1, 2, 1000000, "slow")
        self.assertEqual(first["slow_depth_change"], 1)
        self.assertEqual(first["slow_target_gap"], 1)
        self.assertEqual(first["slow_request_gap"], 0)
        second = pace_counts(pairs, 2, 4, 1000000, "normal")
        self.assertEqual(second["normal_request_gap"], 1)
        self.assertEqual(second["normal_enqueue_gap"], 1)
        self.assertEqual(second["normal_intervening"], 1)
        self.assertEqual(second["normal_request_gap_intervening"], 1)
        self.assertEqual(second["normal_consecutive_request_and_target_gap"], 0)
        consecutive = pace_counts({1: pairs[2], 2: pairs[4]}, 1, 2, 1000000, "slow")
        self.assertEqual(consecutive["slow_consecutive_request_and_target_gap"], 1)
        self.assertEqual(second["normal_depth_change"], 0)
        self.assertEqual(pace_counts(pairs, 3, 4, 1000000, "slow"), {"slow_unpaired": 1})

    def setUp(self):
        self.screen = (10, [(10, 8), (20, 11), (40, 19), (50, 45), (60, 52)])
        self.raw = (apply(1, 9) + apply(2, 12) + shown(1, 14, 13, 20)
                    + apply(3, 24) + RECORD.pack(2, 3, 33, 0, 0, 0, 0, 0)
                    + shown(3, 35, 32, 40) + apply(4, 37) + shown(4, 0, 41, 50))

    def test_exact_join_uses_acquire_fence_even_if_latency_column_is_early(self):
        counts = interval(records(self.raw), self.screen, 20, 40)
        self.assertEqual(counts["frames"], 3)
        self.assertEqual(counts["no_latch"], 1)
        self.assertEqual(counts["slow"], 1)
        self.assertEqual(counts["slow_submit_after"], 1)
        self.assertEqual(counts["slow_signal_after"], 1)
        self.assertEqual(counts["slow_signal_past_refresh"], 1)
        self.assertEqual(counts["slow_unsignalled_at_latch"], 1)
        self.assertEqual(counts["normal"], 1)
        self.assertEqual(counts["normal_measured"], 0)

    def test_estimated_latch_and_refresh_are_different(self):
        trace = records(apply(1, 1) + shown(1, 11, 12, 20)
                        + apply(2, 18) + shown(2, 25, 31, 40))
        counts = interval(trace, (10, [(10, 1), (20, 7), (40, None), (60, 33)]), 20, 30)
        self.assertEqual(counts["slow_signal_after"], 1)
        self.assertEqual(counts["slow_signal_past_refresh"], 0)
        self.assertEqual(counts["slow_ready_early_by_ms"], 0)

    def test_nearby_frame_and_missing_sequence_rejected(self):
        for raw in (self.raw.replace(shown(3, 35, 32, 40), shown(3, 35, 32, 41)),
                    self.raw.replace(apply(2, 12), b"")):
            with self.assertRaises(ValueError):
                interval(records(raw), self.screen, 20, 40)

    def test_duplicate_and_short_capture_rejected(self):
        for raw in (self.raw[:-1], self.raw + apply(1, 18), self.raw + shown(2, 13, 14, 16)):
            with self.assertRaises(ValueError):
                records(raw)
        with self.assertRaises(ValueError):
            interval(records(self.raw), self.screen, 20, 41)
