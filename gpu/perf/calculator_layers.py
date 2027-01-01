#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare compositor work, presentation and wake samples without joining unlike clocks."""
import argparse
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
import re
from statistics import mean
import struct

from ordered_updates import times
from pass_rects import capture, group, present_edges, render_rows
from stall_windows import MS, SECOND, overlap, replay, scheduler, split_intervals, threads, trace_data


def header(path, key):
    return struct.unpack('<2048Q', (path / (key+'.bin')).read_bytes())


def measured(path, arm):
    before, after = header(path, 'start'), header(path, 'stop')
    if (before[0] or after[0] or before[125] != 6 or after[125] != 6
            or before[124] != arm or after[124] != arm or before[128] != after[128]):
        raise ValueError('wrong control or active diagnostic')
    start, end, _ = replay((path/'local.input').read_text().splitlines())
    if end-start != 6*SECOND:
        raise ValueError('wrong interval')
    lines = (path/'run.sf').read_text().splitlines()
    frames = times(lines)
    if not frames or frames[0] > start or frames[-1] < end:
        raise ValueError('missing boundary')
    periods = {int(row) for row in lines if len(row.split()) == 1}
    if not periods or min(periods) <= 0:
        raise ValueError('missing panel rate')
    shown = [x for x in frames if start <= x < end]
    pre = [sum(start-i*SECOND <= x < start-(i-1)*SECOND for x in frames)
           for i in (3, 2, 1)] if frames[0] <= start-3*SECOND else []
    gaps = [(b-a)/MS for a, b in zip(shown, shown[1:])]
    if not gaps:
        raise ValueError('insufficient presentations')
    uid = int((path/'uid').read_text())
    actors = threads(path/'threads', uid)
    active, _, events, offset = trace_data(path/'run.pf', uid, 0, 1)
    marks, waits, cpu, *_ = scheduler(events, offset, actors, start, end, 4*MS)
    spans = [((b-a)/MS, overlap(cpu, a, b)/MS, (y-x)/MS, overlap(active, a, b)/MS)
             for (a, x), (_, y), (_, b) in split_intervals(marks, waits)]
    print(path.name, 'fps', round(len(shown)/6, 2), 'preceding seconds', pre,
          'sampled Hz', sorted(round(SECOND/t) for t in periods))
    return len(shown), gaps, spans


def reports(text):
    # These are complete counter groups from the diagnostic build. Logging
    # starts independently of the drag. Do not divide by the SF frame count.
    pairs = re.findall(r'hint trial: gaps=(\d+) prior=(\d+) cbs=\d+ rejected=\d+/\d+', text)
    valid = re.findall(r'hint trial: [01], valid=(\d+)/24', text)
    if not valid or len(valid) != len(pairs):
        raise ValueError('unpaired counter logs')
    rows = [(int(g), int(old), int(new)) for (g, old), new in zip(pairs, valid)]
    if any(not all(0 <= n <= 24 for n in row) for row in rows):
        raise ValueError('bad group size')
    sent = sum(map(int, re.findall(r'compositor GPU: (\d+) structured reports', text)))
    return [24*len(rows), *(sum(column) for column in zip(*rows)), sent]


def update_forms(rows, reads):
    """Classify only the repeated four update sites in this recorded layout.

    Use the logged target, ordered scissors and index binding. This does
    not reconstruct unrecorded opcodes or prove a resource is immutable.
    """
    indexed = 4103
    screen = (0, 0, 3408, 2272)
    found = []
    for i, row in enumerate(rows):
        draw = row['draws']
        if (row['reach'] != screen or row['load'] != 1 or row['store'] != 1
                or row['samples'] != 1 or not draw or draw[0][1:] != (indexed, screen)):
            continue
        if len(draw) == 3:
            form, local = 'joined', draw[1:]
        elif len(draw) == 1 and i+2 < len(rows):
            image, back = rows[i+1:i+3]
            form, local = 'resumed', back['draws']
            if (back['target'] != row['target'] or image['target'] == row['target']
                    or image['load'] != 2 or back['load'] != 1 or image['store'] != 1
                    or back['store'] != 1 or len(local) != 2 or len(image['draws']) != 1
                    or image['draws'][0][1:] != (indexed, (0, 0, *image['metal_area']))
                    or image['metal_area'] != local[0][2][2:]):
                continue
        else:
            continue
        if any(op != indexed for _, op, _ in local) or local[-1][2][2:] not in ((138, 94), (136, 92)):
            continue
        index = [v.v for v in reads.get(row['tag'], ()) if v.v[1:3] == (1, 0)]
        if len(index) != 1 or not index[0][3]:
            continue
        found.append((form, row['target'], index[0][3], local[-1][2], not row['full_preload'], index[0][7]))
    if len(found) != 4 or len({r[1:3] for r in found}) != 1:
        return []
    boxes = [r[3] for r in found]
    if ([b[2:] for b in boxes] != [(138, 94), (136, 92)]*2
            or max(b[0] for b in boxes) - min(b[0] for b in boxes) > 1
            or any(not 66 <= b[1]-a[1] <= 72 for a, b in zip(boxes, boxes[1:]))):
        return []
    return found


def coverage(events):
    edges = present_edges(events)
    reads = group(events[65])
    shown = {e.v[0] for e in events[36]}
    grouped = defaultdict(list)
    errors = []
    for row in render_rows(events, errors=errors):
        grouped[row['queue'], row['seq']].append(row)
    keys = sorted(edges)
    for (q, first), (next_q, last) in zip(keys, keys[1:]):
        if q != next_q or edges[q, last]['present_key'] not in shown or last-first > len(grouped):
            continue
        groups = [grouped.get((q, s)) for s in range(first+1, last+1)]
        if not all(groups):
            continue
        rows = [r for job in groups for r in job]
        if any(r['gpu_ns'] is None for r in rows):
            continue
        # The replay's device resolution, for classification only.
        page = [r for r in rows if r['reach'] == (0, 0, 3408, 2272)]
        updates = update_forms(groups[1], reads) if len(groups) == 3 else []
        yield (tuple(map(len, groups)), updates, (len(rows),
               sum(r['reach'][2:] == (156, 128) for r in rows),
               sum(r['full_preload'] for r in page), sum(r['pixels'] for r in page)/1e6,
               sum(r['gpu_ns'] for r in page)/MS, sum(r['gpu_ns'] for r in rows)/MS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    root = parser.parse_args().root
    labels = ['A0a', 'B1a', 'B1b', 'A0b', 'A0c', 'A0d', 'M0a', 'M1a', 'M0b']
    if len({(root/n/'pid').read_text().strip() for n in labels}) != 1:
        raise ValueError('host changed')
    for label, names in [('A', labels[0:4:3]), ('B', labels[1:3]),
                         ('hidden', ['A0c']), ('restored', ['A0d'])]:
        data = [measured(root/name, int(name[1])) for name in names]
        count = sum(n for n, _, _ in data)
        gaps = sorted(g for _, series, _ in data for g in series)
        cycles = [v for _, _, rows in data for v in rows]
        print(label, 'fps', round(count/(6*len(data)), 2), 'p95 ms', round(gaps[ceil(len(gaps)*.95)-1], 2),
              'cycles', len(cycles), 'interval/cpu/wait/active ms',
              *(round(mean(col), 3) for col in zip(*cycles)))
        if label in ('A', 'B'):
            groups = [reports((root/n/'gpu.txt').read_text()) for n in names]
            print('samples, guest gaps, old/new valid, sent', *(sum(v) for v in zip(*groups)))
    for name in ('Ivisible', 'Ihidden', 'Iagain', 'M0a', 'M1a', 'M0b'):
        path = root/name
        lo, hi = (header(path, key)[128] for key in ('before', 'after'))
        if hi == lo:
            print(name, 'unchanged ticket', lo)
            continue
        if (path/'detail.bin').stat().st_size != (hi-lo)*128:
            raise ValueError('truncated event capture')
        values, shapes = defaultdict(list), Counter()
        scopes = Counter()
        for shape, updates, costs in coverage(capture(path)):
            scopes.update((form, local, reason) for form, _, _, _, local, reason in updates)
            shapes[shape] += 1
            values[len(shape)].append(costs)
        print(name, shapes.most_common(2), dict(scopes))
        for n, samples in values.items():
            print('commands', n, 'cycles', len(samples), 'renders/small/full/MP/page_ms/total_ms',
                  *(round(mean(v), 3) for v in zip(*samples)))


if __name__ == '__main__':
    main()
