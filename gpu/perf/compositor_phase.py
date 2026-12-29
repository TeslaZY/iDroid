#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Predict the end of an already identified two-hop compositor sleep.

Fit the peer pair and circular phase on one run only. Use a display timestamp
strictly before sleep and the captured input emission times as separate anchors.
Conditioning on the wake path cannot predict which sleeps will use that path.
"""
import argparse
from bisect import bisect_right
from collections import defaultdict
from math import atan2, cos, pi, sin
from pathlib import Path
from statistics import mean

from ordered_updates import times, wake_chains
from stall_windows import MS, replay, scheduler, split_intervals, threads, trace_data


def model(samples, reference, hz):
    period = 1e9 / hz
    x = [(row[1]-row[reference])*2*pi/period for row in samples]
    if not x:
        raise ValueError('missing training interval')
    phase = atan2(mean(map(sin, x)), mean(map(cos, x))) * period/(2*pi)

    def error(row):
        start, stop = row[:2]
        anchor = row[reference]
        if not anchor < start < stop:
            raise ValueError('reference must precede sleep')
        return (stop-start-(phase-(start-anchor)) % period)/MS

    return phase/MS, error


def read(path):
    lines = (path/'local.input').read_text().splitlines()
    begin, end, _ = replay(lines)
    inputs = [int(x.split()[1]) for x in lines[1:]]
    glass = times((path/'run.sf').read_text().splitlines())
    uid = int((path/'uid').read_text())
    actors = threads(path/'threads', uid)
    _, _, events, offset = trace_data(path/'run.pf', uid, 0, 1)
    marks, waits, *_ = scheduler(events, offset, actors, begin, end, 4*MS)
    pieces = list(split_intervals(marks, waits))
    starts = [x[0][0] for x in pieces]
    main, _, _, roles = actors
    pairs = defaultdict(list)
    history = defaultdict(list)
    for stamp, waking, _, dst, *_ in sorted(events):
        if roles.get(dst) == 'ws':
            history[dst, waking].append(stamp-offset)
    for left, right, chain in wake_chains(events, offset, main):
        i = bisect_right(starts, left)-1
        if i < 0 or right > pieces[i][0][1] or len(chain) < 2:
            continue
        second, first = chain[:2]
        if any(roles.get(t) != 'ws' or t == main for t in (first, second)):
            continue
        a, b = bisect_right(glass, left-1), bisect_right(inputs, left-1)
        if not a or not b:
            continue
        # Split only when both worker wakes and both switches in are present.
        cuts = []
        for thread in (first, second):
            for waking in (True, False):
                ts = history[thread, waking]
                j = bisect_right(ts, right)
                if j:
                    cuts.append(ts[j-1])
        hops = None
        if len(cuts) == 4 and left <= cuts[0] and cuts == sorted(cuts):
            hops = ((cuts[0]-left)/MS, (right-cuts[0])/MS)
        pairs[first, second].append((left, right, glass[a-1], inputs[b-1], hops))
    return main, pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    root = parser.parse_args().root
    paths = [root/name for name in ('A5a', 'B6a', 'B6b', 'A5b')]
    if len({(p/'pid').read_text().strip() for p in paths}) != 1:
        raise ValueError('changed host')
    ws, training = read(paths[0])
    pair = max(training, key=lambda k: sum(b-a for a, b, *_ in training[k]))
    samples = training[pair]
    print('training count', len(samples))
    test = []
    for path in paths[1:]:
        current, pairs = read(path)
        if current != ws or pair not in pairs:
            raise ValueError('changed compositor or missing chain')
        test.extend(pairs[pair])
        hops = [x[-1] for x in pairs[pair] if x[-1] is not None]
        print(path.name, len(pairs[pair]), 'split', len(hops),
              'mean before first wake / after ms', *(round(mean(c), 4) for c in zip(*hops)))
    for reference, hz in [(2, 120), (3, 120), (2, 240)]:
        phase, error = model(samples, reference, hz)
        long = [row for row in test if row[1]-row[0] >= MS]
        print('display' if reference == 2 else 'input', hz, round(phase, 4),
              'within 0.5 ms', sum(abs(error(r)) < .5 for r in test), '/', len(test),
              'long', sum(abs(error(r)) < .5 for r in long), '/', len(long))


if __name__ == '__main__':
    main()
