#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit the four-display-pass S12 host fixture. No live device or APK required."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import median

from owner_pipeline import p95
from pass_rects import capture, group, one, render_rows
from submission_stream import Sample, bursts, records, summary

WRITES = {'index', 'vertex', 'alias', 'boundary', 'index_page', 'vertex_page',
          'param_page', 'param', 'apart', 'adjacent', 'unknown'}
REFUSE = WRITES | {'NO_CERT', 'REGRANT', 'RESHARE', 'RESTORE', 'direct'}


def arms(lines, scenario):
    if scenario not in WRITES:
        batches = bursts(lines, 6 if scenario == 'six' else 1)
        return {s.cb: s.side for group_rows in batches.values() for s, _ in group_rows}
    # Destructive test patterns render the candidate first to compare its
    # readback against the unchanged geometry path, including invalid indices.
    entries = records(lines, 'STREAM', Sample)
    if (not any('test result: ok. 1 passed; 0 failed' in line for line in lines)
            or [(r.cycle, r.side) for r in entries.values()] !=
            [(i, side) for i in range(5) for side in (2, 0)]):
        raise ValueError('incomplete conflict control')
    return {k: v.side for k, v in entries.items()}


def checked_helper(row, side, index, refusal):
    tag = row['tag']
    local = not row['full_preload']
    if (local != bool(index[64].get(tag)) or row['interrupts']
            or len(row['preloads']) != 1 or not row['pixels']):
        raise ValueError('unmatched scoped load')
    if not index[71].get(tag):
        if local:
            raise ValueError('no helper proof')
        return False
    if side != 2 or refusal or one(index[71], tag).v[1] != 1:
        raise ValueError('unexpected helper')
    if local:
        reads = index[65].get(tag, [])
        if (one(index[62], tag).v[3] != 1 or len(reads) != 3 or
                {r.v[2] for r in reads} != {0, 2, 3} or any(r.v[7] for r in reads)):
            raise ValueError('unproven geometry input')
    return local


def validate(path):
    sides = arms(path.read_text().splitlines(), path.stem)
    events = capture(path.with_suffix('.bin'))
    index = {k: group(events[k]) for k in (62, 64, 65, 71)}
    seen = set()
    totals = Counter()
    for row in render_rows(events):
        cb = row['cb']
        if (cb not in sides or row['chunk'] != 1 or row['reach'][2:] != (3408, 2272)
                or len(row['draws']) != 3):
            continue
        seen.add(row['tag'])
        side = sides[cb]
        totals[side, 'count'] += 1
        totals[side, 'local'] += int(checked_helper(row, side, index, path.stem in REFUSE))
    if set(index[71]) - seen or any(totals[k, 'count'] != len(sides) for k in (0, 2)):
        raise ValueError('incomplete or unrelated helper samples')
    return [(totals[k, 'local'], totals[k, 'count']) for k in (0, 2)]


def performance(path, label):
    pairs = []
    for i in range(4):
        # Alternate both order within runs and which side is the candidate.
        groups = bursts((path / f'{label}{i}.log').read_text().splitlines(), 6)
        if len(groups) != 58:
            raise ValueError('short performance group')
        for n in range(5, 29):
            row = [summary(groups[n, j])['interval']/1e6 for j in (0, 2)]
            pairs.append(row[::-1] if i % 2 else row)
    return [(median(col), p95(col)) for col in zip(*pairs)], sum(a > b for a, b in pairs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--rate', action='store_true')
    args = parser.parse_args()
    if args.rate:
        for kind in ('same', 'helper'):
            print(kind, performance(args.path, kind))
    else:
        for name in sorted(REFUSE | {'echo', 'shape', 'six'}):
            print(name, validate(args.path / (name+'.log')))
