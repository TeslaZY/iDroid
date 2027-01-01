#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit nine-pass composition in image revision traces, independent of target sizes.

A color target carries slot:image.revision.ownership and each bound fragment
texture carries slot:WxH:image.revision.ownership. Only compare a producer to
readers within one command buffer. The revision counts recorded writes, never
pixel equality. Clocks, allocation numbers and bindings are local to one boot.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from statistics import median

from composite_chain import EDGES
from pass_times import HEADER

REV = r"([1-9]\d*\.\d+\.[123])"
COLOR = re.compile(
    r"R(\d+x\d+):\d+x\d+\+\d+\+\d+/0#\d+:" + REV +
    r",(BGRA8Unorm|RG16Uint),Private,(Clear\+Store>1|Load\+Store>0)\+0"
    r"(?:~Q\d+x\d+-[01]-[01]-[01])?(?:~P\d+x\d+)?((?:;[^@;]+)+)@0=(\d+)"
)
SOURCE = re.compile(r"\d+:\d+x\d+:" + REV)
# A state digest, optional indexed geometry and shader slot metadata. B records
# only an object, offset and stride, never evidence that the bytes are constant.
DRAW = re.compile(
    r"\d+,\d+,\d+,\d+,[0-9a-f]+/\d+/false/false/false/false"
    r"(?:/[01]\.[0-9a-f]+(?:\.J\d+_-?\d+_\d+_\d+_[24])?"
    r"(?:\.\d+_\d+_(?:B\d+_\d+_\d+|I\d+_\d+_[0-9a-f]+|X))*"
    r"(?:\.T\d+_\d+_[01]_[01]_\d+)*)?"
)
# Include both blur inputs even when their temporary descriptor slots are recycled.
LINKS = EDGES + ((1, 2), (2, 3))


@dataclass(frozen=True)
class Pass:
    size: str
    target: tuple
    sources: tuple
    elapsed: int
    draws: tuple = ()
    loads: bool = False


def revision(value):
    return tuple(map(int, value.split(".")))


def decode(token, step):
    row = COLOR.fullmatch(token)
    if not row or (row[3] == "RG16Uint") != (5 <= step <= 7):
        return None
    loads = row[4].startswith("Load")
    if step not in (3, 9) and loads != (step == 8):
        return None
    reads, draws = [], []
    for draw in row[5][1:].split(";"):
        fields = draw.split(",")
        state = ",".join(fields[:5])
        if not DRAW.fullmatch(state):
            return None
        draws.append(state)
        for field in fields[5:]:
            source = SOURCE.fullmatch(field)
            if not source:
                return None
            reads.append(revision(source[1]))
    return Pass(row[1], revision(row[2]), tuple(reads), int(row[6]), tuple(draws), loads)


def match(tokens):
    if len(tokens) != 10:
        return None
    rows = [decode(token, i) for i, token in enumerate(tokens)]
    if not all(rows) or not rows[0].sources:
        return None
    if any(rows[a].target not in rows[b].sources for a, b in LINKS):
        return None
    # The return blur can load the downsample image. Require the very
    # next revision of that allocation as well as the usual input edges.
    updates = [(4, 8), (5, 7)]
    if rows[3].loads:
        updates.append((1, 3))
    for a, b in updates:
        image, version, owner = rows[a].target
        if rows[b].target != (image, version + 1, owner):
            return None
    if rows[5].target[0] == rows[6].target[0]:
        return None
    return rows[:9]


def samples(lines):
    for line in lines:
        hdr = HEADER.search(line)
        if not hdr or hdr[3] != "false" or "?" in hdr.group(1, 2):
            continue
        start, ns, recording, commit, scheduled, retiring = map(int, hdr.group(1, 2, 4, 5, 6, 7))
        if not 0 < recording <= commit <= scheduled <= start < start + ns <= retiring:
            continue
        tokens = line[hdr.end():].split()
        # Never remove a missing, interrupted or unrelated pass from the sequence.
        hits = []
        for i in range(len(tokens) - 9):
            if ",RG16Uint," not in tokens[i + 5]:
                continue
            chain = match(tokens[i:i + 10])
            if chain and sum(row.elapsed for row in chain) <= ns:
                hits.append(chain)
        if len(hits) == 1:
            yield hits[0]


def report(lines):
    groups = defaultdict(list)
    for seq in samples(lines):
        groups[seq[0].size, seq[8].size, seq[3].loads].append(seq)
    for (base, outline, loads), group in sorted(groups.items()):
        cost = median(sum(p.elapsed for p in chain) for chain in group)
        inputs = {seq[0].sources for seq in group}
        uncertain = sum(any(src[2] != 1 for src in seq[0].sources) for seq in group)
        outputs = [len({s[i].target for s in group}) for i in range(9)]
        bound = sum(any("_B" in draw for draw in s[0].draws) for s in group)
        states = len({s[0].draws for s in group})
        stages = [median(seq[i].elapsed for seq in group) / 1e6 for i in range(9)]
        yield (f"{base} -> {outline} count={len(group)} median_ms={cost/1e6:.3f} "
               f"blur_return={'load' if loads else 'clear'} "
               f"base_input_sets={len(inputs)} heap_or_external={uncertain} "
               f"base_draw_records={states} base_with_buffer_refs={bound} "
               f"stage_medians_ms={','.join(f'{t:.3f}' for t in stages)} "
               f"distinct_outputs={','.join(map(str, outputs))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    for path in parser.parse_args().logs:
        with path.open(errors="replace") as source:
            print(path.name, *(list(report(source)) or ["no verified chains"]), sep="\n  ")
