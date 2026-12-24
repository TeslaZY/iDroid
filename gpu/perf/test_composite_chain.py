# SPDX-License-Identifier: GPL-3.0-or-later
from collections import defaultdict
import unittest

from composite_chain import samples

HEADER = ("m2v-passes start=100 ns=120 truncated=false recording=10 commit=25 "
          "scheduled=40 retiring=230 ")


def example():
    entries = [
        ("2624x1792", 1, ()), ("324x222", 2, (1,)), ("350x248", 3, ()),
        ("350x248", 4, ()), ("2786x1972", 5, (4, 1)), ("2592x1792", 6, (1,)),
        ("2592x1792", 7, (6, 1)), ("2592x1792", 6, (7, 1)), ("2786x1972", 5, (6, 1)),
        ("3840x2160", 8, (5,)),
    ]
    result = []
    for i, (size, dst, reads) in enumerate(entries):
        fmt = "RG16Uint" if 5 <= i <= 7 else "BGRA8Unorm"
        load = "Load+Store>0" if i >= 8 else "Clear+Store>1"
        bindings = "".join(f";1.{j}.0.{src}.{src+20}.32x32" for j, src in enumerate(reads))
        result.append(f"R{size}:0:{dst+20}/0#{dst},{fmt},Private,{load}+0!1{bindings}@0={i+1}")
    return result


class CompositeChainTest(unittest.TestCase):
    def test_single_sequence_and_optional_consumer(self):
        spans = example()
        full = HEADER + " ".join(spans)
        short = HEADER + " ".join(spans[:-1])
        wanted = [(120, tuple(range(1, 10)))]
        self.assertEqual(list(samples([full], True)), wanted)
        self.assertEqual(list(samples([short])), wanted)
        self.assertEqual(list(samples([short], True)), [])
        self.assertEqual(list(samples([full + " " + full[len(HEADER):]])), [])

    def test_require_consecutive_uninterrupted_valid_passes(self):
        spans = example()
        good = HEADER + " ".join(spans)
        gap = HEADER + " ".join(spans[:3] + ["C1x1x1@0=3"] + spans[3:])
        bad = [gap, good.replace("false", "true"), good.replace("@0=3", "@1=3"),
               good.replace("@0=3", "@0=?"), good.replace("120", "42"),
               good.replace("230", "102"), good.replace("324x222", "324x224"),
               good.replace("RG16Uint", "BGRA8Unorm"),
               good.replace("Load+Store>0", "Clear+Store>1"),
               good.replace("#5,", "#9,", 1), good.replace("#7,", "#6,")]
        for case in bad:
            with self.subTest(line=case):
                self.assertEqual(list(samples([case])), [])

    def test_read_requires_resource_and_hazard_identity(self):
        line = HEADER + " ".join(example())
        for changed in (";1.0.0.1.91.", ";1.0.0.3.21.", ";1.0.1.1.21."):
            other = line.replace(";1.0.0.1.21.", changed, 1)
            self.assertEqual(len(list(samples([other]))), 1)
            self.assertEqual(list(samples([other], True)), [])

    def test_split_uses_original_indices_and_requires_consistent_pair(self):
        spans = example()
        spans[1] = spans[1].replace("@0=", "%@0=")
        line = HEADER + "C1x1x1@0=1 " + " ".join(spans)
        for extra in ("", " Z1=1,1", " Z2=2,2", " Z2=1,1 Z2=1,1", " Z2=1,1"):
            split = defaultdict(list)
            self.assertEqual(len(list(samples([line + extra], split=split))), 1)
            self.assertEqual(split[2, "unsplit"], [3])
            self.assertNotIn((1, "unsplit"), split)
            wanted = [1] if extra == " Z2=1,1" else []
            self.assertEqual(split[1, "before"], wanted)
            self.assertEqual(split[1, "after"], wanted)
