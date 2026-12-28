# SPDX-License-Identifier: GPL-3.0-or-later
from collections import defaultdict
import unittest

from buffer_detail import Event
from cache_fills import UNSET, decision, rows


def mark(kind, time, *args):
    return Event(kind, time, 7, args+(0,)*(12-len(args)))


def use(block, held, flags, action, *, host=0):
    return mark(40, 20, 3, 21, block, 2, held, 0, host, 0, flags, action, 0, 10)


class Fills(unittest.TestCase):
    def test_split_reasons(self):
        for e, why in [
            (use(5, UNSET, 1, 2), "first"), (use(5, 1, 1, 2), "new-generation"),
            (use(5, 2, 0, 0), "reuse"), (use(5, 2, 4, 2), "unlock"),
            (use(5, 2, 8, 0), "keep-writer"), (use(5, 2, 0, 3), "shape-sync"),
            (use(5, 2, 32, 3), "buffer-needed"),
            (use(5, 2, 2, 2, host=7), "host-write"),
        ]:
            self.assertEqual(decision(e.v), why)
        for e in (use(5, 1, 0, 2), use(5, 2, 0, 2)):
            with self.assertRaises(ValueError):
                decision(e.v)

    def test_deferred_does_not_mean_copied(self):
        g = defaultdict(list)
        g[4] = [mark(4, 3, 500, 3, 21)]
        g[18] = [mark(18, 2, 500, 34, 5, 2)]
        g[40] = [use(5, 1, 17, 2)]
        g[41] = [mark(41, 25, 3, 22, 5, 2, 2, 4096, 0, 0, 1, 22)]
        row, = rows(g)
        self.assertEqual((row["surface"], row["deferred"], row["issued"]), (34, 1, ""))
        g[41].append(mark(41, 28, 3, 21, 5, 101, 2, 4096, 0, 0, 1, 26))
        g[43] = [mark(43, 33, 3, 21, 5, 102, 29, 31, 1)]
        row, = rows(g)
        self.assertEqual((row["cache_bytes"], row["completed"]), (4096, ""))

    def test_shared_interval_not_charged_twice(self):
        g = defaultdict(list)
        for i in range(2):
            g[40].append(use(5+i, 1, 1, 2))
            g[41].append(mark(41, 16, 3, 21, 5+i, 7+i, 2, 4096, 2048, 1, 1-i, 14))
            g[43].append(mark(43, 50, 3, 21, 5+i, 7+i, 24, 31, 1-i))
        self.assertEqual([r["gpu_ns"] for r in rows(g)], [7, ""])
        g[40] *= 2
        self.assertFalse(any(r["issued"] for r in rows(g)))


if __name__ == "__main__":
    unittest.main()
