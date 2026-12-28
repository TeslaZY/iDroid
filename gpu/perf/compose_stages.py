#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Separate compositor CPU, wake-up latency and completion waits in a scheduler trace.

Report the fastest and slowest parts independently. These are intervals between
two scheduler markers, not individual Metal command buffers. All clocks in ns.
"""

import argparse
from bisect import bisect_right
from pathlib import Path
from statistics import mean

from stall_windows import MS, overlap, replay, scheduler, split_intervals, threads, trace_data


def wake_sources(events, offset, main, roles):
    """Attribute only observed sleeps to their *last hop*, not to an API."""
    last = None
    sleep = []
    for stamp, wake, src, dst, core, state, name in sorted(events):
        t = stamp - offset
        if wake and dst == main and last is not None:
            if last < t:
                sleep.append((last, t, roles.get(src)))
            last = None
        elif not wake:
            if src == main:
                last = t if state & 3 else None
            elif dst == main:
                last = None
    return sleep


def rate_integral(freq, start, end):
    """Return Hz * ns. Do not extend a future sample backwards."""
    i = bisect_right(freq, (start, float('inf'))) - 1
    if i < 0:
        raise ValueError('GPU frequency before activity unknown')
    total = 0
    while i + 1 < len(freq) and freq[i+1][0] < end:
        total += (freq[i+1][0] - start) * freq[i][1]
        i += 1
        start = freq[i][0]
    return total + (end - start) * freq[i][1]


def budget(bounds, cpu, ready, sleeps, active, rates):
    x, y = bounds
    on_cpu = overlap(cpu, x, y)
    runnable = overlap(ready, x, y)
    client = overlap([(a, b) for a, b, role in sleeps if role == 'client'], x, y)
    workers = overlap([(a, b) for a, b, role in sleeps if role == 'ws'], x, y)
    unknown = y - x - on_cpu - runnable - client - workers
    if unknown < 0:
        raise ValueError('overlapping scheduler states')
    busy = overlap(active, x, y)
    cycles = sum(rate_integral(rates, max(a, x), min(b, y))
                 for a, b in active if a < y and b > x)
    return (y-x, on_cpu, runnable, client, workers, unknown, busy,
            cycles / busy if busy else None)


def report(folder, args):
    start, end, _ = replay((folder/'local.input').read_text().splitlines())
    work, freq, events, offset = trace_data(folder/'run.pf', args.uid, args.gpu, args.freq_gpu)
    if not work or work[0][0] > start or work[-1][1] < end:
        raise ValueError('GPU activity trace does not bracket the replay')
    actors = threads(folder/'threads', args.uid)
    marks, waits, cpu, _, _, ready = scheduler(events, offset, actors, start, end, args.wait_ms*MS)
    sleeps = wake_sources(events, offset, actors[0], actors[3])
    cycles = list(split_intervals(marks, waits))
    print(folder.name, len(cycles), 'matched cycles, times in ms')
    print('group n wall on_cpu runnable client_wake ws_wake other UID_busy active_MHz')

    def show(label, items):
        print(label, len(items), *(round(mean(col)/MS, 3) if None not in col else 'n/a'
                                  for col in zip(*items)))

    def measure(bounds):
        return budget(bounds, cpu, ready, sleeps, work, freq)

    show('all', list(map(measure, zip(marks, marks[1:]))))
    if not cycles:
        return
    names = ['prepare', 'wait', 'resume']
    rows = [tuple(map(measure, c)) for c in cycles]
    for name, stage in zip(names, zip(*rows)):
        show(name, stage)
    count = len(rows)//4
    if count:
        for axis in [0, 1]:
            ranked = sorted(rows, key=lambda row: row[axis][0])
            for group, selected in [('fast', ranked[:count]), ('slow', ranked[-count:])]:
                for stage in [0, 1]:
                    show(f'{names[axis]}-{group}/{names[stage]}', [r[stage] for r in selected])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('captures', nargs='+', type=Path)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gpu', type=int, default=0)
    parser.add_argument('--freq-gpu', type=int, required=True)
    parser.add_argument('--wait-ms', type=int, default=8)
    args = parser.parse_args()
    if args.wait_ms <= 0:
        parser.error('positive sleep threshold required')
    for path in args.captures:
        try:
            report(path, args)
        except (ValueError, OSError) as exc:
            parser.error(f'{path}: {exc}')


if __name__ == '__main__':
    main()
