# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from destination_batches import collect
from guest_times import Event


def sample(counts=(64, 64, 11), wait=True):
    def event(kind, at, *values):
        return Event(kind, at, 1, 2, (*values, *([0] * (11 - len(values)))))

    guest, host, rows = [], [], []
    for i, count in enumerate((1, *counts)):
        t, obj = 1000 * (i + 1), 100 + i
        host.append(event(30, t + 420, 5, i, 1, t, t + 300))
        guest.append(event(40, t, 5, t, obj, 64))
        guest.extend(event(47, t + j, obj, 17) for j in range(count))
        guest.append(event(46, t + 200, obj, 3, 17))
        guest.append(event(42, t + 400, 5, i, obj))
        if wait and i == 2:
            guest.append(event(44, t + 500, 1, obj, 0, 0))
            guest.append(event(43, t + 600, obj, 1, i, 0))
            guest.append(event(44, t + 700, 1, obj, 0, 1))
        else:
            guest.append(event(43, t + 1100, obj, 1, i, 0))
        rows.append(dict(queue=5, seq=i))
    rows[0]['swap'], rows[-1]['swap'] = 11, 12
    return host, guest, rows


class Boundaries(unittest.TestCase):
    def test_same_texture_different_wait(self):
        edges, skipped = collect(*sample())
        self.assertFalse(skipped)
        self.assertEqual([e['waited'] for e in edges], [0, 1])
        self.assertEqual([e['before_done'] for e in edges], [1, 0])
        self.assertTrue(all(e['last_bound'] and e['reused'] for e in edges))

    def test_does_not_assign_wait_by_position_or_count(self):
        edges, _ = collect(*sample((66, 64, 42), False))
        self.assertEqual([(e['targets'], e['waited']) for e in edges], [(66, 0), (64, 0)])

    def test_no_incomplete_wait(self):
        h, g, rows = sample()
        g = [e for e in g if not (e.k == 44 and e.v[3] == 1)]
        self.assertFalse(collect(h, g, rows)[0])

    def test_reject_ambiguous_post(self):
        h, g, rows = sample()
        g.append(next(e for e in g if e.k == 42 and e.v[1] == 2))
        self.assertFalse(collect(h, g, rows)[0])

    def test_missing_opening_and_sequence_gap(self):
        h, g, rows = sample()
        self.assertFalse(collect(h, [e for e in g if e.v[:2] != (5, 0)], rows)[0])
        self.assertFalse(collect(h, g, rows[:1] + rows[2:])[0])

    def test_reject_multiple_color_slots(self):
        h, g, rows = sample()
        g.append(Event(47, 3099, 1, 2, (102, 17, 0, 0, 0, 1)))
        self.assertFalse(collect(h, g, rows)[0])


if __name__ == '__main__':
    unittest.main()
