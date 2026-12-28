#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check an isolated, alternating BGRA seed replay against the device frequency trace.

Use one tagged render per CB, no other encoders. A pair is two adjacent draws
of the same workload in either order. Do not use this to match desktop frames.
"""

import argparse
from collections import defaultdict
from pathlib import Path
import re
from statistics import mean, median

from command_stages import fixed_rate
from stall_windows import trace_data


SPAN = re.compile(
    r"m2v-passes start=(\d+) ns=(\d+) truncated=false recording=\d+ commit=\d+ "
    r"scheduled=\d+ retiring=\d+ (R(\d+x\d+)/\S+,BGRA8Unorm,\S+,Load\+Store>[^\s^]+)"
    r"\^([DL]):0:0:(\d+x\d+)@(\d+)=(\d+)"
)


def spans(lines):
    """Reject partial logs instead of shifting later pairs by one pass."""
    end = 0
    for line in lines:
        if "m2v-passes " not in line:
            continue
        match = SPAN.fullmatch(line.strip())
        if not match:
            raise ValueError("expected one fully timed, full-size BGRA render per command")
        start, duration, label, extent, mode, area, interrupts, ns = match.groups()
        start, duration, ns = map(int, (start, duration, ns))
        if start < end or area != extent or not 0 < ns <= duration:
            raise ValueError("invalid interval or incomplete coverage")
        end = start + duration
        yield start, end, (label, interrupts), mode, ns


def pairs(draws, freq):
    if not draws or len(draws) % 2:
        raise ValueError("expected complete pairs")
    for first, second in zip(draws[::2], draws[1::2]):
        if first[2] != second[2] or first[3] == second[3]:
            raise ValueError("need one L and one D with identical shape and interruptions")
        rate = fixed_rate(freq, first[0], second[1])
        baseline, candidate = (first, second) if first[3] == 'L' else (second, first)
        yield rate, baseline[4], candidate[4]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('trace', type=Path)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--clock-gpu', type=int, default=1)
    parser.add_argument('--skip', type=int, default=0)
    parser.add_argument('--count', type=int, required=True)
    args = parser.parse_args()
    draws = list(spans(args.log.read_text().splitlines()))
    if args.skip < 0 or args.count <= 0 or args.skip + args.count > len(draws):
        parser.error("timing window outside captured draws")
    runs, freq, _, _ = trace_data(args.trace, args.uid, 0, args.clock_gpu)
    window = draws[args.skip:args.skip + args.count]
    if not all(any(x < end and start < y for x, y in runs) for start, end, *_ in window):
        parser.error("GPU work does not overlap every sampled command")
    groups = defaultdict(list)
    for hz, native, seed in pairs(window, freq):
        item = native / 1e6, seed / 1e6
        groups['all'].append(item)
        if hz:
            groups['fixed'].append(item)
            groups[str(hz)].append(item)
    print('Hz pairs native_ms seed_ms saved_mean_ms saved_median_ms faster')
    for key, items in groups.items():
        a, b = zip(*items)
        diff = [x-y for x, y in items]
        print(key, len(diff), *(round(v, 4) for v in (mean(a), mean(b), mean(diff), median(diff))),
              sum(d > 0 for d in diff))


if __name__ == '__main__':
    main()
