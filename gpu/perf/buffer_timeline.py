#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Align the detail probe's guest, Vulkan and present events by identity.

A CB can contain multiple physical submissions. Do not treat the guest's
reported duration as the duration of the interval covered by all parts.
A present ending at show_ready is not a SurfaceFlinger presentation ID.
"""
import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

from buffer_detail import bindings, read, use_rows
from command_stages import Event, clock_bounds
from completion_edges import unique
from stall_windows import MS, replay, scheduler, threads, trace_data


def union_duration(spans, begin, end):
    """Union clipped to a half-open interval, avoiding nested time charges."""
    total = 0
    cursor = begin
    for a, b in sorted(spans):
        if b < a:
            raise ValueError("backwards interval")
        total += max(0, min(b, end) - max(a, cursor))
        cursor = max(cursor, b)
    return total


def a8_footprint(tex, size, endpoints):
    """Estimate only the recorded 2D A8 plane, including pitch. Not a safe read mask.

    Neither array slices nor indirect readers can be inferred from these fields.
    An endpoint outside an interval proves that at least one byte changed outside.
    Endpoints inside don't establish containment of the other changes.
    """
    if not tex or len({v[1] for v in tex}) != 1:
        return None
    spans = []
    for resource, parent, w, h, fmt, offset, pitch, writes, bound in tex:
        end = offset + pitch*h
        if not (resource and parent and bound and not writes and fmt == 1 and
                0 < w <= pitch and h > 0 and end <= size):
            return None
        spans.append((offset, end))
    outside = any(not any(a <= p < b for a, b in spans) for p in endpoints)
    return union_duration(spans, 0, size), outside


def shadow_sources(g):
    """One shadow per CB and direction. Report mixed bindings conservatively."""
    uses = defaultdict(set)
    for e in g[16]:
        obj, shadow, size, resource, parent, w, h, fmt, offset, pitch, writes, bound = e.v
        uses[obj, shadow, size].add((resource, parent, w, h, fmt, offset, pitch, writes, bound))
    resident = {e.v[:3] for e in g[17]}
    sources = defaultdict(Counter)
    for e in g[15]:
        cb, begin, shadow, direction, size, dirty, changed, start, end, full = e.v[:10]
        if not (direction in (1, 2) and begin <= e.time and full*8 <= changed <= size
                and (not changed or start < end <= size)):
            raise ValueError("invalid guest range")
        group = uses[cb, shadow, size]
        tex = [v for v in group if any(v[1:5])]
        if (cb, shadow, size) in resident:
            src = "resident+explicit" if group else "resident"
        elif not group:
            src = "unclassified"
        elif not tex:
            src = "buffer"
        elif len(tex) != len(group):
            src = "mixed"
        elif any(not v[1] for v in tex):
            src = "texture-no-parent"
        elif all(v[4] == 1 for v in tex):
            src = "A8"
        else:
            src = "other-texture"
        counts = sources[direction, src]
        counts.update(uses=1, unchanged=int(not changed), bytes=size, dirty=dirty,
                      delta=changed, ns=e.time-begin, span=end-start if changed else 0)
        if direction == 1 and src == "A8":
            footprint = a8_footprint(tex, size, (start, end-1) if changed else ())
            if footprint is not None:
                pitch_bytes, outside = footprint
                counts.update(plane_uses=1, plane_bytes=pitch_bytes, shadow_bytes=size,
                              outside_endpoint=int(outside))
    return sources


def bound_clock(g, edges, offset):
    # Convert the S12 CB receipt layout to the fields used by S11's clock fit.
    guest = []
    for k, events in g.items():
        if k >= 20:
            continue
        for e in events:
            v = (e.v[0], 1, e.v[1], e.v[4], 0, 0, e.v[2], e.v[3])
            guest.append(Event(43 if k == 5 else 0, e.time, 1, e.tid, v))
    return clock_bounds(sorted(guest, key=lambda e: e.time), edges, offset)


def present_edges(g):
    """Only pair an announced writer if it survived both queue checks.

    push filters absent queues, unpublished serials and replaced posters.
    A front sampled by show_ready may be waiting for several things at once.
    """
    announced = unique(g[30], lambda e: e.v[0])
    queued = unique(g[32], lambda e: e.v[0])
    ready = unique(g[34], lambda e: e.v[0])
    writers, blocked = defaultdict(list), defaultdict(list)
    for e in g[31]:
        writers[e.v[0]].append(e)
    for e in g[33]:
        blocked[e.v[0]].append(e)
    candidates = defaultdict(list)
    for key in announced.keys() & queued.keys() & ready.keys():
        begin, push, show = announced[key], queued[key], ready[key]
        names, samples = writers[key], blocked[key]
        if not (begin.v[1] == show.v[1] and
                begin.v[2] == len(names) == push.v[2] == show.v[2] and
                begin.time <= push.time <= show.time and
                all(begin.time <= e.time <= push.time for e in names) and
                all(push.time <= e.time <= show.time for e in samples)):
            continue
        ids = {e.v[1:3] for e in names}
        if len(ids) != len(names) or any(e.v[1] and e.v[1:3] not in ids for e in samples):
            continue
        for writer in ids:
            candidates[writer].append(dict(
                present_key=key, queue_ms=(show.time-push.time)/MS,
                queued_ahead=push.v[1], writer_blocked=int(any(e.v[1:3] == writer for e in samples)),
                fill_blocked=int(any(e.v[3] for e in samples)),
                signal_blocked=int(any(e.v[4] for e in samples))))
    return {writer: entries[0] for writer, entries in candidates.items() if len(entries) == 1}


def cycles(g, delta, main, marks):
    # Only the same WindowServer queue and consecutive sequence numbers.
    posts = sorted((e for e in g[4] if e.tid == main), key=lambda e: e.time)
    unique(posts, lambda e: e.v[1:3])
    unique(posts, lambda e: e.v[0])
    created, receipt, leaves, waits = [unique(g[k], lambda e: e.v[0]) for k in (1, 5, 6, 7)]
    done = unique(g[21], lambda e: e.v[0])
    copy = unique(g[26], lambda e: e.v[0])
    grouped = defaultdict(list)
    for e in g[20]:
        grouped[e.v[1]].append(e)
    views = defaultdict(list)
    for e in g[15]:
        views[e.v[0]].append(e)
    presented = present_edges(g)
    ordinary = defaultdict(list)
    for r in use_rows(g):
        ordinary[r["part"]].append(r)
    ranges = {e.v[1]: (e.v[4], e.time) for e in g[22]}
    skipped = Counter()
    for left, right in zip(marks, marks[1:]):
        batch = [e for e in posts if left <= e.time+delta < right]
        n = len(batch)
        if n not in (2, 3):
            skipped["batch size", n] += 1
            continue
        queue, first = batch[0].v[1:3]
        ids = [p.v[0] for p in batch]
        if not all(e.v[1:3] == (queue, first+i) and ids[i] in created and
                   created[ids[i]].v[1] == queue and created[ids[i]].tid == main
                   and left <= created[ids[i]].time+delta <= e.time+delta
                   for i, e in enumerate(batch)):
            skipped["sequence"] += 1
            continue
        if [obj for obj in ids if obj in waits] != ([ids[1]] if n == 3 else []):
            skipped["wait pattern"] += 1
            continue
        row = dict(queue=queue, first=first, count=n, cycle=(right-left)/MS)
        if n == 3:
            wait = waits[ids[1]]
            a, b = wait.v[1]+delta, wait.time+delta
            if not left < a <= b <= created[ids[2]].time+delta < right or wait.tid != main:
                raise ValueError("inconsistent synchronous wait")
            row.update(pre=(a-left)/MS, wait=(b-a)/MS, tail=(right-b)/MS)
        else:
            a = b = right
        gpu, copies, merges, comparisons = [], [], [], []
        for i, obj in enumerate(ids[:2]):
            if obj not in receipt or obj not in leaves or not grouped[obj]:
                break
            received = receipt[obj]
            if received.v[1] != first+i or received.v[4]:
                raise ValueError("missing or unsuccessful receipt")
            if n == 3 and i == 1:
                if not a <= received.time+delta <= leaves[obj].time+delta <= b:
                    break
                row.update(delivery=(leaves[obj].time-received.time)/MS,
                           resume=(b-leaves[obj].time-delta)/MS)
            times = []
            for s in grouped[obj]:
                ticket = s.v[0]
                if ticket not in done or ticket not in copy:
                    break
                finish, sync = done[ticket], copy[ticket]
                x, y = finish.v[4:6]
                if not (obj == finish.v[1] == sync.v[1] and 0 < x <= y
                        and s.time <= sync.v[2] <= sync.time <= finish.time):
                    break
                times.append((x, y))
                copies.append((sync.v[2], sync.time))
            if len(times) != len(grouped[obj]):
                break
            scans = [r for s in grouped[obj] for r in ordinary[s.v[0]]]
            for r in scans:
                begin, end = ranges[r["ticket"]]
                sync = copy[r["part"]]
                if not sync.v[2] <= begin <= end <= sync.time:
                    raise ValueError("copy-in outside submit part")
                comparisons.append((begin, end))
            row[f"ordinary_bytes{i+1}"] = sum(r["scan"] for r in scans)
            row[f"ordinary_delta{i+1}"] = sum(r["changed"] for r in scans)
            row[f"ordinary_dirty_pages{i+1}"] = sum(r["dirty_pages"] for r in scans)
            row[f"ordinary_unknown_bytes{i+1}"] = sum(r["scan"] for r in scans if not r["site"])
            gpu.extend(times)
            merges.extend((e.v[1]+delta, e.time+delta) for e in views[obj] if e.v[3] == 1)
            row[f"gpu{i+1}"] = union_duration(times, 0, 1 << 64)/MS
        else:
            for label, spans in (("copy", copies), ("merge", merges), ("gpu", gpu),
                                 ("ordinary", comparisons)):
                row[label+"_pre"] = union_duration(spans, left, a)/MS
                row[label+"_wait"] = union_duration(spans, a, b)/MS
            row.update(presented.get((queue, first+n-1), {}))
            yield row
            continue
        skipped["incomplete completion"] += 1
    print("excluded", dict(skipped), file=sys.stderr)


def analyze(folder):
    g, counts = read(folder)
    bindings(g, counts)
    for key, v in shadow_sources(g).items():
        print(key, dict(v), file=sys.stderr)
    uid = int((folder / 'uid').read_text())
    start, stop, _ = replay((folder / 'local.input').read_text().splitlines())
    actors = threads(folder / 'threads', uid)
    _, _, edges, off = trace_data(folder / 'run.pf', uid, 0, 1)
    lo, hi = bound_clock(g, edges, off)
    print("clock bounds", lo, hi, file=sys.stderr)
    marks, *_ = scheduler(edges, off, actors, start, stop, 8*MS)
    rows = list(cycles(g, (lo+hi)//2, actors[0], marks))
    if not rows:
        raise ValueError("no complete doublets or triplets")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    result = analyze(parser.parse_args().folder)
    writer = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for row in result for k in row)))
    writer.writeheader()
    writer.writerows(result)
