# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from calculator_layers import reports


class TrialTest(unittest.TestCase):
    def test_groups_are_not_frame_counts(self):
        log = ('hint trial: gaps=22 prior=1 cbs=72 rejected=2/2\n'
               'hint trial: 1, valid=21/24 mean GPU 9000 us\n'
               'compositor GPU: 19 structured reports, 10000 us mean pre-swap GPU\n'
               'compositor GPU: 8 structured reports, 18000 us mean pre-swap GPU\n')
        self.assertEqual(reports(log), [24, 22, 1, 21, 27])

    def test_incomplete_or_overfull_counter(self):
        left = 'hint trial: gaps=20 prior=3 cbs=79 rejected=13/4\n'
        right = 'hint trial: 0, valid=11/24 mean GPU 8000 us\n'
        for log in ('', left, right, left+right+right, left+right.replace('11', '25')):
            with self.assertRaises(ValueError):
                reports(log)

    def test_joined_and_resumed_must_reuse_one_attachment_and_index(self):
        from types import SimpleNamespace
        from calculator_layers import update_forms
        screen = (0, 0, 3408, 2272)
        joined, resumed, reads = [], [], {}
        for i in range(4):
            op = (11, 4103, screen)
            box = (100, 120+69*i, 138-2*(i%2), 94-2*(i%2))
            tail = [(13, 4103, (120, 120+69*i, 32, 16)), (20, 4103, box)]
            attrs = dict(tag=i, target=5, store=1, load=1, reach=screen,
                         samples=1, full_preload=True)
            joined.append(dict(**attrs, draws=[op]+tail))
            resumed.extend([dict(**attrs, draws=[op]),
                            dict(target=6, load=2, store=1, metal_area=(32, 16),
                                 reach=(0, 0, 32, 16), draws=[(9, 4103, (0, 0, 32, 16))]),
                            dict(**attrs, draws=tail)])
            reads[i] = [SimpleNamespace(v=(i, 1, 0, 7, 0, 2, 3, 20))]
        for form, rows in [('joined', joined), ('resumed', resumed)]:
            self.assertEqual([z[0] for z in update_forms(rows, reads)], [form]*4)
            self.assertFalse(update_forms(rows[:-1], reads))
        resumed[2]['target'] = 9
        self.assertFalse(update_forms(resumed, reads))
        reads[0][0].v = (0, 1, 0, 8, 0, 2, 3, 20)
        self.assertFalse(update_forms(joined, reads))
