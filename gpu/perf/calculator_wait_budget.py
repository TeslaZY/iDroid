#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Split complete calculator swap-wake cycles around host and GPU events."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from calculator_heavy import shaped
from calculator_layers import capture, present_edges, render_rows, update_forms
from pass_rects import group
from stall_windows import MS, overlap, replay, scheduler, split_intervals, threads, trace_data


def explore(path):
    events = capture(path)
    uid = int((path/'uid').read_text())
    start, stop, _ = replay((path/'local.input').read_text().splitlines())
    active, _, switches, offset = trace_data(path/'run.pf', uid, 0, 1)
    actors = threads(path/'threads', uid)
    marks, waits, cpu, *_ = scheduler(switches, offset, actors, start, stop, 4*MS)
    wake_ends = {(a, b): t for a, b, t in waits}
    intervals = list(split_intervals(marks, waits))
    starts = {(e.v[1], e.v[2]): e.time for e in events[49]}
    returns = {e.v[0]: e.time for e in events[27]}
    presents = present_edges(events)
    shown = {e.v[0] for e in events[36]}
    reads = group(events[65])
    rows = defaultdict(list)
    matches, exclusions = defaultdict(list), Counter()
    for row in render_rows(events, errors=[]):
        rows[row['queue'], row['seq']].append(row)
    keys = sorted(presents)
    used = set()
    for (q, old), (next_q, new) in zip(keys, keys[1:]):
        if q != next_q or new-old != 3 or presents[q,new]['present_key'] not in shown:
            exclusions['present grouping'] += 1
            continue
        first, second, third = [rows[q, seq] for seq in range(old+1,new+1)]
        if not all((first, second, third)) or len(update_forms(second, reads)) != 4:
            exclusions['complete pass sequence'] += 1
            continue
        first_head, third_head = starts[q,old+1], starts[q,new]
        first_part = min(first, key=lambda row: row['part_gpu_start'])
        gpu_start = first_part['part_gpu_start']
        first_end = max(row['part_gpu_end'] for row in first)
        second_start = min(row['part_gpu_start'] for row in second)
        second_end = max(row['part_gpu_end'] for row in second)
        third_start = min(row['part_gpu_start'] for row in third)
        submit = returns.get(first_part['part'])
        candidates = [(a,x,y,b) for (a,x),(_,y),(_,b) in intervals
                      if a <= first_head <= gpu_start <= first_end <= second_start <= second_end
                      and x <= second_end <= y <= third_head <= third_start and third_head < b]
        if len(candidates) != 1 or submit is None or candidates[0][0] in used:
            exclusions['ambiguous or clipped wake'] += 1
            continue
        a, x, y, b = candidates[0]
        used.add(a)
        signaled = wake_ends[x,y]
        duration = (b-a)/MS
        estimate = max(0, min(first_end, y)-max(x, gpu_start))/MS
        # Same-attachment shape from the captured ops. This is not a proof
        # that the corresponding scheduler turn admits the optimization.
        related = Counter(row['target'] for row in first if shaped(row))
        matches[max(related.values(), default=0) >= 4].append(dict(
            cycle=duration, cpu=overlap(cpu,a,b)/MS, gpu_wait=(y-x)/MS,
            first_in_wait=estimate, to_wait=(x-a)/MS, first=(first_end-gpu_start)/MS,
            notice=(y-second_end)/MS, gpu_gap=(second_start-first_end)/MS,
            submit=(submit-first_head)/MS, queue=(gpu_start-submit)/MS,
            wake=(y-signaled)/MS, second=(second_end-second_start)/MS,
            post=(b-y)/MS, first_active=overlap(active,x,max(x,gpu_start))/MS,
            preamble=(first_head-a)/MS, pre_cpu=overlap(cpu,a,first_head)/MS))
    return matches, exclusions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('traces', type=Path, nargs='+')
    for path in parser.parse_args().traces:
        samples, exclusions = explore(path)
        print(path.name, 'excluded', dict(exclusions))
        for heavy, rows in sorted(samples.items()):
            print('mixed shape', heavy, 'matched', len(rows),
                  'median', {k: round(median(r[k] for r in rows),3)
                             for k in ('cycle','cpu','gpu_wait','first_in_wait')})
            print('means', {k: round(mean(r[k] for r in rows),3) for k in
                            ('to_wait','first','gpu_gap','second','notice','wake','post',
                             'preamble','pre_cpu','submit','queue','first_active')})
            # Only subtract original in-wait overlap. Hold CPU and other
            # intervals fixed, intentionally ignoring changes in pacing.
            print('cycles above 33.33 ms after subtracting 0/5.5/8/all overlapping ms',
                  [sum(r['cycle']-min(r['first_in_wait'], n) > 1000/30 for r in rows)
                   for n in (0, 5.5, 8, float('inf'))])


if __name__ == '__main__':
    main()
