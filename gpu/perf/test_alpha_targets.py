# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from alpha_targets import analyze
from guest_times import Event


def sample(height=32):
    def event(k, *v):
        return Event(k, 0, 1, 2, v)

    return [
        event(46, 11, 2, 90, 0, 0, 92, height, 80),
        event(47, 11, 90, 0, 2, 1, 0),
        event(46, 11, 3, 91, 0, 0, 92, 32, 1),
        event(42, 7, 12, 11),
        event(43, 11, 1, 12, 0),
        event(46, 12, 2, 92, 92, 3, 3408, 2272, 80),
        event(47, 12, 92, 0, 1, 1, 0),
        event(46, 12, 3, 90, 0, 0, 92, height, 80),
        event(42, 7, 13, 12),
        event(43, 12, 1, 13, 0),
    ]


class AlphaTargets(unittest.TestCase):
    groups = [(7, 12, 2)]

    def test_binding_in_next_submission(self):
        result = analyze(sample(), self.groups)
        self.assertEqual(result['groups'], {(1, 2944, (0, 1), 1, 0): 1})
        self.assertEqual(result['output_mentions'], {(1, 1): 1})

    def test_same_source_taller_target(self):
        result = analyze(sample(34), self.groups)
        self.assertEqual(result['target_minus_source'], {(0, 2): 1})
        self.assertEqual(result['outputs'], 0)

    def test_self_binding_and_later_clear(self):
        events = sample()
        events[8:8] = [Event(47, 0, 1, 2, (12, 92, 0, 2, 1, 0)),
                       Event(46, 0, 1, 2, (12, 3, 92, 92, 3, 3408, 2272, 80))]
        self.assertEqual(analyze(events, self.groups)['adjacent_writes'],
                         {((3408, 2272), 2, True): 1})

    def test_missing_binding_stays_ambiguous(self):
        events = sample()
        del events[7]
        self.assertEqual(analyze(events, self.groups)['groups'], {(1, 2944, (0, 0), 0, 1): 1})

    def test_reject_incomplete_or_ambiguous(self):
        events = sample()
        for bad in [events[:-1], events + [events[3]], events + [events[-1]],
                    events + [Event(46, 0, 1, 2, (12, 3, 90, 0, 0, 92, 34, 80))]]:
            with self.assertRaises(ValueError):
                analyze(bad, self.groups)
