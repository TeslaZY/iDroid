#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Correlate diagnostic host flow records with one boot's M2V pass trace.

A flow cb gives the producer PID, queue, sequence and command tag. A flow
write names the IOSurface written by that queue and sequence. flow op has
only a host thread ID, so the next view is a hint, never a proven call edge.
Use a corner tile with a unique size in the grid. GPU end to tile recording
is an observed interval, not necessarily a dependency. A compositor read
does not establish what the panel displayed.
"""
import argparse
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

from canvas_delivery import coverage, passes, timing
from pass_times import HEADER


def intervals(lines, producer, compositor, canvas, tile):
    if producer == compositor or canvas == tile:
        raise ValueError('need distinct contexts and sizes')
    commands = defaultdict(list)
    writes = defaultdict(set)
    views = defaultdict(list)
    operations = []
    images = defaultdict(list)
    copies = defaultdict(list)
    readers = defaultdict(list)
    for line in lines:
        if 'flow ' in line:
            fields = line.split('flow ', 1)[1].split()
            try:
                if len(fields) >= 7 and fields[0] == 'cb':
                    commands[fields[-1]].append((int(fields[2]), fields[-3], int(fields[-2])))
                elif len(fields) == 5 and fields[0] == 'write':
                    writes[fields[2], int(fields[3])].add(int(fields[4]))
                elif len(fields) >= 8 and fields[0] == 'view':
                    views[fields[3]].append((int(fields[1]), int(fields[4]), int(fields[-2])))
                elif (len(fields) == 7 and fields[0] == 'op' and fields[4] == '4'
                      and fields[5] in ('101', '102', '109')):
                    operations.append((int(fields[1]), int(fields[2]), fields[3], fields[5]))
            except ValueError:
                continue
        record = timing(line)
        if not record:
            continue
        ctx, start, _, ns, body = record
        tag = line.split(' cb=', 1)[1].split()[0]
        for size, key, sources in passes(body, ns):
            if ctx == producer:
                if size == canvas:
                    images[key].append((start + ns, tag))
                if size == tile and len(sources) == 1 and sources[0][0] == canvas:
                    copies[key].append((int(HEADER.search(line)[4]), start + ns, tag, sources[0][1]))
            elif ctx == compositor:
                for dim, source in sources:
                    if dim == tile:
                        readers[source].append((start, tag))

    # Avoid assigning an allocation to a producer when the thread served
    # multiple observed processes. Only count surface requests immediately
    # preceding a view of a surface the command actually writes.
    owners = {}
    for tid, events in views.items():
        events.sort()
        pids = {e[1] for e in events}
        if len(pids) == 1:
            owners[tid] = pids.pop()
    spans = defaultdict(list)
    for a, b, tid, op in operations:
        if tid not in owners or b <= a:
            continue
        surface = None
        if op == '109':
            events = views[tid]
            i = bisect_left(events, (b,))
            if i == len(events) or events[i][0] - b >= 5_000_000:
                continue
            surface = events[i][2]
        spans[owners[tid]].append((a, b, op, surface))

    for version, matches in copies.items():
        if len(matches) != 1:
            continue
        recording, end, tag, source = matches[0]
        if len(images[source]) != 1 or len(commands[tag]) != 1:
            continue
        begin, origin = images[source][0]
        if recording <= begin or len(commands[origin]) != 1:
            continue
        pid, queue, seq = commands[tag][0]
        if commands[origin][0][:2] != (pid, queue) or commands[origin][0][2] >= seq:
            continue
        targets = writes[queue, seq]
        if not targets:
            continue
        by_op = defaultdict(list)
        for a, b, op, surface in spans[pid]:
            if a < recording and b > begin and (surface is None or surface in targets):
                by_op[op].append((a, b))
        read = min(((s, t) for s, t in readers[version] if s >= end), default=None)
        consumer = commands[read[1]][0] if read and len(commands[read[1]]) == 1 else None
        yield dict(queue=queue, canvas=commands[origin][0][2], tile=seq,
                   reader=(consumer[1], consumer[2]) if consumer else None,
                   gap_ms=(recording - begin) / 1e6,
                   read_ms=(read[0] - begin) / 1e6 if read else None,
                   **{name: coverage(begin, recording, by_op[op]) / 1e6
                      for op, name in [('101', 'alloc_ms'), ('102', 'free_ms'), ('109', 'surface_ms')]})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--producer', type=int, required=True)
    parser.add_argument('--compositor', type=int, required=True)
    parser.add_argument('--canvas', required=True)
    parser.add_argument('--tile', required=True)
    parser.add_argument('logs', type=Path, nargs='+')
    args = parser.parse_args()
    for path in args.logs:
        with path.open(errors='replace') as stream:
            rows = list(intervals(stream, args.producer, args.compositor, args.canvas, args.tile))
        slow = [r for r in rows if r['gap_ms'] > 1000 / 60]
        print(path.name, 'positive gaps', len(rows), 'over 16.67 ms', len(slow),
              {k: round(sum(r[k] for r in slow), 2)
               for k in ('gap_ms', 'surface_ms', 'alloc_ms', 'free_ms')})
        for row in sorted(slow, key=lambda r: -r['gap_ms'])[:3]:
            print(row)
