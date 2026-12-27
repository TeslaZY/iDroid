# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from buffer_detail import Event
from indexed_coverage import aligned_envelope, summarize


def word(x, y):
    return x << 32 | y


def event(kind, *fields):
    return Event(kind, 1, 2, fields + (0,) * (12 - len(fields)))


def bins(cuts_x, cuts_y, occupied, mode=4):
    rows = []
    for y, b in zip(cuts_y, cuts_y[1:]):
        for x, r in zip(cuts_x, cuts_x[1:]):
            rows.append(event(61, 9, len(rows), word(x, y), word(r-x, b-y),
                              occupied(x, y, r, b), 1))
    head = event(60, 9, word(6, 1), 0, 0, word(cuts_x[-1], cuts_y[-1]),
                 0, mode, len(rows), 0, 0)
    return head, rows


class IndexedCoverage(unittest.TestCase):
    def test_missing_overlap_gap_and_unknown_are_not_zero(self):
        h, rows = bins([0, 1, 3], [0, 2], lambda *r: 0, mode=2)
        self.assertEqual(summarize(h, rows)["samples"], 0)
        for bad in [rows[:1], rows[::-1],
                    [rows[0], event(61, 9, 1, word(1, 0), word(2, 2), 0, 0)],
                    [rows[0], event(61, 9, 1, word(0, 0), word(2, 2), 0, 1)],
                    [rows[0], event(61, 9, 1, word(2, 0), word(1, 2), 0, 1)]]:
            with self.assertRaises(ValueError):
                summarize(h, bad)

    def test_one_axis_does_not_prove_a_rectangle(self):
        h, rows = bins([0, 1, 2, 3, 4], [0, 9], lambda x, *_: 15 if x == 1 else 0, 2)
        d = summarize(h, rows)
        self.assertEqual((d["outer"], d["exact_x"], d["exact_y"]), ((1, 0, 2, 9), True, False))
        self.assertEqual(d["samples"], 15)  # Overdraw is legal.
        self.assertIsNone(aligned_envelope(d, [], (0, 0, 4, 9), (32, 32)))

    def test_edges_in_one_draw_and_all_subsequent_clips(self):
        h, rows = bins([0, 1540, 1541, 1695, 1696, 3408], [0, 629, 630, 756, 757, 2272],
                       lambda x, y, r, b: (r-x)*(b-y) if 1540 <= x < 1696 and 629 <= y < 757 else 0)
        d = summarize(h, rows)
        self.assertEqual((d["samples"], d["outer"]), (19968, (1540, 629, 1696, 757)))
        def envelope(clips):
            return aligned_envelope(d, clips, (0, 0, 3408, 2272), (32, 32))
        self.assertEqual(envelope([(1598, 684, 56, 26), (1557, 646, 138, 94)]),
                         (1536, 608, 192, 160))
        self.assertEqual(envelope([(3407, 2271, 1, 1)]), (1536, 608, 1872, 1664))
        self.assertIsNone(envelope(["default"]))
        self.assertIsNone(envelope([(3407, 2271, 2, 1)]))
        d["flags"] = 1
        self.assertIsNone(envelope([]))
