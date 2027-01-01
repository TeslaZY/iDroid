#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

"""Score complete no-recording A/B drags on the same running GPU host."""
import argparse
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean

from calculator_layers import header
from present import presentations
from stall_windows import MS, SECOND, replay


def samples(path, mode):
    before, after = [header(path, label) for label in ('start', 'stop')]
    if (before[0] or after[0] or before[124] or after[124]
            or before[125] != mode or after[125] != mode or before[128] != after[128]):
        raise ValueError(f'{path.name}: expected only the configured scheduling mode')
    if (path/'check.h264').exists():
        raise ValueError(f'{path.name}: recording changes display pacing')
    if 'Thermal Status: 0' not in (path/'temp').read_text() or any(
            line.split(':',1)[1].strip() != '0' for line in (path/'temp').read_text().splitlines()
            if 'Thermal Status:' in line):
        raise ValueError(f'{path.name}: missing or changed thermal status')
    start, stop, inputs = replay((path/'local.input').read_text().splitlines())
    if stop - start != 6*SECOND:
        raise ValueError(f'{path.name}: expected six seconds of input')
    timing = (path/'run.sf').read_text().splitlines()
    periods = {int(row) for row in timing if len(row.split()) == 1}
    _, observed = presentations(timing, allow_period_changes=True)
    if not periods or not observed or observed[0][0] >= start or observed[-1][0] < stop:
        raise ValueError(f'{path.name}: missing presentation timing at a sample boundary')
    frames = [shown for shown, _ in observed if start <= shown < stop]
    if len(frames) < 2:
        raise ValueError(f'{path.name}: not enough frames to measure intervals')
    gaps = [b-a for a,b in zip(frames,frames[1:])]
    seconds = Counter((f-start)//SECOND for f in frames)
    lateness = max(t - (start+(i+1)*SECOND//120) for i,t in enumerate(inputs))/MS
    return periods, [seconds[i] for i in range(6)], gaps, lateness


def describe(name, periods, seconds, gaps, lateness):
    gaps = sorted(gaps)
    refreshes = None
    if len(periods) == 1:
        period, = periods
        refreshes = dict(sorted(Counter((gap+period//2)//period for gap in gaps).items()))
    # Count observed whole seconds instead of extrapolating a fixed frame target.
    print(name, 'sampled panel Hz', sorted(round(SECOND/p, 2) for p in periods), 'FPS', round(mean(seconds), 2),
          'seconds', seconds, 'seconds >=30 FPS', sum(n>=30 for n in seconds),
          'P95/worst ms', round(gaps[ceil(.95*len(gaps))-1]/MS, 2), round(gaps[-1]/MS, 2),
          'refresh intervals', refreshes,
          'max input lateness ms', round(lateness, 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('baseline', type=int)
    parser.add_argument('candidate', type=int)
    args = parser.parse_args()
    names = [f'A{args.baseline}a', f'B{args.candidate}a', f'B{args.candidate}b',
             f'A{args.baseline}b']
    paths = [args.root/name for name in names]
    pids = {(p/'pid').read_text().strip() for p in paths}
    if len(pids) != 1 or not next(iter(pids)).isdigit():
        raise ValueError('requires captures from the same recorded GPU host')
    runs = [samples(path, mode) for path,mode in zip(paths,[args.baseline,args.candidate,
                                                           args.candidate,args.baseline])]
    for name, run in zip(names,runs):
        describe(name,*run)
    for label, a, b in [('baseline',runs[0],runs[3]),('candidate',runs[1],runs[2])]:
        describe(label,a[0]|b[0],a[1]+b[1],a[2]+b[2],max(a[3],b[3]))


if __name__ == '__main__':
    main()
