#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline S12 lane experiment: distinguish GPU completion and display wake chains."""
import argparse
from math import ceil
import struct
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from pass_rects import capture, present_edges, render_rows
from science_groups import chains
from stall_windows import MS, overlap, replay, scheduler, split_intervals, threads, trace_data


def segments(path):
    g = capture(path)
    decisions = {(e.v[1], e.v[0]): e.v[2] for e in g[72]}
    if len(decisions) != len(g[72]):
        raise ValueError('multiple split decisions per command')
    presented = {e.v[0] for e in g[36]}
    rows = defaultdict(list)
    errors = []
    for row in render_rows(g, errors=errors):
        rows[row['queue'], row['seq']].append(row)
    edges = present_edges(g)
    keys = sorted(edges)
    for (prev, a), (q, b) in zip(keys, keys[1:]):
        if q != prev or b-a != 3 or edges[q, b]['present_key'] not in presented:
            continue
        first, second, third = [rows[q, s] for s in range(a+1, b+1)]
        targets = [second[i] for i in chains(second)]
        if not targets or not first or not third:
            continue
        page = targets[0]['target']
        if any(not any(r['target'] == page for r in group) for group in (first, third)):
            continue
        if any(not r['pixels'] or r['gpu_ns'] is None for r in targets):
            continue
        yield (tuple(decisions.get((q, s)) for s in range(a+1, b+1)),
               sum(not r['full_preload'] for r in targets),
               sum(r['pixels'] for r in targets),
               sum(r['gpu_ns'] for r in targets)/MS,
               (max(r['part_gpu_end'] for r in second)-min(r['part_gpu_start'] for r in second))/MS)


def wake_chains(events, offset, main):
    """Keep only uninterrupted wake-to-run hops inside one sleep, not IPC identity."""
    stopped, pending, running = {}, {}, {}
    for stamp, waking, src, dst, core, state, _ in sorted(events):
        t = stamp-offset
        if not waking:
            if src:
                running.pop(src, None)
                if state & 3:
                    stopped[src] = t
            if dst:
                running[dst] = core, pending.pop(dst, ())
                stopped.pop(dst, None)
            continue
        if dst not in stopped or dst in pending:
            continue
        left = stopped[dst]
        caller = running.get(src)
        if not caller or caller[0] != core or t <= left:
            pending[dst] = ()
            continue
        chain = ((t, src),) + caller[1][:5]
        pending[dst] = chain
        if dst == main:
            yield left, t, tuple(tid for when, tid in chain if when >= left)


def times(lines):
    """First actual panel presentation for each ready buffer."""
    first = {}
    for line in lines:
        row = [int(t) for t in line.split()]
        if len(row) == 3 and 0 < min(row) and max(row) < 2**63-1:
            _, show, ready = row
            first[ready] = min(first.get(ready, show), show)
    return sorted(set(first.values()))


def delivered(path, mode):
    """Use the motion interval only, excluding resets and capture overhead."""
    def header(which):
        return struct.unpack('<2048Q', (path/f'{which}.bin').read_bytes())
    a, b = header('start'), header('stop')
    if a[0] or b[0] or a[125] != mode or b[125] != mode or a[128] != b[128]:
        raise ValueError('wrong arm or instrumented interval')
    lines = (path/'local.input').read_text().splitlines()
    if len(lines) != 721:
        raise ValueError('expected six seconds of 120 Hz input')
    start = int(lines[0])
    stop = start + 6_000_000_000
    rows = (path/'run.sf').read_text().splitlines()
    stamps = times(rows)
    if not stamps or stamps[0] > start or stamps[-1] < stop:
        raise ValueError('incomplete panel coverage')
    moving = [t for t in stamps if start <= t < stop]
    if len(moving) < 2:
        raise ValueError('insufficient frames')
    return len(moving), [(y-x)/MS for x, y in zip(moving, moving[1:])]


def trace(path):
    uid = int((path/'uid').read_text())
    actors = threads(path/'threads', uid)
    ws, _, _, roles = actors
    for line in (path/'threads').read_text().splitlines():
        owner, _, tid, name = line.split(None, 3)
        if owner == str(uid) and name.strip('[]') in ('display-glass', 'libidroidrelay.'):
            roles[int(tid)] = name.strip('[]')
    start, stop, _ = replay((path/'local.input').read_text().splitlines())
    _, _, events, offset = trace_data(path/'run.pf', uid, 0, 1)
    marks, waits, cpu, *_ = scheduler(events, offset, actors, start, stop, 4*MS)
    cycles = list(split_intervals(marks, waits))
    starts = [a for (a, _), _, _ in cycles]
    shown = times((path/'run.sf').read_text().splitlines())
    if not starts or not shown or shown[0] > start or shown[-1] < stop:
        raise ValueError('incomplete capture')
    glass = ('ws', 'ws', 'client', 'display-link', 'libidroidrelay.', 'display-glass')
    cost, edges, crossings = Counter(), Counter(), Counter()
    for left, t, chain in wake_chains(events, offset, ws):
        i = bisect_right(starts, left)-1
        if i < 0 or t > cycles[i][0][1]:
            continue
        labels = tuple(roles.get(k) for k in chain)
        if labels == glass:
            key = 'glass'
        elif labels[:2] == ('ws', 'ws'):
            key = chain[:2]
        else:
            continue
        edges[key] += 1
        cost[key] += t-left
        crossings[key] += bisect_right(shown, left) < bisect_right(shown, t)
    parts = []
    for (a, x), (_, y), (_, b) in cycles:
        c = overlap(cpu, a, b)
        parts.append(((b-a)/MS, c/MS, (y-x)/MS, (b-a-c-y+x)/MS))
    return parts, cost, edges, crossings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    root = parser.parse_args().root
    names = ['A5a', 'B6a', 'B6b', 'A5b', 'M5b', 'M6b']
    if len({(root/n/'pid').read_text().strip() for n in names}) != 1:
        raise ValueError('requires a single GPU process')
    for mode, prefix in [(5, 'A'), (6, 'B')]:
        data = list(segments(root/f'M{mode}b'))
        cuts, hits, pixels, four, second = zip(*data)
        print(mode, 'matched', len(data), 'decisions', Counter(cuts))
        print('local', sum(hits), '/', 4*len(hits), 'median pixels, 4 passes ms, second ms',
              median(pixels), round(median(four), 4), round(median(second), 4))
        frames, gaps = zip(*(delivered(root/f'{prefix}{mode}{n}', mode) for n in 'ab'))
        spans = sorted(gaps[0]+gaps[1])
        print('frames', frames, 'fps', round(sum(frames)/12, 2),
              'p95/max ms', round(spans[ceil(.95*len(spans))-1], 2), round(spans[-1], 2))
        samples, costs, edges, cross = zip(*(trace(root/f'{prefix}{mode}{n}') for n in 'ab'))
        cycles = samples[0]+samples[1]
        print('cycles', len(cycles), 'mean total, CPU, completion chain, residual ms',
              *(round(mean(c), 3) for c in zip(*cycles)))
        costs, edges, cross = (a+b for a, b in (costs, edges, cross))
        for key in dict.fromkeys(['glass', *(k for k, _ in costs.most_common(3))]):
            print(key, 'wakes', edges[key], 'crossed presentation', cross[key],
                  'ms per cycle', round(costs[key]/MS/len(cycles), 3))


if __name__ == '__main__':
    main()
