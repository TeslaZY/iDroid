#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pair a cache use with its request, issued transfer and completion.

One surface may have multiple textures. Match only by queue, sequence and
block. Count a shared GPU interval once, and leave any missing link blank.
Logical cache bytes and shape bytes may overlap for direct fills.
"""

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

from buffer_detail import read

UNSET = (1 << 64) - 1


def indexed(events, key):
    groups = defaultdict(list)
    for e in events:
        groups[key(e)].append(e)
    return {k: rows[0] for k, rows in groups.items() if len(rows) == 1}


def decision(v):
    _, _, _, gen, held, host, current, _, flags, action, _, _ = v
    older, wrote = held == UNSET or gen > held, current > host
    if bool(flags & 1) != older or bool(flags & 2) != wrote:
        raise ValueError("inconsistent cache state")
    if flags & 64:
        return "error"
    if action == 1:
        return "video-pages"
    if action == 2:
        if older:
            return "first" if held == UNSET else "new-generation"
        if wrote:
            return "host-write"
        if flags & 4 and gen == held:
            return "unlock"
        raise ValueError("unexplained full fill request")
    if action == 3:
        return "buffer-needed" if flags & 32 else "shape-sync"
    if action != 0:
        raise ValueError("unknown cache action")
    return "keep-writer" if flags & 8 else "reuse"


def rows(g):
    commands = indexed(g[4], lambda e: e.v[1:3])
    names = indexed(g[18], lambda e: (e.v[0], e.v[2]))
    requests = indexed(g[40], lambda e: e.v[:3])
    issued = indexed(g[41]+g[42], lambda e: e.v[:3])
    finished = indexed(g[43], lambda e: e.v[:4])
    for use in g[40]:
        q, seq, block, gen, held, _, _, _, flags, action, follow, at = use.v
        if at > use.time:
            raise ValueError("inverted request interval")
        post = commands.get((q, seq))
        name = names.get((post.v[0], block)) if post else None
        surface = name.v[1] if name and name.v[3] == gen else ""
        key = q, seq, block
        row = dict(queue=q, seq=seq, block=block, surface=surface, generation=gen,
                   held="" if held == UNSET else held, request=decision(use.v),
                   deferred=int(action in (2, 3) and bool(flags & 16)), follow=follow,
                   decision_ns=use.time-at, issued="", cache_bytes="", shape_bytes="",
                   straight="", batch_first="", completed="", gpu_ns="")
        event = issued.get(key)
        if (action in (2, 3) and q and requests.get(key) is use and event
                and event.v[9] >= at and event.v[9] <= event.time
                and (event.kind == 42 or event.v[4] == gen)):
            row.update(issued="cache" if event.kind == 41 else "shapes",
                       cache_bytes=event.v[5], shape_bytes=event.v[6],
                       straight=event.v[7], batch_first=event.v[8])
            end = finished.get(event.v[:4])
            if end and end.time >= event.time and end.v[6] == event.v[8]:
                row["completed"] = 1
                start, stop = end.v[4:6]
                if event.v[8] and 0 < start <= stop:
                    row["gpu_ns"] = stop-start
        yield row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    groups, _ = read(parser.parse_args().folder)
    if not groups[40]:
        raise ValueError("no cache-use records")
    records = iter(rows(groups))
    first = next(records)
    writer = csv.DictWriter(sys.stdout, first)
    writer.writeheader()
    writer.writerow(first)
    writer.writerows(records)
