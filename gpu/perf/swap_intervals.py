#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare a single --trace-frames session with one stationary-rate drag capture.

The first latency snapshot precedes motion. Match time windows, not individual
SurfaceFlinger buffers: there is no common frame ID in these two logs.
"""

import argparse
import math
import re
import statistics
from typing import NamedTuple

from present import frames, report


class Present(NamedTuple):
    swap: int
    seq: int
    start: int
    posted: int
    notified: int
    end: int


def window(lines, duration, trim):
    period, times = frames(lines)
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    split = next((i for i in range(first + 1, len(lines)) if len(lines[i].split()) == 1), None)
    if split is None:
        raise ValueError("missing latency snapshots after the baseline")
    # Remove all previous presentations including duplicates of old buffers.
    baseline = [int(row[1]) for row in map(str.split, lines[:split])
                if len(row) == 3 and 0 < int(row[1]) < 2**63 - 1]
    cutoff = max(baseline, default=0)
    new = [t for t in times if t > cutoff]
    if not new or not 0 <= 2 * trim < duration:
        raise ValueError("no new frames or invalid trim")
    start = new[0] + round(trim * 1e9)
    stop = new[0] + round((duration - trim) * 1e9)
    shown = [t for t in new if start <= t <= stop]
    if len(shown) < 2:
        raise ValueError("too few frames in measurement window")
    return period, shown, start, stop


def requests(lines, start, stop):
    rows = []
    for line in lines:
        if 'frame: op=' not in line:
            continue
        fields = dict(re.findall(r'(\w+)=([^\s]+)', line))
        swap = int(fields['swap_ns'])
        if not start <= swap <= stop:
            continue
        stamps = list(map(int, fields['ns'].split(',')))
        seq = int(fields['seq'])
        if (fields['op'] != 'present' or fields['state'] != 'drawn' or int(fields['result'], 0)
                or len(stamps) != 7 or stamps != sorted(stamps) or stamps[0] < swap
                or seq <= 0 or (rows and (seq <= rows[-1].seq or swap <= rows[-1].swap))):
            raise ValueError("need ordered, successful standalone presents from one session")
        rows.append(Present(swap, seq, stamps[0], stamps[3], stamps[4], stamps[6]))
    if len(rows) < 2:
        raise ValueError("too few matching presents")
    return rows


def intervals(rows):
    for a, b in zip(rows, rows[1:]):
        # End can follow the next SwapEnd. Preserve the signed overlap.
        yield (b.swap - a.swap, a.start - a.swap, a.posted - a.start,
               a.notified - a.posted, a.end - a.notified, b.swap - a.end)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('latency', type=argparse.FileType('r'))
    cli.add_argument('trace', type=argparse.FileType('r'))
    cli.add_argument('--duration', type=float, required=True, help='drag duration in seconds')
    cli.add_argument('--trim', type=float, default=0.5, help='seconds trimmed at each end')
    args = cli.parse_args()
    try:
        period, shown, start, stop = window(args.latency.readlines(), args.duration, args.trim)
        rows = requests(args.trace, start, stop)
    except (KeyError, ValueError) as exc:
        cli.error(str(exc))
    report(period, shown)
    print(f'{len(rows)} traced presents, {len(rows)-1} complete intervals')
    labels = ['swap interval', 'swap to host', 'host to post', 'post to drawn notification',
              'notification to end', 'end to next swap (signed)']
    for label, values in zip(labels, zip(*intervals(rows))):
        p95 = sorted(values)[math.ceil(.95 * len(values)) - 1]
        print(f'{label}: mean {statistics.mean(values)/1e6:.3f} ms, p95 {p95/1e6:.3f} ms')


if __name__ == '__main__':
    main()
