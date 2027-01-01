#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check S11's creation/completion ordering by queue and sequence, never nearest time."""
import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

from command_stages import clock_bounds, read_events, resources, stages
from stall_windows import MS, overlap, replay, scheduler, threads, trace_data


def ordered_durations(points):
    if any(x > y for x, y in zip(points, points[1:])):
        raise ValueError("out-of-order completion delivery")
    return [(b - a) / MS for a, b in zip(points, points[1:])]


def unique(events, key):
    table = {}
    for event in events:
        ident = key(event)
        if ident in table:
            raise ValueError("ambiguous command identity")
        table[ident] = event
    return table


def shadow_envelope(enter, flags, post, main, cpu, low, high):
    """S11 only. Event 51 precedes rgfxShadowsSyncIn; 43.7 follows it.

    This includes surface preparation and the upload/handler bookkeeping.
    It bounds the sync inside commit, not any other call of syncIn().
    """
    if (enter.v[0] != flags.v[0] or flags.v[0] != post.v[2] or flags.v[1] != 7
            or not enter.tid == flags.tid == post.tid == main or low > high
            or not enter.time <= flags.time <= post.time):
        raise ValueError("unpaired shadow envelope")
    wall = flags.time - enter.time
    # Enclose every admissible clock shift and the scheduling-edge tolerance.
    running = overlap(cpu, enter.time+low-1000, flags.time+high+1000)
    return wall/MS, min(wall, running)/MS


def edges_for(events, cycles, main, low, high, cpu):
    posted = unique((e for e in events if e.kind == 42), lambda e: e.v[:2])
    receipts = unique((e for e in events if e.kind == 43 and 1 <= e.v[1] <= 6),
                      lambda e: e.v[:2])
    created = unique((e for e in events if e.kind == 40), lambda e: e.v[2])
    enters = unique((e for e in events if e.kind == 51), lambda e: e.v[0])
    flags = unique((e for e in events if e.kind == 43 and e.v[1] == 7), lambda e: e.v[0])
    spans = unique((e for e in events if e.kind == 44 and
                    (e.v[0] == 1 and e.tid == main or e.v[0] == 17)),
                   lambda e: (e.v[0], e.v[1], bool(e.v[3])))
    tags = defaultdict(list)
    for e in events:
        if e.kind in (46, 47):
            tags[e.v[0]].append(e)
    previous = {}
    for r in cycles:
        q, seq = r['queue'], r['seq']
        first = posted[q, seq].v[2]
        second = posted[q, seq+1].v[2]
        nxt = posted.get((q, seq+2))
        _, _, _, _, bound, meta = resources(tags[first], (3408, 2272))
        a8 = {obj for obj in bound if meta[obj][-1] == 1}
        row = dict(queue=q, seq=seq, posts=r['posts'], cycle=r['cycle'],
                   a8=len(a8), active_a8_pixels=sum(meta[obj][1]*meta[obj][2] for obj in a8),
                   repeated_a8=len(a8 & previous[q]) if q in previous else None)
        for i in range(r['posts']):
            post = posted[q, seq+i]
            obj = post.v[2]
            wall, running = shadow_envelope(enters[obj], flags[obj], post, main, cpu, low, high)
            row[f"shadow_wall_max{i+1}"] = wall
            row[f"shadow_cpu_max{i+1}"] = running
        row["pre_cpu_other_min"] = max(0, r["prep_cpu"] - row["shadow_cpu_max1"]
                                        - row["shadow_cpu_max2"])
        previous[q] = a8
        receipt = receipts.get((second, 1))
        if receipt and receipt.v[2:4] != (seq+1, 0):
            raise ValueError("invalid second receipt")
        if nxt and receipt and nxt.v[2] in created and created[nxt.v[2]].tid == main:
            start = created[nxt.v[2]].time
            leave = spans[17, second, False].time
            row.update(next_after_receipt=(start-receipt.time)/MS, next_after_leave=(start-leave)/MS)
        elif r['posts'] == 3:
            raise ValueError("incomplete forced wait")
        if r['posts'] == 3:
            begin = spans[1, second, False].time
            end = spans[1, second, True].time
            first_run = receipts[first, 1].v[6]
            if not 0 < first_run <= receipt.v[6]:
                raise ValueError("invalid GPU start order")
            parts = ordered_durations([receipt.time, receipts[second, 3].time,
                                       receipts[second, 4].time, receipts[second, 5].time,
                                       leave, end, start])
            row.update(to_delivery=parts[0], scheduling_and_signal=parts[1],
                       writeback_and_handlers=parts[2], retire=parts[3],
                       leave_to_resume=parts[4], resume_to_create=parts[5],
                       wait=(end-begin)/MS, gpu_in_wait=r['first']+r['second'],
                       first_later=first_run > begin+high,
                       second_later=receipt.v[6] > begin+high,
                       ambiguous_first=begin+low <= first_run <= begin+high,
                       outside_wait=r['cycle']-r['wait'])
        yield row


def capture(folder, uid):
    guest = read_events(folder / 'idroid-s11cb.bin')
    start, stop, _ = replay((folder / 'local.input').read_text().splitlines())
    runs, freq, edges, off = trace_data(folder / 'run.pf', uid, 0, 1)
    actors = threads(folder / 'threads', uid)
    lo, hi = clock_bounds(guest, edges, off)
    marks, _, cpu, _, _, ready = scheduler(edges, off, actors, start, stop, 8*MS)
    cycles, skipped = stages(guest, (lo+hi)//2, marks, actors[0], cpu, ready, runs,
                             (3408, 2272), freq)
    if not cycles:
        raise ValueError("no complete cycles")
    print("excluded by post count", dict(skipped), file=sys.stderr)
    return list(edges_for(guest, cycles, actors[0], lo, hi, cpu))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--uid', required=True, type=int)
    args = parser.parse_args()
    rows = capture(args.folder, args.uid)
    writer = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for row in rows for k in row)))
    writer.writeheader()
    writer.writerows(rows)
