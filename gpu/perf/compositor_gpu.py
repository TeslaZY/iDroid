#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Estimate coverage of the optional structured host GPU hint from S12 traces.

Use scheduler swap wakes and return from presenting to the sink as timing
proxies, never as actual deliveries to Android. Use ordinal positions of
consecutive recorded presents, not inferred firmware swap IDs. A gap in the
real IDs can only invalidate a sample in the production collector.
"""
import argparse
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path
from statistics import median
import subprocess

from pass_rects import capture, group, one, present_edges
from present import presentations
from stall_windows import MS, replay, scheduler, threads, trace_data


def merged(parts):
    # decode/split.rs, Parts::merged: approximate busy time, not envelope.
    if not parts or any(a <= 0 or b <= a for a, b in parts):
        raise ValueError('missing GPU duration')
    start = min(a for a, _ in parts)
    return start, min(max(b for _, b in parts), start+sum(b-a for a, b in parts))


def samples(path):
    uid = int((path/'uid').read_text())
    actors = threads(path/'threads', uid)
    _, _, events, offset = trace_data(path/'run.pf', uid, 0, 1)
    start, stop, _ = replay((path/'local.input').read_text().splitlines())
    marks, *_ = scheduler(events, offset, actors, start, stop, 4*MS)
    sf = (path/'run.sf').read_text().splitlines()
    g = capture(path)
    heads = {e.v[0]: e.v[1:3] for e in g[49]}
    if len(heads) != len(g[49]) or len(set(heads.values())) != len(heads):
        raise ValueError('ambiguous command identity')
    queues = {q for q, _ in heads.values()}
    if len(queues) != 1:
        raise ValueError('expected one compositor queue')
    posts = defaultdict(list)
    done = group(g[21])
    for e in g[20]:
        posts[e.v[1]].append(e.v[0])
    jobs = []
    for cb, (q, seq) in heads.items():
        if not posts[cb] or any(tag not in done for tag in posts[cb]):
            continue  # clipped commands at the capture boundaries
        parts = [one(done, tag) for tag in posts[cb]]
        if any(e.v[1] != cb for e in parts):
            raise ValueError('part from a different command')
        jobs.append((max(e.time for e in parts), q, seq, *merged([e.v[4:6] for e in parts])))
    jobs.sort()
    accepted = {e.v[0] for e in g[36]}
    valid = {e['present_key'] for e in present_edges(g).values()}
    answers = group(g[35])
    frames = []
    for serial, entry in enumerate(g[30], 1):
        key = entry.v[0]
        i = bisect_right(marks, entry.time)
        if not i or key not in accepted or key not in valid or key not in answers:
            continue
        # Only a wake in the interval following the previous observed present.
        stamp = marks[i-1]
        if entry.time-stamp > 10*MS or (frames and stamp <= frames[-1][1]):
            continue
        frames.append((stamp, one(answers, key).time, serial, serial))
    if len(frames) < 3:
        raise ValueError('short capture')
    # A refresh transition outside the instrumented sub-interval does
    # not invalidate that sub-interval. Require a stable sample spanning
    # the last replayed instant before ignoring any subsequent modes.
    until = frames[-1][1]+2*MS
    cut = 0
    for pos, line in enumerate(sf, 1):
        fields = line.split()
        if len(fields) == 3 and until < int(fields[1]) < 2**63-1:
            cut = pos
            break
    if not cut:
        raise ValueError('no panel samples after replay')
    period, pairs = presentations(sf[:cut])
    if not pairs or pairs[0][0] > frames[0][0] or pairs[-1][0] < until:
        raise ValueError('panel samples do not span replay')
    return frames, jobs, period


def simulate(exe, frames, jobs, period, draw_delay, callback_delay):
    lines = []
    k = 0
    for start, answer, ticket, swap in frames:
        now = answer+draw_delay
        j = k
        while k < len(jobs) and jobs[k][0]+callback_delay <= now:
            k += 1
        lines.append(' '.join(map(str, [now, start, period, ticket, swap, k-j,
                                       *(v for item in jobs[j:k] for v in item[1:])])))
    result = subprocess.run([exe, '--replay-gpu-work'], text=True, check=True,
                            input='\n'.join(lines)+'\n', capture_output=True)
    rows = [tuple(map(int, line.split())) for line in result.stdout.splitlines()]
    if len(rows) != len(frames) or any(len(row) != 3 for row in rows):
        raise ValueError('incomplete simulation')
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', type=Path)
    parser.add_argument('captures', type=Path, nargs='+')
    args = parser.parse_args()
    for path in args.captures:
        frames, jobs, period = samples(path)
        for draw, delay in [(0, 0), (MS//2, 0), (MS, 0), (MS, MS//2), (2*MS, MS//2), (0, MS)]:
            rows = simulate(args.test.resolve(), frames, jobs, period, draw, delay)
            print(path.name, 'draw/callback lag ms', draw/MS, delay/MS, 'windows', len(rows),
                  'eligible', sum(a > 0 for a, _, _ in rows),
                  'reported', sum(b > 0 for _, b, _ in rows),
                  'median pre-swap ms', round(median(a for a, _, _ in rows)/MS, 3))


if __name__ == '__main__':
    main()
