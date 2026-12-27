# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from composite_budget import report


def record(start, duration, passes, tag='10000000001'):
    return (f'm2v-passes start={start} ns={duration} truncated=false '
            f'recording=1 commit=2 scheduled=3 retiring={start+duration+1} cb={tag} {passes}')


def copy(end):
    return record(end-1, 1, 'R80x60:80x60+0+0/0#0,RGBA8Unorm,DontCare@0=1', '0')


class CompositeBudgetTest(unittest.TestCase):
    def test_adjacent_full_loads_require_an_unbroken_version_pair(self):
        def load(target):
            return (f'R80x60:80x60+0+0/0#1:{target},BGRA8Unorm,Private,Load+Store>0+0'
                    '~P80x60;0,0,80,60,a/1/false/false/false/false,2:80x60:8.1.2@0=5')

        first, second = load('1.2.1'), load('1.3.1')
        rows = [copy(10), record(11, 15, first + ' ' + second), copy(30)]
        data = report(rows, '80x60', 1, adjacent=True)
        self.assertEqual(data['adjacent_full_loads'], 1)
        self.assertEqual(data['pair_patterns']['second_single_full_other_source'], 1)
        for other in [load('1.4.1'), load('2.3.1'), load('1.3.2'),
                      second.replace('~P80x60', '~P32x32'), 'C@0=1 ' + second]:
            rows[1] = record(11, 15, first + ' ' + other)
            self.assertEqual(report(rows, '80x60', 1, adjacent=True)['adjacent_full_loads'], 0)
        split = [copy(10), record(11, 5, first), record(17, 5, second), copy(30)]
        self.assertEqual(report(split, '80x60', 1, adjacent=True)['adjacent_full_loads'], 0)

    def test_copy_wait_spans_multiple_intervals_and_unions_overlaps(self):
        def queued(end, scheduled):
            return copy(end).replace('scheduled=3 ', f'scheduled={scheduled} ')

        first = queued(10000000, 3)
        middle = queued(15000001, 10000000)
        last = queued(20000001, 11000000)
        rows = [first, middle, last, last, record(9000000, 4000000, 'a@0=1'),
                record(12000000, 4000000, 'b@0=1'), record(18000000, 5000000, 'c@0=1'),
                record(16000000, 2000000, 'd@0=1', '20000000001'),
                queued(22000000, 10000000).replace('@0=1', '@0=2')]
        result = report(reversed(rows), '80x60', 1)
        self.assertEqual(result['intervals'], 2)
        self.assertEqual(result['copy_waits'], 2)
        self.assertEqual(result['copy_wait_median_ms'], 7)
        self.assertEqual(result['copy_wait_p95_ms'], 8.8)
        self.assertEqual(result['wait_overlap_pct'], 85.71)  # (5 + 7) / (5 + 9)

    def test_zero_wait_has_no_overlap_ratio(self):
        result = report([copy(10), copy(14).replace('scheduled=3 ', 'scheduled=13 ')],
                        '80x60', 1)
        self.assertEqual(result['copy_wait_median_ms'], 0)
        self.assertNotIn('wait_overlap_pct', result)

    def test_queue_order_uses_schedule_and_start(self):
        rows = [copy(10), copy(41).replace('scheduled=3 ', 'scheduled=20 '),
                record(12, 10, 'a@0=1'), record(22, 10, 'b@0=1'),
                record(33, 10, 'c@0=1').replace('scheduled=3 ', 'scheduled=30 ')]
        result = report(rows, '80x60', 1)
        self.assertEqual(result['wait_overlap_pct'], 95)
        self.assertEqual(result['wait_queued_pct'], 50)
        self.assertEqual(result['wait_later_pct'], 35)

    def test_same_image_not_slot_or_recorded_revision(self):
        display = copy(41).replace('scheduled=3 ', 'scheduled=20 ').replace(
            '@0', ';draw,7:80x60:23.99.1@0')
        writes = 'R80x60:80x60+0+0/0#1:23.4.1,BGRA8Unorm,Private,Load+Store@0=1'
        rows = [copy(10), record(16, 9, writes), record(26, 8, writes.replace(
            '#1:23.4', '#7:123.99')), display]
        self.assertEqual(report(rows, '80x60', 1)['wait_same_image_cb_pct'], 25)
        rows.append(display.replace('23.99', '12.99'))
        self.assertNotIn('wait_same_image_cb_pct', report(rows, '80x60', 1))

    def test_full_first_draw_and_following_region(self):
        full = 'R80x60:80x60+0+0/0~P80x60;0,0,80,60,p,5:7x8:1.2.3;1,2,6,7,p@0=1000000'
        lines = [copy(10), record(20, 3000000, full), copy(4000000)]
        result = report(lines, '80x60', 1, (1, 2, 6, 7))
        self.assertEqual(result['region_sources'], {'7x8': 1})
        self.assertEqual(result['region_total_ms'], 1)
        self.assertFalse(report(lines, '80x60', 1, (1, 2, 5, 7))['region_sources'])

    def test_exact_size_and_context(self):
        lines = [copy(10000000), record(15000000, 3000000,
                 'R80x60:80x60+0+0/0~P80x60;x@0=1000000 '
                 'R80x60:8x6+0+0/0~P8x6;x@0=500000 '
                 'R10x10:10x10+0+0/0@0=200000'),
                 record(15000000, 1000000, 'other@0=5', '80000000001'),
                 copy(20000000), copy(20000000)]
        result = report(reversed(lines), '80x60', 1)
        self.assertEqual(result['intervals'], 1)
        self.assertEqual(result['compositor_ms'], 3)
        self.assertEqual(result['median_full_passes'], 1)
        self.assertEqual(result['mean_pass_ms'], {
            'screen_full': 1, 'screen_partial': .5, 'offscreen_10x10': .2})

    def test_straddling_boundaries_and_overlap(self):
        result = report([copy(10000000), copy(20000000), copy(30000000),
                         record(14000000, 9000000, 'a@0=99'),
                         record(15000000, 1000000, 'b@0=99')], '80x60', 1)
        self.assertEqual(result['complete'], 0)
        self.assertEqual(result['compositor_ms'], 4.5)

    def test_incomplete_pass_timing(self):
        for bad in ['a@0=?', 'a@0=101', 'a@0=50 b@0=51', 'none', 'a@0=10 incomplete']:
            result = report([copy(10), record(20, 100, bad), copy(150)], '80x60', 1)
            self.assertEqual(result['complete'], 0)

    def test_missing_copy(self):
        with self.assertRaises(ValueError):
            report([copy(10), copy(20).replace('cb=0 ', 'cb=2 ')], '80x60', 1)
