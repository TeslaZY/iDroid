#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join P1 swap groups or P2 wait neighbours to small alpha-to-colour motifs.

Event 46 records object mentions, not shader reads. Event 47 partitions the
stream at colour attachments, not at every possible encoder. Never use these
statistics as permission to merge passes or to alias backing allocations.
"""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path

from guest_times import index, load


def sections(events):
    result = []
    for e in events:
        if e.k == 47:
            _, target, resolve, action, store, slot = e.v[:6]
            if resolve or slot or not target:
                raise ValueError('unsupported colour attachment')
            result.append((target, action, store, []))
        elif e.k == 46 and e.v[1] in (1, 3):
            if not result:
                raise ValueError('unassigned mention')
            result[-1][3].append(e.v[2])
    return result


def group(streams, meta):
    """Return ordered pairs, later bindings by section, and adjacent writes."""
    parts = [sections(s) for s in streams]
    pairs, deltas = [], Counter()
    for x, action, store, refs in parts[0]:
        if (action, store, len(refs)) != (2, 1, 1):
            continue
        y = refs[0]
        root, surface, w, h, fmt = meta[x]
        if ((root, surface, fmt) == (0, 0, 80) and 0 < min(w, h)
                and max(w, h) <= 128 and meta[y][:2] == (0, 0) and meta[y][4] == 1):
            delta = (w - meta[y][2], h - meta[y][3])
            deltas[delta] += 1
            if delta == (0, 0):
                pairs.append((x, y))
    outputs = {x for x, _ in pairs}
    if len(outputs) != len(pairs):
        raise ValueError('ambiguous target')
    binds = defaultdict(list)
    adjacent = Counter()
    for i, part in enumerate(parts, 1):
        prev = None
        for j, (target, action, store, refs) in enumerate(part):
            for x in refs:
                if x in outputs:
                    binds[x].append((i, j, target))
            if target == prev:
                adjacent[meta[target][2:4], action, target in refs] += 1
            prev = target
    return pairs, binds, adjacent, deltas


def analyze(events, groups):
    if len({e.pid for e in events}) != 1:
        raise ValueError('expected one process')
    posts = [e for e in events if e.k == 42]
    by_key = index(posts, lambda e: e.v[:2])
    by_cb = index(posts, lambda e: e.v[2])
    done = index((e for e in events if e.k == 43 and e.v[1] == 1), lambda e: e.v[0])
    tags, meta = defaultdict(list), {}
    writes, bindings = Counter(), Counter()
    for e in events:
        if e.k in (46, 47):
            tags[e.v[0]].append(e)
        if e.k == 46:
            obj = e.v[2]
            if meta.setdefault(obj, e.v[3:8]) != e.v[3:8]:
                raise ValueError('ambiguous texture metadata')
            if e.v[1] == 2:
                writes[obj] += 1
            elif e.v[1] in (1, 3):
                bindings[obj] += 1
    stats, sources, outputs, adjacency = Counter(), set(), [], Counter()
    seen, sizes, largest = set(), Counter(), Counter()
    for queue, first, count in groups:
        if count < 2:
            raise ValueError('need at least two submissions')
        streams = []
        for seq in range(first, first + count):
            post = by_key.get((queue, seq))
            if not post or post.v[2] in seen or by_cb.get(post.v[2]) is not post:
                raise ValueError('missing, ambiguous or overlapping submission')
            cb = post.v[2]
            seen.add(cb)
            end = done.get(cb)
            if not end or end.v[2:4] != (seq, 0) or not tags[cb]:
                raise ValueError('missing or unsuccessful completion or trace')
            streams.append(tags[cb])
        pairs, readers, adjacent, deltas = group(streams, meta)
        sizes.update(deltas)
        adjacency.update(adjacent)
        sources.add(tuple(y for _, y in pairs))
        outputs.extend(x for x, _ in pairs)
        areas = sum(meta[x][2] * meta[x][3] for x, _ in pairs)
        uses = Counter(r for use in readers.values() for r in use)
        if uses:
            (i, j, dest), n = uses.most_common(1)[0]
            refs = sections(streams[i-1])[j][3]
            largest[i, j, meta[dest][2:4], n, len(refs)] += 1
        per_cb = tuple(sum(n for (i, _, _), n in uses.items() if i == j)
                       for j in range(1, count + 1))
        stats[len(pairs), areas, per_cb, max(uses.values(), default=0),
              sum(len(readers[x]) != 1 for x, _ in pairs)] += 1
    ids = {obj for seq in sources for obj in seq}
    return dict(groups=stats, source_orders=len(sources), source_ids=len(ids),
                source_writes=sum(writes[x] for x in ids), outputs=len(outputs),
                distinct_outputs=len(set(outputs)),
                output_mentions=Counter((writes[x], bindings[x]) for x in outputs),
                adjacent_writes=adjacency, target_minus_source=sizes, largest_section=largest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--size', type=int, help='P1 group size from boundaries.csv')
    mode.add_argument('--waits', action='store_true', help='P2 triples around pairs.csv waits')
    args = parser.parse_args()
    name = 'pairs.csv' if args.waits else 'boundaries.csv'
    with (args.folder / name).open(newline='') as f:
        rows = list(csv.DictReader(f))
    if args.waits:
        groups = [(int(r['queue']), int(r['seq']) - 1, 3) for r in rows]
    else:
        groups = [(int(r['queue']), int(r['seq']), args.size) for r in rows
                  if int(r['size']) == args.size and r['position'] == '1']
    if not groups:
        parser.error('no matching groups')
    result = analyze(load(args.folder / 'idroid-p0.bin'), groups)
    print('groups keyed by targets, pixels, bindings by CB, max per section, ambiguous outputs')
    for key, value in result.items():
        print(key, value)


if __name__ == '__main__':
    main()
