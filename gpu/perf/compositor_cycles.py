#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit P1 GPU start-to-start cycles and bound the CPU work between two replies.

Usage: python3 gpu/perf/compositor_cycles.py --uid 10274 --period-ns 16666666 path/to/chain/Science
All intervals are half-open, in MONOTONIC ns. Never join across captures.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from guest_times import analyze, calibration, index, load
from s9_onset import active_runs, clock, frequency, overlap, present_times

MS = 1_000_000


def length(runs, a, b):
    if a >= b:
        return 0
    return sum(y - x for x, y in overlap(runs, a, b))


def idle_parts(runs, start, edges, end):
    """Clip stages independently. Next-frame encoding can precede this GPU window."""
    if start >= end or list(edges) != sorted(edges):
        raise ValueError('unordered GPU window or stage boundaries')
    times = [start] + [max(start, min(t, end)) for t in edges] + [end]
    return tuple(b - a - length(runs, a, b) for a, b in zip(times, times[1:]))


def task_runs(edges):
    ordered = sorted(edges)
    if any(a[0] >= b[0] or a[1] == b[1] or (a[1] and a[2] != b[2])
           for a, b in zip(ordered, ordered[1:])):
        raise ValueError('ambiguous scheduler history')
    return [(a[0], b[0]) for a, b in zip(ordered, ordered[1:]) if a[1]]


def perfetto(path, uid, tid=None, client=None, peer=None, service=None):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    offset, freq = clock(path, 1)  # checks loss, trace clock and suspend offset
    deltas, periods, switches, wakes = [], [], [], []
    for packet in Trace.FromString(path.read_bytes()).packet:
        stamps = {c.clock_id: c.timestamp for c in packet.clock_snapshot.clocks}
        if 3 in stamps and 5 in stamps:
            deltas.append(stamps[3] - stamps[5])
        f = packet.ftrace_events
        for e in f.event:
            at = e.timestamp - offset
            if e.HasField('gpu_work_period'):
                w = e.gpu_work_period
                if w.gpu_id == 0 and w.uid == uid:
                    periods.append((w.start_time_ns, w.end_time_ns, w.total_active_duration_ns))
            elif tid is None:
                continue
            elif e.HasField('sched_switch'):
                s = e.sched_switch
                if s.next_pid == tid or s.prev_pid == tid:
                    switches.append((at, s.next_pid == tid, f.cpu))
            elif e.HasField('sched_waking'):
                key = (e.pid, e.sched_waking.pid)
                role = {(peer, client): 'ask', (service, client): 'notice', (client, peer): 'reply'}.get(key)
                if role:
                    wakes.append((at, role))
    if tid is None:
        return freq, active_runs(periods)
    if not deltas or max(deltas) - min(deltas) > 1000:
        raise ValueError('unstable MONOTONIC minus RAW')
    return int(median(deltas)), active_runs(periods), task_runs(switches), sorted(wakes)


def summary(path, uid, seconds):
    """Window aggregates only. The UID can have unrelated work and unshown draws."""
    lines = (path/'local.input').read_text().splitlines()
    if (len(lines) != 120*seconds + 1 or
            [int(line.split()[0]) for line in lines[1:]] != list(range(1, 120*seconds + 1))):
        raise ValueError('expected a complete 120 events/s input replay')
    start = int(lines[0])
    end = start + seconds * 1_000_000_000
    freq, runs = perfetto(path/'run.pf', uid)
    sf = present_times(path/'run.sf')
    if not (runs and runs[0][0] <= start < end <= runs[-1][1] and sf and
            min(t for _, t in sf) <= start < end <= max(t for _, t in sf)):
        raise ValueError('insufficient capture coverage')
    latency = [t-r for r, t in sf if start <= t < end]
    n = len({t for _, t in sf if start <= t < end})
    if not n or n != len(latency) or min(latency) < 0:
        raise ValueError('missing or ambiguous actual times')
    chunks = overlap(runs, start, end)
    busy = sum(b-a for a, b in chunks)
    if not busy:
        raise ValueError('no UID activity')
    rate = sum((b-a)*frequency(freq, a, b) for a, b in chunks)/busy
    print(path.parent.name, path.name, 'frames', n, 'FPS', round(n/seconds, 2),
          'busy %', round(100*busy/(end-start), 2), 'active MHz', round(rate/MS, 1),
          'active ms/frame', round(busy/n/MS, 3), 'idle ms/frame', round((end-start-busy)/n/MS, 3),
          'ready-present median ms', round(median(latency)/MS, 3))


def batches(host, guest):
    """Consecutive CB sequences between identified writers. Retain holes."""
    rows, _ = analyze(host, guest)
    starts = index([e for e in guest if e.k == 40], lambda e: e.v[2])
    posts = [e for e in guest if e.k == 42]
    by_obj = index(posts, lambda e: e.v[2])
    by_seq = index(posts, lambda e: e.v[:2])
    done = index([e for e in guest if e.k == 43 and e.v[1] == 1], lambda e: e.v[0])
    stamp = index([e for e in host if e.k == 30], lambda e: e.v[:2])
    streams = defaultdict(list)
    for r in rows:
        streams[r['queue']].append(r)
    result = []
    for q, stream in streams.items():
        positions = [i for i, r in enumerate(stream) if 'swap' in r]
        for i, j in zip(positions, positions[1:]):
            group = []
            for n, r in enumerate(stream[i+1:j+1], 1):
                key = q, stream[i]['seq'] + n
                post, msg = by_seq.get(key), stamp.get(key)
                if not post or not msg or key[1] != r['seq'] or 'begin_raw' not in r:
                    break
                obj = post.v[2]
                src, receipt = starts.get(obj), done.get(obj)
                if not obj or not src or by_obj.get(obj) is not post or not receipt:
                    break
                if (src.v[:2] != (q, msg.v[3]) or src.tid != post.tid or
                        receipt.v[2:4] != (key[1], 0) or not 0 < receipt.v[6] < receipt.v[7]):
                    break
                group.append((r, receipt.v[6], src.tid))
            if len(group) == j - i:
                result.append(group)
    return result


def reply_bounds(wakes, swap, post, next_post):
    # Only an isolated, ordered request / service wake / reply is evidence.
    if sum(post <= t < next_post and role == 'reply' for t, role in wakes) != 1:
        return None
    for j in range(2, len(wakes)):
        (ask, a), (lo, l), (hi, h) = wakes[j-2:j+1]
        if (a, l, h) == ('ask', 'notice', 'reply') and swap <= ask <= post <= lo < hi < next_post:
            return j, lo, hi
    return None


def counters(cpu, prev, cur, period):
    """Conditional bounds for a report between notice and reply, not observed HAL data."""
    i, _, prev_lo, prev_hi = prev
    j, swap, lo, hi = cur
    if j - i != 3 or prev_hi >= lo or not cpu or cpu[0][0] > prev_lo or cpu[-1][1] < hi:
        return None
    gap = hi - prev_lo
    minimum = length(cpu, prev_hi, lo)
    return dict(host_upper=hi-swap, cpu_lower=minimum,
                cpu_before=length(cpu, prev_hi, min(swap, lo)), gap_upper=gap,
                eligible=gap <= 50*MS and gap < 4*period)


def cycle_parts(gpu, cpu, shift, a, pen, writer, b, last, nxt):
    """Disjoint phases. The last writer may be in flight when the next CB is encoded."""
    def cut(row, lo, hi):
        begin = row['begin_raw'] + shift
        stamps = [begin, begin + row['encode'], row['take_raw'] + row['take_to_stage'] + shift]
        if stamps != sorted(stamps):
            raise ValueError('unordered CB timestamps')
        return [min(hi, max(lo, t)) for t in stamps]

    edges = [pen, *cut(last, pen, writer), writer, *cut(nxt, writer, b)]
    idle = idle_parts(gpu, a, edges, b)
    # Intersect the complement of UID work with CPU running slices. This
    # is overlap, not a claim that the thread was doing rendering throughout.
    busy = length(gpu, a, b)
    both = sum(length(cpu, x, y) for x, y in overlap(gpu, a, b))
    running = length(cpu, a, b) - both
    if busy + sum(idle) != b-a or not 0 <= running <= sum(idle):
        raise ValueError('inconsistent coverage')
    return (b-a, busy, sum(idle), running, *idle)


def audit(path, uid, period):
    guest = load(path / 'idroid-p0.bin')
    host = load(path / 'p0.bin')
    posts = [e for e in host if e.k == 12]
    swaps = index([e for e in host if e.k == 1], lambda e: e.v[0])
    marks = index(posts, lambda e: e.v[0])
    groups = batches(host, guest)
    if not groups:
        raise ValueError('missing P1 writer groups')
    if len({e.pid for e in guest}) != 1 or len({e.pid for e in posts}) != 1:
        raise ValueError('ambiguous P1 process identity')
    tid, = {t for batch in groups for _, _, t in batch}
    if not tid or len({r['queue'] for batch in groups for r, _, _ in batch}) != 1:
        raise ValueError('require one queue and an identified creator')
    client, = {e.tid for e in posts}
    threads = {int(t): (int(ip), name) for u, ip, t, name in
               (line.split(None, 3) for line in (path / 'threads').read_text().splitlines()) if int(u) == uid}
    peer, = [t for t, info in threads.items() if info == (threads[tid][0], '[display-swap]')]
    service, = [t for t, info in threads.items() if info == (threads[client][0], '[gpu-service]')]
    shift, gpu, cpu, wakes = perfetto(path/'run.pf', uid, tid, client, peer, service)
    cycles, hints, timers = [], [], []
    reasons = Counter()
    fired = index([e for e in host if e.k == 3], lambda e: (e.pid, *e.v[:3]))
    receives = [e for e in host if e.k == 4 and e.tid == tid]
    anchors = sorted((e.v[3], e.v[2], e.v[4]) for e in host if e.k == 1)
    for first, second in zip(groups, groups[1:]):
        prev, last = first[-1][0], second[-1][0]
        nxt = second[0][0]
        if (prev['queue'] != nxt['queue'] or prev['seq']+1 != nxt['seq'] or
                prev['swap_raw'] >= last['swap_raw'] or len(first) < 2):
            reasons['nonadjacent or single CB'] += 1
            continue
        edges = [ts+shift for _, ts, _ in first + second[:1]]
        a, pen, writer, b = edges[0], edges[-3], edges[-2], edges[-1]
        if not gpu or gpu[0][0] > a or gpu[-1][1] < b or edges != sorted(edges) or a >= b:
            reasons['GPU coverage or order'] += 1
            continue
        if not cpu or cpu[0][0] > a or cpu[-1][1] < b:
            reasons['CPU coverage'] += 1
            continue
        cycles.append(cycle_parts(gpu, cpu, shift, a, pen, writer, b, prev, nxt))
        sw = prev['swap_raw']
        chosen = [e for e in receives if sw < e.at <= nxt['begin_raw']]
        if len(chosen) == 1:
            rx, = chosen
            fire = fired.get((rx.pid, *rx.v[:3]))
            cal = calibration(anchors, fire.v[3]) if fire else None
            if cal:
                deadline = fire.v[3] - cal[0]
                if sw <= deadline <= fire.at <= rx.at:
                    timers.append((deadline-sw, fire.at-deadline, rx.at-fire.at))
        pair = []
        for row in (prev, last):
            sid = row['swap']
            e, u = marks.get(sid), swaps.get(sid)
            if not e or not u or u.tid != tid or u.v[1] != e.v[2]:
                break
            limit = min((v.at for v in posts if v.at > e.at), default=e.at+50*MS)
            r = reply_bounds(wakes, u.at+shift, e.at+shift, limit+shift)
            if r:
                pair.append((r[0], u.at+shift, *r[1:]))
        if len(pair) == 2:
            bound = counters(cpu, *pair, period)
            if bound:
                hints.append(bound)
    if not cycles:
        raise ValueError('no complete cycles')
    print(path.name, 'cycles', len(cycles), 'groups', dict(Counter(map(len, groups))), 'excluded', dict(reasons))
    print('mean ms', dict(zip(('period active idle cpu_in_idle early last_pre last_encode last_to_stage '
                               'last_to_gpu next_pre next_encode next_to_stage next_to_gpu').split(),
                              (round(mean(xs)/MS, 3) for xs in zip(*cycles)))))
    print('timer n', len(timers), 'median ms deadline delta, fire lag, receive lag',
          [round(median(xs)/MS, 3) for xs in zip(*timers)])
    valid = [z for z in hints if z['eligible']]
    print('replies', len(hints), 'median ms', {k:round(median(z[k] for z in hints)/MS, 3)
          for k in ('host_upper','cpu_lower','cpu_before') if hints})
    target = period*3//4
    print('gap eligible', len(valid), 'host < target < CPU',
          sum(z['host_upper'] < target < z['cpu_lower'] for z in valid),
          'at hypothetical target ms', round(target/MS, 3))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path, nargs='+')
    parser.add_argument('--uid', type=int, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--period-ns', type=int, choices=(8333333, 16666666),
                      help='assumed stable period for the guest-work eligibility sensitivity check')
    mode.add_argument('--summary-seconds', type=int, choices=(6, 12), help='compare full captures without P1')
    args = parser.parse_args()
    for folder in args.path:
        if args.summary_seconds:
            summary(folder, args.uid, args.summary_seconds)
        else:
            audit(folder, args.uid, args.period_ns)
