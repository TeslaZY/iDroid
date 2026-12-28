#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Correlate the first two command buffers of S12 predecessor refusals.

The Android captures report times on the monotonic host timeline. Device
timestamps are mapped estimates. A render duration includes the whole pass.
No subtraction across the Mac driver clock and the Linux host clock.
"""
import argparse
from pathlib import Path
from statistics import median

from pass_rects import area, capture, frame_groups, group, one, render_rows
from preload_audit import submission_audit


def covered(intervals):
    total = end = 0
    for start, stop in sorted(intervals):
        if start <= 0 or stop < start:
            raise ValueError("invalid interval")
        total += max(0, stop - max(end, start))
        end = max(end, stop)
    return total


def command(entries, table):
    cb, = {e['cb'] for e in entries}
    if not cb or any(e['gpu_ns'] is None for e in entries):
        raise ValueError("missing duration or command")
    copies, commits, work, scheduled = [], [], [], []
    for part in sorted({e['part'] for e in entries}):
        post, done, copy, sent = (one(table[k], part) for k in (20, 21, 26, 27))
        if any(e.v[1] != cb for e in [post, done, copy, sent]):
            raise ValueError("part belongs to a different buffer")
        if not post.time <= copy.v[2] <= copy.time <= sent.v[2] <= sent.time:
            raise ValueError("invalid copy and commit timeline")
        if not (0 < done.v[3] <= done.v[5] and 0 < done.v[4] < done.v[5]):
            raise ValueError("missing device time")
        commits.append((post.time, sent.time))
        copies.append((copy.v[2], copy.time))
        work.append(done.v[4:6])
        scheduled.append(done.v[3])
    start = min(x for x, _ in work)
    stop = max(y for _, y in work)
    full = [e for e in entries if e['reach'][2:] == (3408, 2272)]
    large = [e for e in full if e['full_preload']]
    small = [e for e in entries if area(e['reach']) <= 256**2]
    first = min(one(table[50], e['tag']).time for e in entries)
    last = max(y for _, y in commits)
    if first > last:
        raise ValueError("invalid first render")
    return dict(cb=cb, first=start, last=stop, submitted=last, scheduled=max(scheduled),
                passes=len(entries), targets=len({e['target'] for e in entries}),
                small=len(small), parts=len(work), full=len(full), preloads=len(large),
                encode_tail=last-first, commits=covered(commits), sync_in=covered(copies),
                first_sync=covered([min(copies)]), later_sync=covered(sorted(copies)[1:]),
                segment_span=stop-start, holes=stop-start-covered(work),
                all_gpu=sum(e['gpu_ns'] for e in entries),
                full_gpu=sum(e['gpu_ns'] for e in full),
                large_gpu=sum(e['gpu_ns'] for e in large),
                small_gpu=sum(e['gpu_ns'] for e in small))


def windows(path):
    events = capture(path)
    omitted = []
    rows = list(render_rows(events, frame_groups(path, events), omitted))
    keys = {(r['queue'], r['first']) for r in submission_audit(events, rows)
            if r['decision'] == 'predecessor'}
    print(path.name, 'incomplete', omitted)
    by_key = {}
    for row in rows:
        by_key.setdefault((row['queue'], row['seq']), []).append(row)
    table = {k: group(events[k]) for k in (20, 21, 26, 27, 50)}
    for q, seq in sorted(keys):
        left, right = (by_key[q, seq+i] for i in (0, 1))
        if any(r.get('frame_first') != seq or r['command'] != i
               for i, batch in enumerate((left, right), 1) for r in batch):
            raise ValueError("different frame or sequence")
        a, b = command(left, table), command(right, table)
        yield a, b


def report(rows):
    if not rows:
        raise ValueError("no comparable pairs")
    summary = {}
    for key in ['submitted', 'scheduled']:
        slack = [a['last'] - b[key] for a, b in rows]
        summary[key] = (sum(v > 0 for v in slack), min(slack), median(slack))
    summary['gap'] = median(b['first'] - a['last'] for a, b in rows)
    summary['span'] = median(b['last'] - a['first'] for a, b in rows)
    for key in ('all_gpu', 'full_gpu', 'large_gpu', 'small_gpu'):
        summary[key] = median(a[key] + b[key] for a, b in rows)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', type=Path, nargs='+')
    args = parser.parse_args()
    data = [pair for path in args.folders for pair in windows(path)]
    print('pairs', len(data), 'ns', report(data))
    for i, column in enumerate(zip(*data), 1):
        print('command', i, {k: median(v[k] for v in column) for k in column[0]
                             if k not in ('cb', 'first', 'last', 'submitted', 'scheduled')})
