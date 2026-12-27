# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from buffer_detail import Event
from vertex_rejections import decode, records


def decision(stage, cause, at, old=32, version=1):
    return Event(62, 1, 1, (91, 1, 0, int(stage == 0), 0, 6, stage, cause,
                            at, 5, 0, (old << 32) | version))


class VertexRejections(unittest.TestCase):
    def test_legacy_never_infers_an_opcode_or_gate(self):
        old = Event(62, 1, 1, (91, 1, 0, 0, 0, 6) + (0,) * 6)
        v = decode(old)
        self.assertEqual(v["reason"], "no-read-unknown")
        self.assertIsNone(v["old_gates"])
        self.assertIsNone(v["pipeline"])

    def test_zero_slots_can_have_different_causes(self):
        for event, expected in [
            (decision(1, 32, 0), "shader-pulled"),
            (decision(2, 133, 527), "spirv-op-133"),
            (decision(3, 1, 0), "viewport"),
            (decision(4, 1, 0), "index-unavailable"),
            (decision(0, 0, 0), "accepted"),
        ]:
            v = decode(event)
            self.assertEqual(v["old_gates"], "fixed-binding")
            self.assertEqual(v["reason"], expected)
        with self.assertRaises(ValueError):
            decode(decision(2, 17, 1, version=2))

    def test_pair_by_pass_and_draw_only(self):
        event = decision(2, 133, 527)
        r = dict(is_display=True, present_key=4, tag=91, queue=3, command=2, seq=10,
                 frame_first=9, index=22, surface=4, pixels=16, full_preload=True,
                 draws=[(11, 4103, (0, 0, 4, 4))], reach=(0, 0, 4, 4))
        out = list(records({62: [event]}, [dict(r, tag=92), dict(r, present_key=None), r]))
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["index"], out[0]["location"]), (22, 527))
        with self.assertRaises(ValueError):
            list(records({62: [event, event]}, [r]))
