#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare S11-CB target declarations and the lead time before the first CB.

The intervals start at WindowServer waking display-swap, not at a vsync.
A common suffix is a sequence of geometries, not a pixel-equivalence proof.
"""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from pathlib import Path
import sys

from command_stages import clock_bounds, page_sequence, read_events, resources, stages
from compose_stages import wake_sources
from stall_windows import MS, overlap, replay, scheduler, threads, trace_data


def common_tail(a, b):
    n = 0
    for x, y in zip(reversed(a), reversed(b)):
        if x != y:
            break
        n += 1
    return n


def targets(tags, extent):
    """Keep attachment order. Bindings belong to gaps, not necessarily to draws."""
    *_, meta = resources(tags, extent)
    pages, _ = page_sequence(tags, meta, extent)
    if len(pages) != 1:
        raise ValueError('need one unambiguous display-sized target per command')
    page, = pages
    shape, loads, binds = [], [], []
    for e in tags:
        v = e.v
        if e.kind == 47 and v[5] == 0:
            if v[1] == page and v[3:5] == (1, 1):
                loads.append(len(shape))
            shape.append((v[1] == page, *meta[v[1]][1:]))
        if e.kind == 46 and v[1] == 3 and v[2] == page:
            binds.append(len(shape))
    # A binding between two LOAD declarations invalidates an assumption that
    # the earlier version is unused. No binding is not proof of a dead write.
    gaps = sum(any(x < i <= y for i in binds) for x, y in zip(loads, loads[1:]))
    return page, shape, loads, binds, gaps


def prefix_uses(tags, count):
    """Classify a prefix of slot-zero writes through the next same-object
    declaration or command end. A missing binding cannot exclude aliases,
    indirect arguments, content needed across submissions or other effects.
    """
    pending, hits, total = {}, Counter(), 0
    for e in tags:
        v = e.v
        if e.kind == 47 and v[5] == 0:
            if v[1] in pending:
                hits['reload' if v[3] == 1 else 'clear' if v[3] == 2 else 'other'] += 1
                del pending[v[1]]
            if total < count:
                pending[v[1]] = total
            total += 1
        elif e.kind == 46 and v[1] in (1, 3) and v[2] in pending:
            hits['bound'] += 1
            del pending[v[2]]
    if count < 0 or total < count:
        raise ValueError('invalid prefix size')
    hits['open'] = len(pending)
    return {f'prefix_{k}': hits[k] for k in ('bound', 'reload', 'clear', 'other', 'open')}


def lead(start, end, received, retired, cpu, ready, sleeps, runs):
    if not start < end or received > retired:
        raise ValueError('invalid interval or out-of-order completion')
    stop = min(end, max(start, received))
    on_cpu = overlap(cpu, start, end)
    runnable = overlap(ready, start, end)
    by_waker = defaultdict(int)
    last = start
    wakes = 0
    for a, b, role in sleeps:
        if start < b <= end:
            last = max(last, b)
            wakes += 1
        if a < end and b > start:
            by_waker[role] += min(end, b) - max(start, a)
    remaining = end - start - on_cpu - runnable - sum(by_waker.values())
    if remaining < 0:
        raise ValueError('overlapping scheduler states')
    before = overlap(cpu, start, stop)
    # The two partitions (by CPU state and by time of receipt) overlap.
    # The final observed wake may be unrelated to preparing the first CB.
    # With none inside the interval the tail covers the whole lead.
    return dict(cpu=on_cpu/MS, ready=runnable/MS, wakes=wakes,
                tail_wall=(end-last)/MS, tail_cpu=overlap(cpu, last, end)/MS,
                wake_ws=by_waker['ws']/MS, wake_wm=by_waker['WindowManager']/MS,
                wake_app=by_waker['Calculator']/MS, wake_client=by_waker['client']/MS,
                other=(remaining + sum(v for k, v in by_waker.items()
                       if k not in ('ws', 'WindowManager', 'Calculator', 'client')))/MS,
                cpu_before_receipt=before/MS, cpu_after_receipt=(on_cpu-before)/MS,
                gpu_active=overlap(runs, start, end)/MS,
                created_before_receipt=int(end < received),
                created_before_retire=int(end < retired))


def analyze(folder, uid, extent, freq_gpu):
    events = read_events(folder/'idroid-s11cb.bin')
    a, b, _ = replay((folder/'local.input').read_text().splitlines())
    runs, freq, edges, offset = trace_data(folder/'run.pf', uid, 0, freq_gpu)
    actors = threads(folder/'threads', uid)
    lo, hi = clock_bounds(events, edges, offset)
    delta = (lo+hi)//2
    marks, _, cpu, _, _, ready = scheduler(edges, offset, actors, a, b, 8*MS)
    rows, rejected = stages(events, delta, marks, actors[0], cpu, ready, runs, extent, freq)
    roles = actors[3].copy()
    for line in (folder/'threads').read_text().splitlines():
        owner, _, tid, comm = line.split(None, 3)
        if owner == str(uid):
            roles.setdefault(int(tid), comm.strip('[]'))
    sleeps = wake_sources(edges, offset, actors[0], roles)
    post, create, done = {}, {}, {}
    tags = defaultdict(list)
    for e in events:
        v = e.v
        if e.kind == 42:
            post[v[:2]] = v[2]
        elif e.kind == 40:
            create[v[2]] = e.time
        elif e.kind == 43 and v[1] in (1, 6):
            if (v[0], v[1]) in done:
                raise ValueError('duplicate completion marker')
            done[v[0], v[1]] = e
        elif e.kind in (46, 47):
            tags[v[0]].append(e)
    starts = {t-offset: core for t, wake, _, dst, core, *_ in edges
              if not wake and dst == actors[0]}
    by_core = defaultdict(list)
    for x, y in cpu:
        by_core[starts[x]].append((x, y))
    result = []
    for row in rows:
        queue, n = row['queue'], row['seq']
        obj, prev = post[queue, n], post[queue, n-1]
        end = create[obj] + delta
        start = marks[bisect_left(marks, end)-1]
        receipt, retire = done[prev, 1], done[prev, 6]
        if receipt.v[2] != n-1 or abs(end-start-row['lead']*MS) > 1:
            raise ValueError('previous submission or lead interval mismatch')
        stats = lead(start, end, receipt.time+delta, retire.time+delta,
                     cpu, ready, sleeps, runs)
        item = {k: row.get(k) for k in ('queue', 'seq', 'posts', 'lead', 'fixed_hz1',
                                    'fixed_hz2', 'gpu1', 'gpu2', 'page_loads1')}
        item.update(stats)
        for core, slices in sorted(by_core.items()):
            item[f'core{core}'] = overlap(slices, start, end)/MS
        # The Basic case may have no display target in the first CB.
        if row['posts'] == 3 and row['pages1'] == 1:
            page, shape, loads, binds, gaps = targets(tags[obj], extent)
            item.update(page=page, targets=len(shape), load_positions=' '.join(map(str, loads)),
                        page_binds=len(binds), bound_gaps=gaps, shape=shape)
        result.append(item)
    if not result:
        raise ValueError('no complete cycles')
    groups = defaultdict(list)
    for item in result:
        rate = item['fixed_hz1']
        if 'shape' in item and rate and rate == item['fixed_hz2']:
            groups[item['queue'], item['page'], rate].append(item)
    for group in groups.values():
        if len(group) < 2:
            continue
        base = min(group, key=lambda x: (x['page_loads1'], x['targets'], -x['seq']))
        for item in group:
            tail = common_tail(base['shape'], item['shape'])
            item.update(reference=base['seq'], tail=tail)
            obj = post[item['queue'], item['seq']]
            item.update(prefix_uses(tags[obj], len(item['shape']) - tail))
    for item in result:
        item.pop('shape', None)
    print(f'{len(result)} cycles, excluded by post count {dict(rejected)}', file=sys.stderr)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--extent', nargs=2, type=int, default=(3408, 2272))
    parser.add_argument('--freq-gpu', type=int, default=1)
    args = parser.parse_args()
    rows = analyze(args.folder, args.uid, tuple(args.extent), args.freq_gpu)
    out = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for row in rows for k in row)))
    out.writeheader()
    out.writerows(rows)


if __name__ == '__main__':
    main()
