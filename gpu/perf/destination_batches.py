#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check P1 command boundaries against reuse, without assuming a split threshold.

P0 host events use guest_times. P1 guest extensions carry creation (40), submission
(42), completion (43), wait (44), texture mention (46) and color attachment (47).
An ID match is a binding observation, not a shader read or a backing-store alias.
"""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
import sys

from guest_times import analyze, index, load


def boundary(events, following, seq, thread, submitted, created):
    """Only count complete creator waits, bounded by commit and next creation."""
    done = [e for e in events if e.k == 43 and e.v[1] == 1]
    if len(done) != 1 or done[0].v[2:4] != (seq, 0) or done[0].at < submitted:
        raise ValueError('completion missing, ambiguous or unsuccessful')
    waits = sorted((e for e in events if e.k == 44 and e.v[0] == 1
                    and e.tid == thread), key=lambda e: e.at)
    if waits:
        if ([e.v[3] for e in waits] != [0, 1] or
                not submitted <= waits[0].at <= done[0].at <= waits[1].at <= created):
            raise ValueError('ambiguous wait interval')
    targets = [e.v[1] for e in events if e.k == 47]
    next_targets = [e.v[1] for e in following if e.k == 47]
    if (not targets or not next_targets or 0 in targets or 0 in next_targets or
            any(e.v[5] or e.v[2] for e in events + following if e.k == 47)):
        raise ValueError('need single-target passes without resolves')
    bindings = {e.v[2] for e in following if e.k == 46 and e.v[1] in (1, 3)}
    if not bindings:
        raise ValueError('no binding evidence')
    return dict(targets=len(targets), distinct=len(set(targets)),
                next_targets=len(next_targets), last_bound=int(targets[-1] in bindings),
                reused=int(bool(set(targets).intersection(next_targets))),
                next_first_reused=int(next_targets[0] in targets),
                before_done=int(created < done[0].at), waited=int(bool(waits)),
                wait_ns=waits[1].at - waits[0].at if waits else 0)


def collect(host, guest, rows):
    if len({e.pid for e in guest}) != 1 or not any(e.k == 42 for e in guest):
        raise ValueError('need one P1 guest process')
    starts = index((e for e in guest if e.k == 40), lambda e: e.v[2])
    posts = [e for e in guest if e.k == 42]
    lookup = index(posts, lambda e: e.v[:2])
    objects = index(posts, lambda e: e.v[2])
    stamps = index((e for e in host if e.k == 30), lambda e: e.v[:2])
    tags = defaultdict(list)
    for e in guest:
        if e.k in (43, 46, 47):
            tags[e.v[0]].append(e)
        elif e.k == 44:
            tags[e.v[1]].append(e)
    queues = defaultdict(list)
    for row in rows:
        queues[row['queue']].append(row)
    result, skipped = [], Counter()
    for queue, stream in queues.items():
        writers = [i for i, row in enumerate(stream) if 'swap' in row]
        for lo, hi in zip(writers, writers[1:]):
            if hi == lo + 1:
                continue
            keys = [(queue, r['seq']) for r in stream[lo:hi+1]]
            if not any(key in lookup for key in keys[1:]):
                continue  # earlier host-only capture
            opening = lookup.get(keys[0])
            if not opening or not starts.get(opening.v[2]) or objects[opening.v[2]] is not opening:
                skipped['unmatched opening writer'] += 1
                continue
            if any(b != a + 1 for (_, a), (_, b) in zip(keys, keys[1:])):
                skipped['nonconsecutive sequence'] += 1
                continue
            try:
                batch = []
                for key in keys[1:]:
                    post, stamp = lookup.get(key), stamps.get(key)
                    if not post or not stamp:
                        raise ValueError('missing or ambiguous post')
                    obj = post.v[2]
                    start = starts.get(obj)
                    if (not start or not obj or objects[obj] is not post or not start.tid
                            or start.v[:2] != (queue, stamp.v[3]) or not tags[obj]):
                        raise ValueError('ambiguous identity')
                    batch.append((start, stamp, obj))
                if len({start.tid for start, _, _ in batch}) != 1:
                    raise ValueError('different creators')
                edges = []
                for j, ((start, stamp, obj), (nxt, _, other)) in enumerate(zip(batch, batch[1:]), 1):
                    if not start.v[1] <= stamp.v[4] <= nxt.v[1]:
                        raise ValueError('overlapping encoding')
                    counts = boundary(tags[obj], tags[other], stamp.v[1], start.tid,
                                      stamp.v[4], nxt.v[1])
                    edges.append(dict(queue=queue, swap=stream[hi]['swap'], size=len(batch),
                                      position=j, seq=stamp.v[1], **counts))
                result.extend(edges)
            except ValueError as exc:
                skipped[str(exc)] += 1
    return result, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    host, guest = (load(args.directory / n) for n in ('p0.bin', 'idroid-p0.bin'))
    rows, _ = analyze(host, guest)
    results, skipped = collect(host, guest, rows)
    if skipped:
        print('Excluded groups:', dict(skipped), file=sys.stderr)
    if not results:
        raise SystemExit('No complete boundaries')
    writer = csv.DictWriter(sys.stdout, fieldnames=results[0], lineterminator='\n')
    writer.writeheader()
    writer.writerows(results)


if __name__ == '__main__':
    main()
