#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure one recurring QQ Music composition sequence in M2V_TRACE_PASSES logs.

Match consecutive passes in a single command buffer. An interval includes dependencies.
Do not infer shader cost, image identity between buffers, or displayed FPS from it.
"""

import argparse
from collections import defaultdict
from math import ceil
from pathlib import Path
import re
from statistics import median

from pass_times import HEADER

SIZES = ("2624x1792", "324x222", "350x248", "350x248", "2786x1972",
         "2592x1792", "2592x1792", "2592x1792", "2786x1972")
COLOR = re.compile(r"R(\d+x\d+)(?::[01]:(\d+))?/0#(\d+),(BGRA8Unorm|RG16Uint),Private,"
                   r"(Clear\+Store>1|Load\+Store>0)\+0([^@/~]*)@0=(\d+)")
# Optional draw-use trace: table.slot.writes.resource.hazard.widthxheight
READ = re.compile(r";\d+\.\d+\.0\.(\d+)\.(\d+)\.\d+x\d+")
EDGES = ((0, 1), (3, 4), (0, 4), (0, 5), (5, 6), (0, 6),
         (6, 7), (0, 7), (7, 8), (0, 8), (8, 9))


def match_chain(tokens, verify_reads=False):
    """Return per-pass ns. Optional 10th consumer verifies the recorded texture bindings."""
    length = len(SIZES)
    if len(tokens) < length + int(verify_reads):
        return None
    rows = [COLOR.fullmatch(token) for token in tokens[:length + int(verify_reads)]]
    for i, size in enumerate(SIZES):
        row = rows[i]
        if not row or row[1] != size or (row[4] == "RG16Uint") != (5 <= i <= 7):
            return None
        if row[5].startswith("Load") != (i == 8):
            return None
    # Same destination for the two large color passes and alternating RG slots.
    ids = [row.group(3, 2) for row in rows[:length]]
    if ids[4] != ids[8] or ids[5] != ids[7] or ids[5][0] == ids[6][0]:
        return None
    if verify_reads:
        if not rows[9] or rows[9][1] != "3840x2160" or rows[9][4] != "BGRA8Unorm":
            return None
        if any(ids[src] not in READ.findall(rows[dst][6]) for src, dst in EDGES):
            return None
    return tuple(int(row[7]) for row in rows[:length])


def samples(lines, verify_reads=False, split=None):
    """Require one chain per buffer. Keep nonmatching spans in place, including dispatches."""
    for line in lines:
        header = HEADER.search(line)
        if not header or header[3] != "false" or "?" in header.group(1, 2):
            continue
        start, elapsed, recording, commit, scheduled, retiring = map(int, header.group(1, 2, 4, 5, 6, 7))
        if not (0 < recording <= commit <= scheduled <= start < start + elapsed <= retiring):
            continue
        tokens = line[header.end():].split()
        hits = []
        for i, token in enumerate(tokens):
            if token.startswith("R2624x1792"):
                hit = match_chain(tokens[i:i+10], verify_reads)
                if hit:
                    hits.append((i, hit))
        if len(hits) != 1:
            continue
        index, durations = hits[0]
        if sum(durations) > elapsed:
            continue
        if split is not None:
            collect_markers(tokens, index, durations, split)
        yield elapsed, durations


MARKER = re.compile(r"Z(\d+)=(\d+),(\d+)")


def collect_markers(tokens, first, durations, split):
    """Original zero-based span index. Never treat a missing query as zero preparation."""
    markers = {}
    for token in tokens:
        m = MARKER.fullmatch(token)
        if m:
            i, pre, post = map(int, m.groups())
            markers[i] = None if i in markers else (pre, post)
    for offset, elapsed in enumerate(durations):
        i = first + offset
        label = COLOR.fullmatch(tokens[i])[6]
        if "%" in label:
            parts = markers.get(i)
            if parts and sum(parts) == elapsed:
                split[offset, "before"].append(parts[0])
                split[offset, "after"].append(parts[1])
        elif "!" in label and i not in markers:
            split[offset, "unsplit"].append(elapsed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--verify-reads", action="store_true", help="require draw-use bindings")
    parser.add_argument("--split", action="store_true", help="read ChainInfo pre-render markers")
    args = parser.parse_args()
    for path in args.logs:
        split = defaultdict(list) if args.split else None
        with path.open(errors="replace") as stream:
            rows = list(samples(stream, args.verify_reads, split))
        print(path.name, "matched", len(rows))
        if not rows:
            continue
        spans, chains = zip(*rows)
        columns = list(zip(*chains)) + [list(map(sum, chains)), spans]
        print("index label median_ms p90_ms share_of_selected_buffers")
        for i, (label, values) in enumerate(zip((*SIZES, "chain", "buffer"), columns)):
            p90 = sorted(values)[ceil(0.9 * len(values)) - 1]
            print(i, label, f"{median(values)/1e6:.3f} {p90/1e6:.3f} {sum(values)/sum(spans):.2%}")
        if split:
            print("index label zone samples median_ms")
            for (i, zone), values in sorted(split.items()):
                print(i, SIZES[i], zone, len(values), f"{median(values)/1e6:.6f}")


if __name__ == "__main__":
    main()
