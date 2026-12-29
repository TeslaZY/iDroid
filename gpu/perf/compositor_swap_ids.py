#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay real guest swap numbering with an intentionally synthetic, fixed GPU load.

The old contiguous guest test and corrected host test get identical work.
Do not use the counts to predict any real service call or frame rate.
"""
import argparse
import csv
from pathlib import Path

from compositor_gpu import simulate
from stall_windows import MS


def replay_ids(exe, ids):
    if not ids or any(not 0 < v <= 0xffffffff for v in ids):
        raise ValueError('missing or invalid swap IDs')
    frames, jobs = [], []
    for i, swap in enumerate(ids):
        start = (32*i+100)*MS
        frames.append((start+28*MS, start+32*MS, i+1, swap))
        for j, (a, b) in enumerate([(1, 4), (9, 15), (16, 24)]):
            jobs.append((start+b*MS, 1, i*3+j+1, start+a*MS, start+b*MS))
    rows = simulate(exe, frames, jobs, 16666666, 0, 0)
    return sum(a > 0 for a, _, _ in rows), sum(b > 0 for _, b, _ in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', type=Path)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    counts = []
    for path in sorted(args.root.glob('*/swaps.csv')):
        with path.open() as f:
            ids = [int(r['swap']) for r in csv.DictReader(f) if r['reply'] == 'drawn']
        old = [b-a == 1 for a, b in zip(ids, ids[1:])]
        new = replay_ids(args.test.resolve(), ids)
        counts.append((len(ids), sum(old), sum(x and y for x, y in zip(old, old[1:])), *new))
        print(path.parent.name, *counts[-1])
    if not counts:
        raise ValueError('no swap traces')
    print('drawn legacy-samples legacy-reports samples reports', *(sum(v) for v in zip(*counts)))


if __name__ == '__main__':
    main()
