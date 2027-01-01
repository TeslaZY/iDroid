# SPDX-License-Identifier: GPL-3.0-or-later
"""Estimate the mode-10 scheduling shape from previously captured render rows.

The trace records explicit scissor opcodes but does not enumerate all
residency declarations or establish a live submission turn. A match
checks only the captured portion of the admission conditions.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from calculator_layers import capture, present_edges, render_rows, update_forms
from pass_rects import group
from stall_windows import MS


def shaped(row):
    if ((row['load'], row['store'], row['colors']) != (1, 1, 1)
            or row['fallback'] or row['resolving']
            or any(op != 4101 or len(boxes) != 1 for _, op, boxes in row['sets'])):
        return False
    rect = None
    large = 0
    local = False
    for _, opcode, box in row['draws']:
        if opcode != 4103 or not isinstance(box, tuple):
            return False
        x, y, w, h = box
        if w <= 0 or h <= 0:
            return False
        if rect is None:
            if x == 0 and y == 0:
                rect = (w, h)
                large += 1
        elif (x, y, w, h) == (0, 0, *rect):
            large += 1
        elif x + w <= rect[0] and y + h <= rect[1]:
            local = True
    return large >= 2 and local


def repeat_count(rows):
    """Count successive matches with the same target, skipping other shapes."""
    previous = None
    highest = count = 0
    for row in rows:
        if not shaped(row):
            continue
        if row['target'] != previous:
            previous = row['target']
            count = 0
        count += 1
        highest = max(highest,count)
    return highest


def inspect_idle(path):
    """Match consecutive confirmed writers separated by two commands."""
    g = capture(path)
    edges = present_edges(g)
    shown = {event.v[0] for event in g[36]}
    rows = defaultdict(list)
    for row in render_rows(g,errors=[]):
        rows[row['queue'],row['seq']].append(row)
    keys = sorted(edges)
    cycles = []
    for (q,previous),(q2,end) in zip(keys,keys[1:]):
        if q != q2 or end-previous != 2 or edges[q,end]['present_key'] not in shown:
            continue
        first,second = rows[q,previous+1],rows[q,end]
        if not first or not second:
            continue
        eligible = [r for r in first if shaped(r)]
        if any(r['gpu_ns'] is None for r in eligible):
            continue
        cycles.append((repeat_count(first),sum(r['gpu_ns'] for r in eligible)/MS))
    print(path.name,'complete two-command cycles',len(cycles),'recurring shape',
          sum(n >= 4 for n,_ in cycles),'matching passes median ms',
          round(median(t for _,t in cycles),3) if cycles else None)


def inspect(path):
    g = capture(path)
    reads = group(g[65])
    seen = {e.v[0] for e in g[36]}
    stamps = {(e.v[1], e.v[2]): e.time for e in g[49]}
    committed = {e.v[0]: e.time for e in g[27]}
    rows = defaultdict(list)
    for row in render_rows(g, errors=[]):
        rows[row['queue'], row['seq']].append(row)
    edges = present_edges(g)
    ids = sorted(edges)
    out = defaultdict(list)
    for (q, p), (q2, v) in zip(ids, ids[1:]):
        if q != q2 or v != p + 3 or edges[q, v]['present_key'] not in seen:
            continue
        first, second, third = (rows[q, j] for j in range(p+1, v+1))
        if not first or not second or not third or len(update_forms(second, reads)) != 4:
            continue
        if (first[0]['ordinal'] != 0 or (q, p+1) not in stamps
                or any(r['gpu_ns'] is None for r in first)):
            continue
        load_counts = Counter()
        target = None
        count = 0
        found = False
        for row in first:
            if not shaped(row):
                continue
            if row['target'] != target:
                target = row['target']
                count = 0
            count += 1
            load_counts[target] += 1
            if count >= 4:
                found = True
        predecessor = rows[q, p]
        pred = {committed.get(r['part']) for r in predecessor}
        lead = (stamps[q, p+1] - max(pred)) / 1e6 if pred and None not in pred else None
        gpu_ms = (max(r['part_gpu_end'] for r in first)-min(r['part_gpu_start'] for r in first))/1e6
        out[len(first) > 100].append((found, lead, gpu_ms, max(load_counts.values(), default=0)))
    print(path.name)
    for heavy, cases in sorted(out.items()):
        margins = [v[1] for v in cases if v[0] and v[1] is not None]
        print('heavy', heavy, 'matched', len(cases), 'shape', sum(v[0] for v in cases),
              'prior physical submit returned first', sum(m >= 0 for m in margins), '/', len(margins),
              'GPU span median ms', round(median(v[2] for v in cases), 3),
              'largest target count', max(v[3] for v in cases))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--idle', action='store_true', help='audit two-command static-desktop samples')
    p.add_argument('traces', type=Path, nargs='+')
    args = p.parse_args()
    for path in args.traces:
        (inspect_idle if args.idle else inspect)(path)
