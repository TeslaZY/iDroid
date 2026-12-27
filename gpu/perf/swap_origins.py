#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline only. Separate motion phase, host intake and earlier work in three archives."""
import argparse
from bisect import bisect_left
from collections import Counter
from math import cos, pi, sin
from pathlib import Path
import re
from statistics import median
import struct

from s9_onset import MS, NS, PERIOD, Run, gaps, overlap
from submit_room import align, read
from swap_critical import QUEUE, archive, unique


def samples(times, start, stop, cross):
    """Span of positions sent in [start, stop), in nominal HiDPI points, not rendered damage."""
    a, b = bisect_left(times, start), bisect_left(times, stop)
    f = cos if cross else sin
    # Largest axis on the diagonal is vertical.
    scale = 1136 * .459 / 2 if cross else 1704 * .090
    pos = [f(pi * i / 120) for i in range(a+1, b+1)]
    return (max(pos)-min(pos))*scale if pos else 0


def pairs(start, swaps, idle, times, cross):
    if any(b < a for a, b in zip(times, times[1:])):
        raise ValueError("unordered replay")
    for index, ((x, sid), (y, nxt)) in enumerate(zip(swaps, swaps[1:])):
        a, b = max(overlap(idle, x, y), key=lambda p: p[1]-p[0], default=(x, x))
        phase = (x-start-(0 if cross else NS//2) + NS//2) % NS - NS//2
        yield dict(i=index, x=x, y=y, s=sid, n=nxt, gap=a, size=b-a,
                   slow=y-x > 1.5*PERIOD and b-a >= PERIOD/2,
                   normal=.75*PERIOD < y-x < 1.25*PERIOD,
                   turn=abs(phase) < 100*MS, span=samples(times, x, y, cross))


def phase_report(name, rows):
    for near in (True, False):
        group = [r for r in rows if r['turn'] == near]
        bad = [r for r in group if r['slow']]
        print(name, 'turn' if near else 'away', 'slow/all', len(bad), len(group),
              'longest_gap_sum_ms', round(sum(r['size'] for r in bad)/MS, 3),
              'sent_span>=8pt', sum(r['span'] >= 8 for r in bad))


def intake(path, cross):
    text, offset, _, busy, frames, writers = archive(path)
    lines = (path/'local.input').read_text().splitlines()
    start = int(lines[0])
    times = [int(line.split()[1]) for line in lines[1:]]
    end = start + (12 if cross else 22)*NS
    if len(times) != (end-start)*120//NS:
        raise ValueError("short replay")
    raw = struct.iter_unpack('<8Q', (path/'ring').read_bytes()[64:])
    events = sorted(r for r in raw if r[0] and start <= r[1] < end + NS//10)
    stamps = {k: unique((r[3], r) for r in events if r[2] == k) for k in (6, 7, 9, 17)}
    swaps = sorted((r[1], sid) for sid, r in stamps[7].items() if r[1] < end)
    rows = list(pairs(start, swaps, gaps(busy, start, end), times, cross))
    phase_report(path.name, rows)
    taken = unique((int(s), int(t)-offset) for s, t in re.findall(
        rf"PGATE taken q={QUEUE} seq=(\d+) t=(\d+)", text))
    copied = unique((int(i), int(t)) for i, t in re.findall(
        r"PGATE copy id=(\d+) gpu=Some\(\(\d+, (\d+)\)\)", text))
    finished = unique((int(s), int(t)-offset) for s, t in re.findall(
        rf"PGATE finished q={QUEUE} seq=(\d+) gpu=[^\n]*? t=(\d+)", text))
    tail = [(e[1], e[4]) for e in events if e[2] == 5]
    cursor = [e[1] for e in events if e[2] == 4 and e[3]]
    host = {sid: r[4] for sid, r in stamps[17].items()}
    for r in rows:
        if not (r['slow'] or r['normal']):
            continue
        i, s, n, x, y = (r[k] for k in ('i', 's', 'n', 'x', 'y'))
        prev, cur = host.get(s), host.get(n)
        if prev not in frames or prev not in writers or cur not in writers:
            continue
        p, q = writers[prev], writers[cur]
        if not 0 < q-p <= 16 or any(k not in taken for k in range(p, q+1)):
            continue
        first = taken[p+1]
        if first != min(taken[k] for k in range(p+1, q+1)):
            raise ValueError('intake order')
        old = swaps[i-1][1] if i else None
        earlier = host.get(old)
        prior = writers.get(earlier)
        same = old is not None and stamps[7][old][5] == stamps[7][n][5]
        feedback = stamps[9].get(s)
        limit = r['gap'] if r['slow'] else first
        r.update(first=first, writer=taken[q], q=q, delta=q-p, entry=stamps[6][n][1],
                 hostend=frames[prev][7], fin=finished.get(p), feedback=feedback and feedback[1],
                 same=same, oldcopy=same and 0 < copied.get(earlier, 0) < limit,
                 oldfin=same and 0 < finished.get(prior, 0) < limit,
                 two=len({v for t, v in tail if x <= t < first}) >= 2,
                 moved=any(x <= t < first for t in cursor),
                 ids_fit=(n-s-1 == sum(x < t < y for t in cursor)),
                 sent=samples(times, x, first, cross))
    for key in ('slow', 'normal'):
        selected = [r for r in rows if r[key]]
        matched = [r for r in selected if 'first' in r]
        detail(path.name+' '+key, matched, len(selected))
        if key == 'slow':
            detail('  away', [r for r in matched if not r['turn']],
                   sum(not r['turn'] for r in selected))
            away = [r for r in matched if not r['turn']]
            if away:
                r = max(away, key=lambda r: r['first']-r['x'])
                print('  example swap/seq', r['s'], r['n'], r['q'],
                      'relative_ms', {k: round((r[k]-r['x'])/MS, 3)
                      for k in ('hostend', 'fin', 'gap', 'first', 'entry', 'y', 'feedback') if r[k]},
                      'sent_pt', round(r['sent'], 2))


def detail(label, rows, total):
    if not rows:
        return
    print(label, len(rows), '/', total, 'delta', dict(Counter(r['delta'] for r in rows)),
          'median_ms', {a+'->'+b: round(median(r[b]-r[a] for r in rows)/MS, 3)
                        for a, b in [('x','first'), ('first','entry'), ('entry','y')]})
    print('  before first', {k: sum(bool(r[k]) and r[k] < r['first'] for r in rows)
                             for k in ('hostend', 'fin', 'feedback', 'gap')},
          'missing feedback', sum(not r['feedback'] for r in rows),
          {k: sum(r[k] for r in rows) for k in ('same', 'oldcopy', 'oldfin', 'two', 'moved', 'ids_fit')},
          'sent>=8', sum(r['sent'] >= 8 for r in rows))


def pressure(groups, callbacks, seq, start, end):
    """Require consecutive older groups. No interpolation of unknown pass offsets."""
    if end <= start:
        return None
    history = []
    j = seq
    while True:
        j -= 1
        if j not in groups:
            return None
        history.extend(groups[j])
        if groups[j][0].start <= start:
            break
    spans = []
    stats = Counter(window=end-start)
    last = max((t for s, t in callbacks.items() if s < seq and start < t < end), default=start)
    stats.update(progress=int(last > start), until_last=last-start, remaining=end-last)
    for part in history:
        a, b = max(start, part.start), min(end, part.end)
        if b <= a:
            continue
        spans.append((a, b))
        if not 0 <= part.snapshot_ns <= part.full_ns <= part.ns:
            raise ValueError("invalid pass totals")
        # The @ field is an interrupt count. A clipped part can have at most
        # part.ns - (b-a) of any non-overlapping set of spans outside [a,b).
        for name, ns in [('snapshot', part.snapshot_ns), ('seed_draw', part.full_ns-part.snapshot_ns),
                         ('both', part.full_ns)]:
            stats[name+'_min'] += max(0, ns-(part.ns-(b-a)))
            stats[name+'_max'] += min(b-a, ns)
    # Deduct even slight overlaps in the calibrated command spans from lower bounds.
    cursor = start
    for a, b in sorted(spans):
        stats['overlap'] += max(0, min(cursor,b)-a)
        stats['older'] += max(0, b-max(cursor,a))
        cursor = max(b,cursor)
    for name in ('snapshot', 'seed_draw', 'both'):
        stats[name+'_min'] = max(0, stats[name+'_min']-stats['overlap'])
        stats[name+'_max'] = min(stats[name+'_max'], stats['older'])
    return stats


def backlog(path):
    text, offset, _, _, frames, writers = archive(path)
    parts, finished, submitted, _ = read(text, QUEUE, offset, '3408x2272')
    groups = align(parts, finished)
    for state in ('drawn', 'pending'):
        totals = Counter()
        for i, frame in frames.items():
            post, notified = frame[4:6]
            if frame[-1] != state or notified-post <= 1.5*PERIOD:
                continue
            totals['slow'] += 1
            seq = writers.get(i)
            if seq not in groups or seq not in submitted:
                continue
            a, b = max(post, groups[seq][-1].scheduled), min(notified, submitted[seq])
            detail = pressure(groups, submitted, seq, a, b)
            if detail:
                totals.update(detail)
                totals['matched'] += 1
        print(state, 'slow/matched/progress', totals['slow'], totals['matched'], totals['progress'],
              'aggregate_ms', {k: round(v/MS, 3) for k, v in totals.items()
                               if k not in ('slow','matched','progress')})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='local work/next directory')
    parser.add_argument('--s9', default='run.lCgws6')
    args = parser.parse_args()
    root = args.root/'s9-queue'/args.s9
    uid = int((root/'version').read_text().splitlines()[2])
    runs = [Run(root/name, uid) for name in ('B1', 'B2')]
    duration = min(r.stop-r.start for r in runs)
    for r in runs:
        end = r.start+duration
        rows = list(pairs(r.start, r.swaps(end), gaps(r.runs, r.start, end), r.input, True))
        phase_report(r.key, rows)
        slow = [row for row in rows if row['slow']]
        for tag in (14, 8):
            delta = [r.mark[tag][row['s']][1]-row['gap'] for row in slow]
            print(r.key, 'tag', tag, 'before gap', sum(t < 0 for t in delta),
                  'max_delta_us', max(delta)/1000 if delta else None)
    intake(args.root/'s8-gap/localCross', True)
    intake(args.root/'s8-gap/localStock', False)
    backlog(args.root/'s8/writer')


if __name__ == '__main__':
    main()
