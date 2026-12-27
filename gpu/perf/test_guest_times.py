# SPDX-License-Identifier: GPL-3.0-or-later
import tempfile
import unittest
from pathlib import Path

from guest_times import ARM, Event, FEATURE, ROW, SIZE, analyze, calibration, load, template

Q = (1 << 40)+3


def event(k, t, *values, pid=1, tid=9):
    return Event(k, t, pid, tid, values+(0,)*(11-len(values)))


def trace(batch=False):
    # Host RAW is guest time + 1000000. Two independent swap anchors.
    host = [event(10, 1, FEATURE, FEATURE), event(2, 2, 1),
            event(1, 1100010, 9, 54, 1099990, 100000, 1100010),
            event(1, 1400010, 10, 55, 1399990, 400000, 1400010),
            event(3, 1110000, 11, 2, 3, 109990),
            event(4, 1120000, 11, 2, 3, 1102000, 1118000, 1105000, 1115000, 1),
            event(12, 1401000, 10, 15, 55), event(34, 1420000, 15, Q, 8),
            event(30, 1500000, Q, 8, 320, 150000, 200000, 210000, 1250000,
                  1260000, 1261000, 1262000, 1280000),
            event(31, 1500100, Q, 8, 400, 55, 399, 403, 0, 1, 1290000, 1300000, 1320000),
            event(32, 1500200, Q, 8, 11000, 3000, 4000, 2, 1),
            event(33, 1310000, Q, 8)]
    guest = [event(40, 150010, Q, 150000)]
    if batch:
        host.append(event(11, 1240000, Q, 320, 1220000, 1220030, 1, 1211000))
    else:
        guest.append(event(41, 230000, Q, 8, 320, 220000, 220030, 0))
    return host, guest


class GuestTimesTest(unittest.TestCase):
    def test_direct(self):
        rows, counts = analyze(*trace())
        self.assertFalse(counts)
        row, = rows
        self.assertEqual([row[k] for k in ('swap', 'resume_to_create', 'encode',
                         'commit_to_publish_min', 'commit_to_publish_max', 'publish_to_take_min',
                         'publish_to_take_max', 'transport_max', 'take_to_stage', 'gate')],
                         [10, 35000, 50000, 20000, 20030, 39860, 40110, 10000, 50000, 18000])

    def test_predicate_rechecks(self):
        h, g = trace()
        h[-2] = event(32, 1500200, Q, 8, 11000, 3000, 4000, 2, 1, 5010, 2000, 3, 1)
        r, = analyze(h, g)[0]
        self.assertEqual((r['control_recheck_ns'], r['lane_recheck_ns'],
                          r['control_rechecks'], r['lane_rechecks']), (5010, 2000, 3, 1))
        self.assertEqual(r['gate'], 18000)

    def test_batch(self):
        rows, _ = analyze(*trace(True))
        r, = rows
        self.assertEqual((r['route'], r['commit_to_publish_min'], r['publish_to_take_max']),
                         ('batch', 19890, 40000))

    def test_no_timer_by_proximity(self):
        host, guest = trace()
        guest[0] = event(40, 150010, Q, 150000, tid=19)
        self.assertNotIn('resume_to_create', analyze(host, guest)[0][0])

    def test_extra_timer(self):
        h, g = trace()
        h.append(h[5])
        self.assertNotIn('resume_to_create', analyze(h, g)[0][0])

    def test_no_wait(self):
        h, g = trace()
        h[5] = event(4, 1120000, 11, 2, 3, 1102000, 1118000)
        self.assertNotIn('resume_to_create', analyze(h, g)[0][0])

    def test_mismatched_timer_generation(self):
        h, g = trace()
        h[4] = event(3, 1110000, 11, 3, 3, 109990)
        self.assertNotIn('resume_to_create', analyze(h, g)[0][0])

    def test_no_nearest_producer(self):
        h, g = trace(True)
        h[-1] = event(11, 1240000, Q, 321, 1220000, 1220030, 1, 1211000)
        self.assertNotIn('route', analyze(h, g)[0][0])

    def test_collision(self):
        h, g = trace(True)
        g.append(trace()[1][-1])
        self.assertNotIn('route', analyze(h, g)[0][0])

    def test_missing_anchors(self):
        h, g = trace()
        del h[2]
        r = analyze(h, g)[0][0]
        self.assertEqual(r['encode'], 50000)
        self.assertNotIn('route', r)

    def test_disagreeing_clocks(self):
        self.assertIsNone(calibration([(100, 110, 130), (300, 50100, 50120)], 150))

    def test_no_feature(self):
        h, g = trace()
        h[0] = event(10, 1, FEATURE, 0)
        with self.assertRaises(ValueError):
            analyze(h, g)

    def test_missing_stamp(self):
        h, g = trace()
        h[8] = event(30, 1500000, Q, 8, 320)
        with self.assertRaises(ValueError):
            analyze(h, g)

    def test_binary_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            parsed = []
            for name, events in zip(('h', 'g'), trace()):
                path = Path(d)/name
                template(path)
                with path.open('r+b') as f:
                    f.write(ROW.pack(len(events), ARM, *([0]*14)))
                    for i, e in enumerate(events, 1):
                        f.write(ROW.pack(i, e.k, e.at, e.pid, e.tid, *e.v))
                parsed.append(load(path))
            self.assertEqual(analyze(*parsed)[0][0]['route'], 'direct')

    def test_refuse_truncated_or_changing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'h'
            for n, state in [(1, ARM), (1, ARM+1), (SIZE//128, ARM)]:
                with p.open('wb') as f:
                    f.write(ROW.pack(n, state, *([0]*14)))
                    f.truncate(SIZE)
                with self.assertRaises(ValueError):
                    load(p)
