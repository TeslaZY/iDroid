#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""List large bound inputs beside same-command timings. Never join ids across boots.

S11 supplies a commit entry marker. Older P4b traces lack it and can give
only the wider interval from the last observed encoding event. S12 times
the two sync operations separately. Repeated inputs share their CB's time.
"""
import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

from buffer_detail import read
from command_stages import read_events
from completion_edges import unique
from stall_windows import MS


def surface_uploads(markers, start, end):
    """Time each call inside the takeSurfaceSyncs loop, including seed checks.

    Only the S11 and P4b archive probes wrap the loop in op 13. Never
    interpret a partial span as evidence that the call wasn't made.
    """
    spans = []
    pending = None
    for e in markers:
        _, _, surface, tail = e.v[:4]
        if (e.pid != start.pid or e.tid != start.tid or not start.time <= e.time <= end.time
                or tail not in (0, 1)):
            raise ValueError("surface check outside the commit interval")
        if not tail and pending is None:
            pending = e
        elif (tail and pending is not None and surface == pending.v[2]
              and e.time >= pending.time):
            spans.append((surface, e.time-pending.time))
            pending = None
        else:
            raise ValueError("unpaired surface check")
    if pending is not None:
        raise ValueError("truncated surface check")
    return spans


def archive(events, p4):
    marks = unique((e for e in events if e.kind == 43 and e.v[1] == 7), lambda e: e.v[0])
    entries = {} if p4 else unique((e for e in events if e.kind == 51), lambda e: e.v[0])
    encoder, checks = defaultdict(list), defaultdict(list)
    for e in events:
        if e.kind in (46, 47, 56, 57):
            encoder[e.v[0]].append(e)
        elif e.kind == 44 and e.v[0] == 13:
            checks[e.v[1]].append(e)
    for post in (e for e in events if e.kind == 42):
        queue, seq, cb = post.v[:3]
        tags = encoder[cb]
        if cb not in marks or not tags or (not p4 and cb not in entries):
            continue
        start = max(tags, key=lambda e: e.time) if p4 else entries[cb]
        end = marks[cb]
        if not (start.tid == end.tid == post.tid and
                start.pid == end.pid == post.pid and start.time <= end.time <= post.time):
            continue
        bound = [e.v for e in tags if e.kind == 46 and e.v[1] == 3]
        a8 = {v[2] for v in bound if v[7] == 1}
        if not a8:
            continue
        large = sorted({(w, h, obj, surface) for _, _, obj, _, surface, w, h, fmt, *_ in bound
                        if w*h >= 1024**2 and fmt == 80})
        spans = surface_uploads(checks[cb], start, end)
        yield dict(queue=queue, seq=seq, cb=cb, a8=len(a8),
                   begin="last-encode" if p4 else "commit", envelope_ms=(end.time-start.time)/MS,
                   surface_checks=len(spans), surface_ms=sum(t for _, t in spans)/MS,
                   checked_surfaces=" ".join(str(surface) for surface, _ in spans),
                   large_bgra=" ".join(f"{w}x{h}/{obj:#x}/{io}" for w, h, obj, io in large))


def paired(g):
    """Keep surface checks, actual copy requests, and ordinary merges separate."""
    posts = unique(g[4], lambda e: e.v[0])
    windows = [unique(g[k], lambda e: e.v[0]) for k in (10, 11, 3)]
    large, uses, checks, transfers = (defaultdict(set) for _ in range(4))
    for e in g[9]:
        large[e.v[0]].add(e.v[1:10])
    for e in g[16]:
        cb, shadow, size, obj = e.v[:4]
        if obj:
            uses[cb, obj].add((shadow, size))
    for e in g[12]:
        checks[e.v[0], e.v[2]].add(e)
    for e in g[13]:
        transfers[e.v[0], e.v[2]].add(e)
    merges = defaultdict(list)
    for e in g[15]:
        if e.v[3] == 1:
            merges[e.v[0], e.v[2], e.v[4]].append(e)
    for cb, post in posts.items():
        if any(cb not in t for t in windows):
            continue
        sync, names, shadows = (t[cb] for t in windows)
        if not (sync.tid == names.tid == shadows.tid and
                sync.v[1] <= sync.time <= names.v[1] <= names.time <=
                shadows.v[1] <= shadows.time):
            raise ValueError("inconsistent commit phases")
        for obj, w, h, fmt, buf, root, io, offset, pitch in sorted(large[cb]):
            def within(e, phase):
                return e.tid == phase.tid and phase.v[1] <= e.v[1] <= e.time <= phase.time

            results = [e for key in uses[cb, obj] for e in merges[(cb,) + key] if within(e, shadows)]
            matched = results[0] if len(results) == 1 else None
            probes = [e for e in checks[cb, io] if io and within(e, sync)]
            copies = [e for e in transfers[cb, io] if io and within(e, sync)]
            yield dict(queue=post.v[1], seq=post.v[2], cb=cb, texture=obj, width=w, height=h,
                       fmt=fmt, buffer=buf, offset=offset, pitch=pitch, root=root, surface=io,
                       sync_ns=sync.time-sync.v[1], name_ns=names.time-names.v[1],
                       all_shadows_ns=shadows.time-shadows.v[1],
                       surface_checks=len(probes), surface_ns=sum(e.time-e.v[1] for e in probes),
                       requested_bytes=sum(e.v[3] for e in copies), merge_count=len(results),
                       shadow=matched.v[2] if matched else "", size=matched.v[4] if matched else "",
                       changed=matched.v[6] if matched else "",
                       merge_ns=matched.time-matched.v[1] if matched else "")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path, help="stopped .bin or directory with paired traces")
    ap.add_argument("--p4", action="store_true", help="use the older P4 marker layout")
    args = ap.parse_args()
    if args.source.is_dir():
        rows = list(paired(read(args.source)[0]))
    else:
        rows = list(archive(read_events(args.source), args.p4))
    if not rows:
        raise ValueError("no complete matching samples")
    out = csv.DictWriter(sys.stdout, rows[0])
    out.writeheader()
    out.writerows(rows)
