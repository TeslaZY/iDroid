#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join canvas writes to one tile and compositor reads within a single capture.

Choose a tile size unique within the tile grid. Sizes select candidates only.
Join using the exact image, revision and ownership tuple. A sample isn't a
present, and a new revision doesn't imply different pixels. Never mix boots.
"""
import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

from composite_versions import COLOR, DRAW, SOURCE
from pass_times import HEADER


def timing(line):
    header = HEADER.search(line)
    if not header or header[3] != 'false' or '?' in header.group(1, 2):
        return
    start, ns, record, commit, scheduled, end = map(int, header.group(1, 2, 4, 5, 6, 7))
    if not 0 < record <= commit <= scheduled <= start < start + ns <= end:
        return
    tag = re.match(r' cb=([0-9a-f]+) ', line[header.end():])
    if not tag:
        return
    return int(tag[1], 16) >> 40, start, scheduled, ns, line[header.end()+tag.end():]


def passes(body, ns):
    for token in body.split():
        row = COLOR.fullmatch(token)
        if not row or row[3] != 'BGRA8Unorm' or int(row[6]) > ns:
            continue
        sources = []
        for draw in row[5][1:].split(';'):
            fields = draw.split(',')
            if not DRAW.fullmatch(','.join(fields[:5])) or not all(
                    SOURCE.fullmatch(f) for f in fields[5:]):
                break
            sources.extend(tuple(f.split(':')[1:]) for f in fields[5:])
        else:
            yield row[1], row[2], sources


def coverage(begin, end, spans):
    """Union of observed work inside one wait. Overlap does not imply causality."""
    cursor, total = begin, 0
    for a, b in sorted(spans):
        if a >= end:
            break
        lower, upper = max(cursor, a), min(end, b)
        if lower < upper:
            total += upper - lower
            cursor = upper
    return total


def report(lines, producer, compositor, canvas, tile):
    if producer == compositor or canvas == tile:
        raise ValueError("use separate contexts and a distinct tile size")
    writes, tiles = defaultdict(list), defaultdict(list)
    reads, spans = [], []
    for line in lines:
        record = timing(line)
        if not record:
            continue
        ctx, start, scheduled, ns, body = record
        if ctx == compositor:
            spans.append((start, start + ns))
        for size, version, sources in passes(body, ns):
            if ctx == producer:
                if size == canvas:
                    writes[version].append((start, start - scheduled, ns))
                if size == tile and len(sources) == 1 and sources[0][0] == canvas:
                    tiles[version].append((start, sources[0][1]))
            if ctx == compositor:
                reads.extend((start, img) for dim, img in sources if dim == tile)
    # Reject ambiguous producers, missing writes at capture edges, and reversed
    # command times. GPU start ordering is a consistency check, not a fence.
    linked = Counter()
    for when, img in reads:
        if len(tiles[img]) != 1:
            continue
        copied, source = tiles[img][0]
        if len(writes[source]) == 1 and writes[source][0][0] <= copied <= when:
            linked[source] += 1
    timings = [g[0] for g in writes.values() if len(g) == 1]
    # Weight each observed canvas write separately, even if two waits overlap.
    slow = [(t-d, t) for t, d, _ in timings if d * 60 > 1_000_000_000]
    waited = sum(b-a for a, b in slow)
    covered = sum(coverage(a, b, spans) for a, b in slow)

    def p95(field):
        if not timings:
            return None
        values = sorted(v[field] for v in timings)
        return round(values[int(len(values)*0.95)] / 1e6, 3)

    return dict(canvas_writes=len(timings), sample_refs=len(reads),
                sampled_versions=len({img for _, img in reads}),
                linked_refs=sum(linked.values()), linked_canvases=len(linked),
                wait_p95_ms=p95(1), command_p95_ms=p95(2), slow_writes=len(slow),
                slow_overlap_pct=round(100 * covered / waited, 2) if waited else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producer", required=True, type=int)
    parser.add_argument("--compositor", required=True, type=int)
    parser.add_argument("--canvas", required=True)
    parser.add_argument("--tile", required=True)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    for path in args.logs:
        with path.open(errors="replace") as data:
            print(path.name, report(data, args.producer, args.compositor, args.canvas, args.tile))
