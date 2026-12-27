# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from compositor_path import Pass
from display_writes import extra


def fixture():
    meta = {8: (4, 3408, 2272, 80), 2: (0, 32, 32, 80), 3: (0, 64, 64, 80)}
    display = Pass(8, 1, 1, [(3, 2)])
    fast = [display]
    slow = [display, Pass(3, 2, 1, [(3, 8)]), display, display]

    def sample(seq, passes):
        row = dict(queue=11, seq=seq, page=8, rate=10,
                   page_loads1=sum(p.target == 8 for p in passes))
        return row, ((passes, meta, 8), None)

    return sample(7, slow), sample(3, fast)


class DisplayWrites(unittest.TestCase):
    def test_no_invented_scissor_or_hidden_load(self):
        a, b = extra(fixture(), 7, 3)
        self.assertEqual((a['index'], a['next_write'], a['next_load']), (0, 2, 1))
        self.assertEqual(a['possible_readers'], '1:0x3/64x64/f80/io0')
        self.assertEqual((b['index'], b['next_write'], b['possible_readers']), (2, 3, ''))
        for row in a, b:
            for key in ('scissor', 'render_area', 'preload_area'):
                self.assertEqual(row[key], 'unrecorded')

    def test_incompatible_references(self):
        for key in ('queue', 'page', 'rate', 'page_loads1'):
            slow, fast = fixture()
            fast[0][key] += 1
            with self.assertRaises(ValueError):
                extra([slow, fast], 7, 3)

    def test_different_suffix(self):
        slow, fast = fixture()
        fast[1][0][0][-1] = Pass(2, 1, 1, [])
        with self.assertRaises(ValueError):
            extra([slow, fast], 7, 3)
