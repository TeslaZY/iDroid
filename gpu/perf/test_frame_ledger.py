# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from frame_ledger import FIELDS, ledger


def frame(seq, start, state="drawn", duration=30_000_000):
    end = start + duration
    stamps = [start, start, start + 10, start + 20, end, end + 1, end + 2]
    return (f"gpu-host: frame: op=present surface=4 swap_ns={start - 10} wait=0:0 release=0:0 "
            f"seq={seq} state={state} result=0 ns=" + ",".join(map(str, stamps)))


def late(take_us, delay_us):
    return (f"a present shown late, {delay_us} us after its take (1 refresh): "
            f"on the host's monotonic clock, in us: its take {take_us}")


class FrameLedgerTest(unittest.TestCase):
    def test_offset_and_late_answer(self):
        log = [frame(1, 100), frame(2, 40_000_000, 'pending', 50_000_000),
               late(52_000, 54_000), frame(3, 91_000_000), late(103_000, 1000)]
        rows = [dict(zip(FIELDS, row)) for row in ledger(log, 'sample', 10_000_000)]
        self.assertEqual(rows[1]['late_take_candidate_ns'], 42_000_000)
        self.assertEqual(rows[1]['take_to_show_candidate_ms'], 54)
        self.assertEqual(rows[1]['show_to_notice_candidate_ms'], '')
        self.assertEqual(rows[2]['late_take_candidate_ns'], '')

    def test_never_invent_a_match(self):
        frames = [frame(1, 100), frame(2, 40_000_000)]
        obs = late(42_000, 20_000)
        self.assertEqual(list(ledger(frames + [obs], 'sample'))[-1][-1], '')
        self.assertEqual(list(ledger(frames + [obs, obs], 'sample', 0))[-1][-1], '')
        self.assertEqual(list(ledger(frames + [obs], 'sample', 0))[-1][-1], 8)
        self.assertEqual(list(ledger(frames + [late(42_000, 31_000)], 'sample', 0))[-1][-1], '')

    def test_invalid_sequences_and_missing_stages(self):
        with self.assertRaises(ValueError):
            list(ledger([frame(1, 10), frame(1, 20)], 'sample'))
        with self.assertRaises(ValueError):
            list(ledger([frame(1, 100).replace('ns=100,', 'ns=0,')], 'sample'))
        with self.assertRaises(ValueError):
            list(ledger([frame(1, 100), frame(1, 200)], 'sample'))

    def test_clear_and_wait_are_not_simple_presents(self):
        log = [frame(1, 100).replace('surface=4', 'surface=0'),
               frame(2, 101).replace('wait=0:0', 'wait=1:4')]
        self.assertEqual(list(ledger(log, 'sample')), [])
