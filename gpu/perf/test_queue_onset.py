# SPDX-License-Identifier: GPL-3.0-or-later
"""Queue onset requires continuous sequences, ordered clocks and explicit swap events."""

import unittest

import queue_onset as audit
import submit_room as room
import swap_pressure as swap


def part(start, commit, target="x", duration=8):
    return room.Part(start, duration, commit, commit + 1, start + duration + 1, 1, 1, 2, (target,))


class OnsetTests(unittest.TestCase):
    def test_separate_interleaved_copy_by_both_timestamps(self):
        first, copy, last = part(10, 2), part(19, 12, "panel", 2), part(22, 3)
        parts = [first, copy, last]
        headers = {6: (10, 16)}
        self.assertEqual(audit.match_parts(parts, headers, [(19, 21)]), {6: [first, last]})
        for invalid in ([(19, 20)], [(19, 21)] * 2, [(10, 18)]):
            with self.assertRaises(ValueError):
                audit.match_parts(parts, headers, invalid)

    def test_same_attachment_lead_in_does_not_make_another_frame(self):
        groups = {1: [part(20, 1)], 2: [part(30, 4, "y")], 3: [part(40, 6, "y")]}
        self.assertEqual(audit.end_writes(groups, {1: (4,), 3: (5,)}), [1, 3])
        with self.assertRaises(ValueError):
            audit.end_writes(groups, {1: (4,), 2: (5,), 3: (5,)})

    def test_shared_onset_and_last_part_commit(self):
        groups = {
            1: [part(11, 2)],
            2: [part(24, 6), part(33, 14)],
            3: [part(44, 19)],
            4: [part(54, 30)],
        }
        result = audit.bursts(groups, list(groups), [3, 4], 1)
        self.assertEqual(result, {1: [3, 4]})
        with self.assertRaises(ValueError):
            audit.bursts(groups, list(groups), [3], 5)

    def test_missing_seq_and_left_edge_block_attribution(self):
        groups = {1: [part(12, 2)], 2: [part(22, 16)], 4: [part(33, 19)]}
        with self.assertRaises(ValueError):
            audit.bursts(groups, list(groups), [4], 1)
        with self.assertRaises(ValueError):
            audit.bursts({2: groups[2], 3: groups[4]}, [2, 3], [3], 1)

    def test_copy_only_counts_outside_queue(self):
        g = {1: [part(10, 1), part(17, 3)], 2: [part(30, 11)]}
        result = audit.cost(g, [(9, 13), (23, 28)], 1, 2)
        self.assertEqual(
            result, dict(arrivals_ns=10, queue_ns=15, copy_ns=3, residual_ns=2, growth_ns=10)
        )

    def test_keep_incoming_swap_even_when_it_was_never_taken(self):
        tags = {
            swap.QUEUE: {2: (1, 20), 3: (2, 30)},
            swap.END: {3: (3, 32)},
            swap.TAKE: {2: (0, 23)},
        }
        seen = {1: (2, 15), 2: (19, 40)}
        result = audit.transitions([1, 2, 3], tags, seen, set(), 1)
        self.assertEqual(
            result, [dict(swap_id=3, protected=False, early_return=True, wait_ns=2, seen_lead_ns=None)]
        )
        self.assertFalse(audit.transitions([1, 2, 3], tags, seen, set(), 5))

    def test_pending_predecessor_invokes_protection(self):
        tags = {
            swap.QUEUE: {2: (1, 20), 3: (2, 30)},
            swap.END: {3: (4, 39)},
            swap.TAKE: {2: (3, 37)},
        }
        seen = {1: (2, 14), 2: (19, 38), 3: (28, 50)}
        with self.assertRaises(ValueError):
            audit.transitions([1, 2, 3], tags, seen, set(), 1)
        result = audit.transitions([1, 2, 3], tags, seen, {3}, 1)
        self.assertEqual(
            result, [dict(swap_id=3, protected=True, early_return=False, wait_ns=9, seen_lead_ns=2)]
        )


if __name__ == "__main__":
    unittest.main()
