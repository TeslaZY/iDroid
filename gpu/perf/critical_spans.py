#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""S12 three-command cycles. Use only confirmed present writers and physical part IDs."""
import argparse
from bisect import bisect_right
from collections import defaultdict
import csv
from pathlib import Path
import sys

from buffer_timeline import bound_clock, cycles, present_edges, union_duration
from completion_edges import unique
from pass_rects import capture, frame_index, render_rows
from stall_windows import MS, replay, scheduler, threads, trace_data


def thread_span(cpu, ready, begin, end):
    """Runnable includes preemption. Unclassified off-CPU time need not be an IPC wait."""
    if begin >= end:
        raise ValueError("invalid thread interval")
    run = union_duration(cpu, begin, end)
    sched = union_duration(ready, begin, end)
    if run + sched != union_duration([*cpu, *ready], begin, end):
        raise ValueError("thread cannot be running and runnable at the same time")
    return run, sched, end - begin - run - sched


def observed_wakes(events, offset, main):
    """Pair a sched_waking with a sleep on the same thread, never a preemption."""
    asleep = None
    for stamp, waking, src, dst, _, state, _ in sorted(events):
        if waking:
            if dst == main and asleep is not None:
                yield asleep, stamp-offset
                asleep = None
        elif dst == main:
            asleep = None
        elif src == main:
            asleep = stamp-offset if state & 3 else None


def prelude(cpu, wakes, left, made):
    """Split CPU time at the last observed wake. With no wake all time is in the tail."""
    points = [t for start, t in wakes if left <= start < t < made]
    cut = max(points, default=left)
    return len(points), union_duration(cpu, left, cut), union_duration(cpu, cut, made)


def waiting(begin, end, first, second, received, leaving):
    """Partition the wait. GPU timestamps can overlap across physical submissions."""
    if not first or not second or not begin <= received <= leaving <= end:
        raise ValueError("missing parts or out-of-order completion")
    if any(a <= 0 or b <= a for a, b in first + second):
        raise ValueError("invalid GPU interval")
    last = max(b for _, b in first + second)
    if last > received:
        raise ValueError("completion precedes GPU end")
    both = union_duration(first + second, begin, received)
    a = union_duration(first, begin, received)
    b = union_duration(second, begin, received)
    return dict(first_only=both-b, second_only=both-a, overlap=a+b-both,
                gaps=max(0, last-begin)-both, to_receipt=received-max(begin, last),
                handlers=leaving-received, resume=end-leaving)


def split_evidence(passes, inputs, previous, leading):
    """Count first index observations on either side of a split, not inferred hits.

    The capture has no raw op offsets or helper byte budget. The matching
    passes are a cross-check on scheduling, never a replacement for decoding.
    """
    runs = defaultdict(list)
    for r in passes:
        if r["command"] != 2 or not r["is_display"] or r["load"] != 1 or r["store"] != 1:
            continue
        draws = r["draws"]
        e = inputs.get(r["tag"])
        if (not e or len(draws) < 2 or draws[0][2] != r["reach"] or
                any(op != 4103 or not box for _, op, box in draws) or
                any(box == r["reach"] for _, _, box in draws[1:])):
            continue
        runs[r["target"], e.v[3], r["reach"]].append((r, e))
    paired = [(r, e) for group in runs.values() if {r["chunk"] for r, _ in group} == {0, 1}
              for r, e in group]
    early = [e for _, e in paired if e.v[7] == 24]
    helper = [(r, e) for r, e in paired if e.v[7] == 20]
    return dict(paired=len(paired), predecessor=len(early),
                before_prior_return=sum(e.time < previous for e in early),
                later_chunk=len(helper), before_first_return=sum(e.time < leading for _, e in helper),
                later_pass_ns=(sum(r["gpu_ns"] for r, _ in helper)
                               if all(r["gpu_ns"] is not None for r, _ in helper) else None))


def analyze(path, *, wake_details=False):
    g = capture(path)
    uid = int((path / 'uid').read_text())
    actors = threads(path / 'threads', uid)
    start, end, sends = replay((path / 'local.input').read_text().splitlines())
    active, _, events, off = trace_data(path / 'run.pf', uid, 0, 1)
    marks, _, cpu, _, _, ready = scheduler(events, off, actors, start, end, 8*MS)
    wakes = list(observed_wakes(events, off, actors[0]))
    if wake_details:
        from wake_cycles import WakeCycles, roles
        timeline = WakeCycles(events, off, actors[0], cpu, sends, roles(path, uid))
    lo, hi = bound_clock(g, events, off)
    delta = (lo+hi)//2
    # The identity of a drawing does not depend on complete memory-shadow records.
    timing = defaultdict(list, {k: v for k, v in g.items() if k not in (22, 23, 24, 25)})
    batches = list(cycles(timing, delta, actors[0], marks))
    frames = frame_index(g, batches)
    writers = present_edges(g)
    indices = unique((e for e in g[65] if e.v[1:3] == (1, 0)), lambda e: e.v[0])
    skipped = []
    by_seq = defaultdict(list)
    for r in render_rows(g, frames, skipped):
        by_seq[r['queue'], r['seq']].append(r)
    if skipped:
        print("Incomplete commands", skipped, file=sys.stderr)
    posts = unique((e for e in g[4] if e.tid == actors[0]), lambda e: e.v[1:3])
    made, reply, leave, wait = (unique(g[i], lambda e: e.v[0]) for i in [1, 5, 6, 7])
    parts = defaultdict(list)
    enter = unique(g[20], lambda e: e.v[0])
    committed = unique(g[27], lambda e: e.v[0])
    for e in g[21]:
        if e.v[1]:
            parts[e.v[1]].append(e)
    for batch in batches:
        q, s = batch['queue'], batch['first']
        if batch['count'] != 3 or not batch.get('present_key'):
            continue
        one, two, three = [posts[q, i].v[0] for i in range(s, s+3)]
        passes = by_seq[q, s] + by_seq[q, s+1]
        if not by_seq[q, s] or not by_seq[q, s+1]:
            continue
        def times(obj):
            out = []
            for e in parts[obj]:
                ticket = e.v[0]
                if not (ticket in enter and ticket in committed and
                        enter[ticket].v[1] == committed[ticket].v[1] == obj):
                    raise ValueError("part has no unique commit")
                out.append(e.v[4:6])
            return out
        first, second = times(one), times(two)
        a = made[one].time + delta
        prev = bisect_right(marks, a)-1
        t, u = wait[two].v[1]+delta, wait[two].time+delta
        if prev < 0 or prev+1 >= len(marks):
            raise ValueError("missing wake boundary")
        left, right = marks[prev:prev+2]
        if not (left+hi-lo < a <= t < u <= made[three].time+delta < right and
                right-left == round(batch['cycle']*MS)):
            raise ValueError("ambiguous cycle")
        ran, sched, other = thread_span(cpu, ready, left, a)
        count, prefix_cpu, tail_cpu = prelude(cpu, wakes, left, a)
        if prefix_cpu + tail_cpu != ran:
            raise ValueError("inconsistent main-thread split")
        segments = waiting(t, u, first, second, reply[two].time+delta, leave[two].time+delta)
        returns = [committed[e.v[0]].time for e in parts[two]]
        gap = min(x for x, _ in second)-max(returns)
        previous = max(committed[e.v[0]].time for e in parts[one])
        order = split_evidence(passes, indices, previous, min(returns))
        prior_gpu = prior_leave = None
        if (q, s-1) in writers and (q, s-1) in posts:
            obj = posts[q, s-1].v[0]
            if obj in leave and parts[obj] and all(e.v[5] > 0 for e in parts[obj]):
                prior_gpu = a-max(e.v[5] for e in parts[obj])
                prior_leave = made[one].time-leave[obj].time
        # Subsets of gaps. Do not add these to the partition of the wait.
        gpu_begin = max(t, min(x for x, _ in first + second))
        handoff = max(0, min(x for x, _ in second)-max(t, max(y for _, y in first)))
        times_ns = dict(cycle=right-left, before=a-left, running=ran, runnable=sched,
                        cpu_before_last_wake=prefix_cpu, cpu_after_last_wake=tail_cpu,
                        cpu_encode_to_wait=union_duration(cpu, a, t),
                        cpu_during_wait=union_duration(cpu, t, u),
                        cpu_tail=union_duration(cpu, u, right),
                        off_cpu=other, busy_before=union_duration(active, left, a),
                        encode_to_wait=t-a, wait=u-t, **segments,
                        lead=gpu_begin-t, busy_lead=union_duration(active, t, gpu_begin),
                        gpu_handoff=handoff,
                        third_delay=made[three].time+delta-u, tail=right-u,
                        second_margin=gap, from_prior_gpu=prior_gpu, from_prior_leave=prior_leave)
        for num in (1, 2):
            full = [r for r in passes if r['command'] == num and r['is_display']
                    and r['full_preload']]
            times_ns[f'full_passes_{num}'] = (sum(r['gpu_ns'] for r in full)
                                              if all(r['gpu_ns'] is not None for r in full)
                                              else None)
        details = timeline.span(left, a, wakes) if wake_details else {}
        yield dict(queue=q, second=s+1, present=batch['present_key'], clock_width_ns=hi-lo, **details,
                   prelude_wakes=count, **order,
                   **{k: v/MS if v is not None else None for k, v in times_ns.items()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wake-details', action='store_true',
                        help='separate the first run, repeated wakes, thread peers and input times')
    parser.add_argument('capture', type=Path)
    args = parser.parse_args()
    rows = list(analyze(args.capture, wake_details=args.wake_details))
    if not rows:
        sys.exit("No complete three-command cycles")
    writer = csv.DictWriter(sys.stdout, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
