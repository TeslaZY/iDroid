#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Attribute S11 WindowServer CB probe intervals, in ms, between observed swap wakes.

Use a stopped 16 MiB trace from the S11-CB guest probe. Command IDs are local
to one process and sequence numbers local to a queue. Never infer a swap ID.
"""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, namedtuple
import csv
from pathlib import Path
import struct
import sys

from present import presentations
from stall_windows import MS, SECOND, overlap, replay, scheduler, threads, trace_data

Event = namedtuple('Event', 'kind time pid tid v')
RECORD = struct.Struct('<16Q')


def read_events(path):
    buf = path.read_bytes()
    if len(buf) != 16 << 20:
        raise ValueError("wrong probe size")
    count, status = struct.unpack_from('<QQ', buf)
    if status != 0x50305430 or not 0 < count < len(buf) // RECORD.size:
        raise ValueError("active, empty or overrun capture")
    events = []
    for slot in range(1, count + 1):
        ticket, kind, t, pid, tid, *v = RECORD.unpack_from(buf, slot * RECORD.size)
        if ticket != slot or not t:
            raise ValueError("partial record")
        events.append(Event(kind, t, pid, tid, tuple(v)))
    return sorted(events, key=lambda e: e.time)


def clock_bounds(events, edges, offset):
    """Constrain RAW -> MONOTONIC using each emitting thread's scheduled intervals."""
    switches = {e.tid: [] for e in events}
    for t, waking, src, dst, *_ in edges:
        if not waking:
            if src in switches:
                switches[src].append((t-offset, False))
            if dst in switches:
                switches[dst].append((t-offset, True))
    slices = {}
    for tid, records in switches.items():
        records.sort()
        steps = list(zip(records, records[1:]))
        if any(a[1] == b[1] for a, b in steps):
            raise ValueError("incomplete scheduling history")
        slices[tid] = [(a[0], b[0]) for a, b in steps if a[1]]

    # Completion timestamps bound the initial search, not the final alignment.
    seed = max(e.v[7]-e.time for e in events if e.kind == 43 and e.v[1] == 1 and e.v[7])
    possible = [(seed-50*MS, seed+50*MS)]
    pad = 1000  # ns at each scheduling edge
    for e in events:
        keep = []
        intervals = slices[e.tid]
        for low, high in possible:
            i = max(0, bisect_left(intervals, (low + e.time - pad,)) - 1)
            while i < len(intervals):
                begin, end = intervals[i]
                left, right = max(low, begin-e.time-pad), min(high, end-e.time+pad)
                if left > high:
                    break
                if left <= right:
                    if keep and left <= keep[-1][1]:
                        keep[-1] = keep[-1][0], max(right, keep[-1][1])
                    else:
                        keep.append((left, right))
                i += 1
        possible = keep
        if not possible:
            raise ValueError("guest events outside scheduler history")
    if len(possible) != 1 or possible[0][1]-possible[0][0] > 25_000:
        raise ValueError("ambiguous clock offset")
    return possible[0]


def split_wait(begin, end, first, second, receipt):
    # Device times report summed GPU duration. Gaps can include inter-segment waits.
    a, b = first
    c, d = second
    if not (0 < a < b <= c < d <= receipt <= end and 0 < begin < receipt):
        raise ValueError("overlapping, missing or unordered completions")
    cuts = [begin, *(max(begin, x) for x in (a, b, c, d, receipt)), end]
    return [(y-x)/MS for x, y in zip(cuts, cuts[1:])]


def resources(events, extent):
    """Count slot-zero declarations, distinct texture IDs and potential readers."""
    textures = {}
    bound, colors = set(), []
    for e in events:
        v = e.v
        if e.kind == 46:
            if textures.setdefault(v[2], v[4:8]) != v[4:8]:
                raise ValueError("texture metadata changed")
            if v[1] in (1, 3):
                bound.add(v[2])
        elif e.kind == 47 and v[5] == 0:
            colors.append(v)
    pages = []
    for v in colors:
        surface, w, h, fmt = textures[v[1]]
        if surface and (w, h) == extent and fmt == 80 and v[3:5] == (1, 1):
            pages.append(v[1])
    return (len(colors), len(pages), len(set(pages)),
            {v[1] for v in colors}, bound, textures)


def page_sequence(events, textures, extent):
    """LOAD/STORE and shader bindings of the same page. No assertion of actual reads."""
    ids = {e.v[1] for e in events if e.kind == 47 and e.v[5] == 0
           and e.v[3:5] == (1, 1) and textures[e.v[1]][0]
           and textures[e.v[1]][1:] == (*extent, 80)}
    pattern = []
    for e in events:
        if e.kind == 47 and e.v[5] == 0 and e.v[1] in ids and e.v[3:5] == (1, 1):
            pattern.append('L')
        if e.kind == 46 and e.v[1] == 3 and e.v[2] in ids:
            pattern.append('B')
    return ids, ''.join(pattern)


def validate(batch, created, committed, main):
    queue, first = batch[0].v[:2]
    for i, post in enumerate(batch):
        obj = post.v[2]
        start, commit = created[obj], committed[obj]
        if not (post.v[:2] == (queue, first+i) and start.v[0] == queue
                and start.tid == commit.tid == post.tid == main
                and start.time <= commit.time <= post.time):
            raise ValueError("inconsistent command identity, sequence or ordering")
    if len({e.v[2] for e in batch}) != len(batch):
        raise ValueError("reused command ID")


def fixed_rate(freq, begin, end):
    """Only label a rate if observed before and unchanged throughout [begin, end)."""
    pos = bisect_right(freq, (begin, float('inf')))
    if not pos or end <= begin:
        return None
    rate = freq[pos-1][1]
    while pos < len(freq) and freq[pos][0] < end:
        if freq[pos][1] != rate:
            return None
        pos += 1
    return rate


def stages(events, delta, marks, main, cpu, ready, runs, extent, freq):
    """Accept complete doublets or triplets only. Fail closed on inconsistent signals."""
    # getpid() returns a guest PID. pthread_threadid_np reports the host TID.
    if len({e.pid for e in events}) != 1 or not any(e.tid == main for e in events):
        raise ValueError("unexpected guest process")
    created, committed, receipts, writeback, sites = {}, {}, {}, {}, {}
    spans, open_spans, tags = defaultdict(list), defaultdict(list), defaultdict(list)
    posts = []
    for e in events:
        k, v = e.kind, e.v
        if k == 42:
            posts.append(e)
        elif k in (46, 47):
            tags[v[0]].append(e)
        elif k == 44 and e.tid == main:
            op, obj, arg, tail = v[:4]
            pending = open_spans[op, obj, arg]
            if not tail:
                pending.append(e.time+delta)
            elif pending:
                spans[op, obj].append((pending.pop(), e.time+delta))
        else:
            if k == 40:
                table, key = created, v[2]
            elif k == 51:
                table, key = committed, v[0]
            elif k == 43 and v[1] in (1, 3):
                table, key = (receipts if v[1] == 1 else writeback), v[0]
            elif k == 50:
                table, key = sites, v[0]
            else:
                continue
            if key in table:
                raise ValueError("ambiguous command identity")
            table[key] = e

    def stamp(e):
        return e.time + delta

    def one(op, obj):
        (pair,) = spans[op, obj]
        return pair

    if len({e.v[:2] for e in posts}) != len(posts) or len({e.v[2] for e in posts}) != len(posts):
        raise ValueError("duplicate submission identity")
    times = [stamp(e) for e in posts]
    dropped = Counter()
    rows = []
    for left, right in zip(marks, marks[1:]):
        if not stamp(events[0]) < left < right < stamp(events[-1]):
            continue
        batch = posts[bisect_left(times, left):bisect_left(times, right)]
        n = len(batch)
        if n not in (2, 3):
            dropped[n] += 1
            continue
        validate(batch, created, committed, main)
        row = dict(queue=batch[0].v[0], seq=batch[0].v[1], posts=n, cycle=(right-left)/MS)
        ids = [post.v[2] for post in batch]
        wait_ids = [obj for obj in ids if spans[1, obj]]
        if wait_ids != ([ids[1]] if n == 3 else []):
            raise ValueError("unexpected completion wait pattern")
        begin, end = one(1, ids[1]) if wait_ids else (right, right)
        previous = set()
        cycle_pages = set()
        last = left
        for j, post in enumerate(batch, 1):
            obj = post.v[2]
            start, commit = stamp(created[obj]), stamp(committed[obj])
            ack, acked = one(3, obj)
            if not last <= start <= commit <= stamp(post) <= ack <= acked <= right:
                raise ValueError("incomplete or overlapping stages")
            if j == 1:
                row['lead'] = (start-left)/MS
                row['lead_cpu'] = overlap(cpu, left, start)/MS
            if j == 2:
                if acked > begin:
                    raise ValueError("submission receipt outside preparation")
                row['other'] = (start-last + begin-acked)/MS
            if j == 3 and start < end:
                raise ValueError("third buffer created before wait returned")
            last = acked
            row[f'encode{j}'] = (commit-start)/MS
            row[f'post{j}'] = (ack-commit)/MS
            row[f'ack{j}'] = (acked-ack)/MS
            count, loads, distinct, written, bound, meta = resources(tags[obj], extent)
            if not count:
                raise ValueError("missing color attachment metadata")
            page_ids, pattern = page_sequence(tags[obj], meta, extent)
            cycle_pages.update(page_ids)
            row[f'page_sequence{j}'] = pattern
            row[f'colors{j}'] = count
            row[f'page_loads{j}'] = loads
            row[f'pages{j}'] = distinct
            row[f'a8_bound{j}'] = sum(meta[t][3] == 1 for t in bound)
            if j > 1:
                row[f'bound_from_previous{j}'] = len(previous & bound)
            previous = written
        row['cycle_pages'] = len(cycle_pages)
        row['prep'] = (begin-left)/MS
        row['prep_cpu'] = overlap(cpu, left, begin)/MS
        row['prep_runnable'] = overlap(ready, left, begin)/MS
        for op in (4, 14, 20, 21, 22, 23, 24, 25):
            times_in_op = [b-a for (code, _), pairs in spans.items() if code == op
                           for a, b in pairs if left <= a < b <= begin]
            row[f'calls{op}'] = len(times_in_op)
            row[f'inclusive{op}'] = sum(times_in_op)/MS
        for j, post in enumerate(batch, 1):
            done = receipts.get(post.v[2])
            if done is None:  # the probe can stop before the last work completes
                continue
            if done.v[2:4] != (post.v[1], 0) or done.time < post.time:
                raise ValueError("mismatched receipt")
            x, y = done.v[6:8]
            if y > x > 0:
                row[f'gpu{j}'] = (y-x)/MS
                row[f'fixed_hz{j}'] = fixed_rate(freq, x, y)
        if wait_ids:
            x, y = ids[:2]
            if not all(obj in receipts for obj in (x, y)):
                raise ValueError("missing completion inside wait")
            if y in sites and (sites[y].tid != main or stamp(sites[y]) < end):
                raise ValueError("stack does not belong to the waiter")
            parts = split_wait(begin, end, receipts[x].v[6:8], receipts[y].v[6:8], stamp(receipts[y]))
            row.update(zip(('before', 'first', 'between', 'second', 'residual', 'delivery'), parts))
            row['wait'] = (end-begin)/MS
            row['active'] = overlap(runs, begin, end)/MS
            row['semaphore'] = writeback[y].v[4]
            row['resume'] = (right-end)/MS
            row['stack_depth'] = sites[y].v[1] if y in sites else 0
        rows.append(row)
    return rows, dropped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--extent', nargs=2, type=int, default=(3408, 2272))
    parser.add_argument('--freq-gpu', type=int, default=1)
    args = parser.parse_args()
    p = args.folder
    guest = read_events(p/'idroid-s11cb.bin')
    start, stop, _ = replay((p/'local.input').read_text().splitlines())
    _, shown = presentations((p/'run.sf').read_text().splitlines(), allow_period_changes=True)
    if not shown or shown[0][0] > start or shown[-1][0] < stop:
        raise ValueError("display does not cover replay")
    frames = sum(start <= t < stop for t, _ in shown)
    runs, freq, edges, off = trace_data(p/'run.pf', args.uid, 0, args.freq_gpu)
    actors = threads(p/'threads', args.uid)
    lo, hi = clock_bounds(guest, edges, off)
    marks, _, cpu, _, _, ready = scheduler(edges, off, actors, start, stop, 8*MS)
    rows, skipped = stages(guest, (lo+hi)//2, marks, actors[0], cpu, ready, runs, tuple(args.extent), freq)
    if not rows:
        raise ValueError("no complete cycles")
    print(f'{frames} frames, {frames*SECOND/(stop-start):.3f} FPS, {len(rows)} cycles, '
          f'offset range {hi-lo} ns, excluded by post count {dict(skipped)}', file=sys.stderr)
    writer = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for row in rows for k in row)))
    writer.writeheader()
    writer.writerows(rows)


if __name__ == '__main__':
    main()
