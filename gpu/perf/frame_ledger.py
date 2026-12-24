#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Export host presents and, optionally, nearby reims late-show observations.

Only the host stages carry the request sequence. The reims clock includes
suspend. Supply a measured BOOTTIME - MONOTONIC offset from the same boot,
stable throughout the recording. Never join by surface ID or log line order.
"""

import argparse
from bisect import bisect_left, bisect_right
import csv
import re
import sys
from pathlib import Path

FRAME = re.compile(
    r"frame: op=present surface=([1-9]\d*) swap_ns=(\d+) wait=0:0 release=0:0 "
    r"seq=([1-9]\d*) state=(drawn|pending) result=0 ns=((?:\d+,){6}\d+)\b"
)
LATE = re.compile(r"a present shown late, (\d+) us after its take .*?in us: its take (\d+)\b")
STAGES = ("start", "ready", "locked", "posted", "notified", "returned", "end")
FIELDS = ["capture", "seq", "surface", "state", "swap_ns"] + [s + "_ns" for s in STAGES] + [
    "swap_to_host_ms", "host_to_post_ms", "post_to_notice_or_timeout_ms", "return_ms",
    "late_take_candidate_ns", "take_to_show_candidate_ms", "show_to_notice_candidate_ms",
]


def ledger(lines, capture, offset=None):
    frames = []
    observations = []
    seen = set()
    for line in lines:
        match = FRAME.search(line)
        if match:
            surface, swap, seq, state, stamps = match.groups()
            stages = tuple(map(int, stamps.split(",")))
            if not int(swap) or not min(stages) or sorted(stages) != list(stages) or int(swap) > stages[0]:
                raise ValueError(f"{capture}: invalid monotonic stamps for {seq}")
            if seq in seen:
                raise ValueError(f"{capture}: repeated sequence {seq}, split recordings by boot")
            seen.add(seq)
            frames.append((seq, surface, state, int(swap), stages))
        if offset is not None and (m := LATE.search(line)):
            observations.append((int(m[2]) * 1000 - offset, int(m[1]) * 1000))
    observations.sort()
    takes = [t for t, _ in observations]
    for i, (seq, surface, state, swap, stages) in enumerate(frames):
        start, _, _, post, notice, _, end = stages
        row = [capture, seq, surface, state, swap, *stages]
        row.extend(dt / 1e6 for dt in (start - swap, post - start, notice - post, end - notice))
        # A diagnostic association, never proof of identity. The previous request
        # could have timed out and reached the consumer late. Reject such neighbors.
        extra = ["", "", ""]
        lo, hi = bisect_left(takes, post), bisect_right(takes, notice)
        if (hi == lo + 1 and i and frames[i-1][2] == "drawn"
                and frames[i-1][4][-1] <= start
                and (i + 1 == len(frames) or frames[i+1][4][0] >= end)):
            take, wait = observations[lo]
            residual = notice - take - wait
            if state == "pending" or residual >= 0:
                extra = [take, wait / 1e6, residual / 1e6 if state == "drawn" else ""]
        yield row + extra


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offset-ns", type=int)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    writer = csv.writer(sys.stdout)
    writer.writerow(FIELDS)
    for path in args.logs:
        with path.open(errors="replace") as stream:
            rows = list(ledger(stream, path.stem, args.offset_ns))
        if not rows:
            parser.error(f"{path}: no successful eventless presents in --trace-frames log")
        writer.writerows(rows)


if __name__ == "__main__":
    main()
