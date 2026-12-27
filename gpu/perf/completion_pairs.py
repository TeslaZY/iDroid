#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join a short P2 guest trace to Perfetto without using completion latency as a clock.

GPU intervals are those reported to Metal. A split CB sums its parts, so the
gap and tail can contain holes between parts. Neither is pure CPU latency.
"""
import argparse
from bisect import bisect_left
from collections import defaultdict
import csv
from pathlib import Path
import sys

from guest_times import load, index
from s9_onset import active_runs, clock, frequency, overlap

MS = 1_000_000


def clock_bounds(events, switches, lo, hi, pad=1000):
    """Every guest timestamp must lie in a running interval of its Linux TID."""
    runs = {}
    for tid in {e.tid for e in events}:
        edges = sorted(switches.get(tid, ()))
        if not edges or any(a[1] == b[1] for a, b in zip(edges, edges[1:])):
            raise ValueError('missing or inconsistent scheduler history')
        runs[tid] = [(a[0], b[0]) for a, b in zip(edges, edges[1:]) if a[1]]
    possible = [(lo, hi)]
    for e in events:
        spans = runs[e.tid]
        clipped = []
        for left, right in possible:
            i = max(0, bisect_left(spans, (left + e.at - pad,)) - 1)
            while i < len(spans):
                begin, end = spans[i]
                x, y = max(begin - e.at - pad, left), min(end - e.at + pad, right)
                if x > right:
                    break
                if x <= y:
                    if clipped and clipped[-1][1] >= x:
                        clipped[-1] = clipped[-1][0], max(y, clipped[-1][1])
                    else:
                        clipped.append((x, y))
                i += 1
        possible = clipped
        if not possible:
            raise ValueError('no consistent guest clock')
    if len(possible) != 1 or possible[0][1] - possible[0][0] > 25000:
        raise ValueError('ambiguous guest clock')
    return possible[0]


def split_wait(begin, end, first, second, receipt):
    """Exclusive accounting over the wait only. Never sum overlapping spans."""
    a, b = first
    c, d = second
    if not (0 < a < b <= c < d <= receipt <= end and 0 < begin < receipt):
        raise ValueError('missing, unordered or overlapping times')
    cuts = [begin, *(max(begin, x) for x in (a, b, c, d, receipt)), end]
    return [right - left for left, right in zip(cuts, cuts[1:])]


def pattern(groups):
    # Preserve reuse within the pair, independent of the actual object IDs.
    ids = {}

    def key(x):
        return ids.setdefault(x, len(ids) + 1) if x else 0

    def record(e):
        v = e.v
        if e.k == 46:
            return (46, v[1], key(v[2]), key(v[3]), bool(v[4]), *v[5:8])
        return (47, key(v[1]), key(v[2]), *v[3:6])

    return tuple(tuple(map(record, group)) for group in groups)


def targets(group, extent):
    # Color slot zero only. LOAD + STORE is a declaration, not a pixel count.
    textures = {}
    for e in group:
        if e.k == 46:
            if textures.setdefault(e.v[2], e.v[4:8]) != e.v[4:8]:
                raise ValueError('inconsistent texture metadata')
    colors = [e.v for e in group if e.k == 47 and e.v[5] == 0]
    named = []
    for v in colors:
        surface, w, h, fmt = textures[v[1]]
        if surface and (w, h) == extent and fmt == 80 and v[3:5] == (1, 1):
            named.append(v[1])
    return len(colors), len(named), len(set(named))


def pairs(events, delta, extent):
    if len({e.pid for e in events}) != 1:
        raise ValueError('expected one guest process')
    posts = [e for e in events if e.k == 42]
    objects = index(posts, lambda e: e.v[2])
    order = index(posts, lambda e: e.v[:2])
    creates = index((e for e in events if e.k == 40), lambda e: e.v[2])
    done = index((e for e in events if e.k == 43 and e.v[1] == 1), lambda e: e.v[0])
    sites = index((e for e in events if e.k == 50), lambda e: e.v[0])
    starts, tags, shapes = {}, defaultdict(list), {}
    for e in events:
        if e.k in (46, 47):
            tags[e.v[0]].append(e)
    for e in sorted(events, key=lambda x: x.at):
        if e.k != 44 or e.v[0] != 1:
            continue
        obj = e.v[1]
        key = (e.tid, obj, e.v[2])
        if e.v[3] == 0:
            if key in starts:
                raise ValueError('duplicate wait')
            starts[key] = e.at
            continue
        if e.v[3] != 1 or key not in starts:
            continue
        begin = starts.pop(key)
        post = objects.get(obj)
        if not post:
            raise ValueError('missing or ambiguous submission')
        q, seq = post.v[:2]
        prev = order.get((q, seq - 1))
        if not prev or order[q, seq] is not post or objects.get(prev.v[2]) is not prev:
            raise ValueError('incomplete pair')
        left = prev.v[2]
        for item, num in [(left, seq - 1), (obj, seq)]:
            cr, cb = creates.get(item), done.get(item)
            if not (cr and cb and cr.tid == e.tid and cr.v[0] == q
                    and cb.v[2:4] == (num, 0) and cr.at <= objects[item].at <= cb.at):
                raise ValueError('creation/completion mismatch')
        if not prev.at <= post.at <= begin < done[obj].at <= e.at:
            raise ValueError('wait out of order')
        first, second = done[left].v[6:8], done[obj].v[6:8]
        pieces = split_wait(begin + delta, e.at + delta, first, second, done[obj].at + delta)
        site = sites.get(obj)
        if obj in sites and not (site and site.tid == e.tid and site.at >= e.at):
            raise ValueError('bad stack match')
        groups = tags[left], tags[obj]
        shape = shapes.setdefault(pattern(groups), (q, seq))
        row = dict(queue=q, seq=seq, stack_depth=site.v[1] if site else 0,
                   shape_queue=shape[0], shape_seq=shape[1], wait_ns=e.at - begin,
                   gpu1_start_ns=first[0], gpu1_end_ns=first[1],
                   gpu2_start_ns=second[0], gpu2_end_ns=second[1])
        names = 'lead_ns gpu1_in_wait_ns gap_ns gpu2_in_wait_ns residual_ns callback_ns'
        row.update(zip(names.split(), pieces))
        for i, group in enumerate(groups, 1):
            count, hits, ids = targets(group, extent)
            row.update({f'colors{i}': count, f'loads{i}': hits, f'load_ids{i}': ids})
        yield row


def analyze(folder, extent, uids, freq_id, work_id):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    events = load(folder / 'idroid-p0.bin')
    path = folder / 'run.pf'
    off, rates = clock(path, freq_id)
    switches, work = defaultdict(list), defaultdict(list)
    tids = {e.tid for e in events}
    for packet in Trace.FromString(path.read_bytes()).packet:
        for e in packet.ftrace_events.event:
            if e.HasField('sched_switch'):
                s = e.sched_switch
                for tid, running in [(s.prev_pid, False), (s.next_pid, True)]:
                    if tid in tids:
                        switches[tid].append((e.timestamp - off, running))
            elif e.HasField('gpu_work_period'):
                w = e.gpu_work_period
                if w.uid in uids and w.gpu_id == work_id:
                    work[w.uid].append((w.start_time_ns, w.end_time_ns, w.total_active_duration_ns))
    if set(work) != set(uids):
        raise ValueError('missing requested GPU work stream')
    runs = {uid: active_runs(periods) for uid, periods in work.items()}
    # Only a search seed. The scheduler constraints must resolve the offset.
    seed = max(e.v[7] - e.at for e in events if e.k == 43 and e.v[1] == 1 and e.v[7])
    lo, hi = clock_bounds(events, switches, seed - 50 * MS, seed + 50 * MS)
    print(f'events={len(events)} scheduler offset ns [{lo}, {hi}]', file=sys.stderr)
    result = list(pairs(events, (lo + hi) // 2, extent))
    for row in result:
        start, stop = row['gpu1_start_ns'], row['gpu2_end_ns']
        row['mean_hz'] = round(frequency(rates, start, stop))
        for uid, spans in runs.items():
            for label, a, b in [('before', start - 8 * MS, start),
                                ('early', start, start + 8 * MS), ('pair', start, stop)]:
                row[f'{label}_{uid}_ns'] = sum(y-x for x, y in overlap(spans, a, b))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--extent', nargs=2, type=int, required=True)
    parser.add_argument('--uid', type=int, action='append', default=[])
    parser.add_argument('--freq-id', type=int, default=1)
    parser.add_argument('--work-id', type=int, default=0)
    args = parser.parse_args()
    rows = analyze(args.folder, tuple(args.extent), args.uid, args.freq_id, args.work_id)
    if not rows:
        raise SystemExit('no matched waits')
    out = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
    out.writeheader()
    out.writerows(rows)


if __name__ == '__main__':
    main()

