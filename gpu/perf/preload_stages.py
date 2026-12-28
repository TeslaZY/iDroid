#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline S12 pass analysis. No projection from host timings onto tablet frames."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from pass_rects import PAGE, capture, frame_groups, group, one, render_rows
from preload_audit import audit, submission_audit
from submission_stream import bursts, compare


def three_indexed(r):
    """Pattern for counting only. A large scissor cannot prove coverage."""
    return (len(r['draws']) == 3 and r['draws'][0][2] == r['reach']
            and len(r['full_consumers']) == 1 and all(op == 4103 for _, op, _ in r['draws']))


def historical(path):
    g = capture(path)
    if g[70]:
        raise ValueError('expected a whole-pass capture')
    excluded = []
    rows = list(render_rows(g, frame_groups(path, g), excluded))
    keys = {(r['queue'], r['first']) for r in submission_audit(g, rows)
            if r['decision'] == 'predecessor'}
    decisions = {r['tag']: r['reason'] for r in audit(g, rows)}
    print(path.name, 'incomplete', excluded)
    for q, first in sorted(keys):
        batch = [r for r in rows if r['queue'] == q and first <= r['seq'] <= first+1
                 and r['reach'][2:] == (3408, 2272) and r['full_preload']]
        if not batch or len({r['target'] for r in batch}) != 1:
            raise ValueError('unexpected display identity')
        for r in batch:
            if (r['frame_first'] != first or not r['is_display'] or r['interrupts']
                    or len(r['preloads']) != 1 or r['gpu_ns'] is None):
                raise ValueError('unexpected scope')
            r['why'] = decisions[r['tag']]
        yield batch


def history(paths):
    frames = [f for p in paths for f in historical(p)]
    if not frames:
        raise ValueError('no matches')
    print('cycles', len(frames))
    for name, select in [
        ('all', lambda r: True),
        ('second triple', lambda r: r['command'] == 2 and three_indexed(r)),
        ('second helper triple', lambda r: r['command'] == 2 and three_indexed(r)
         and r['why'] == 'helper')
    ]:
        groups = [[r for r in f if select(r)] for f in frames]
        print(name, 'median whole-pass sum ns',
              median(sum(r['gpu_ns'] for r in batch) for batch in groups),
              Counter((r['command'], r['why']) for batch in groups for r in batch))


def stages(row, stamp, mode):
    """A zero between intra-pass markers may mean coalesced timestamps."""
    total = row['gpu_ns']
    if (total is None or not total or row['interrupts'] or len(row['preloads']) != 1
            or row['preloads'][0] != row['aligned']):
        raise ValueError('incomplete or repeated preload')
    if not mode:
        if stamp is not None:
            raise ValueError('unexpected stage record')
        return (total,)
    tag, method, route, count, ok = stamp[:5]
    if (tag != row['tag'] or method != mode or mode not in (1, 2, 3) or route not in (1, 2)
            or ok != 1 or count != (2 if mode == 1 else 4) or route == 1 and not row['full_preload']):
        raise ValueError('wrong interval or snapshot path')
    intervals = stamp[5:6+count]
    if (len(intervals) != count+1 or min(intervals) < 0
            or abs(sum(intervals)-total) > (count+2)//2):
        raise ValueError('intervals do not reproduce the total')
    return (total, *intervals)


def read_fixture(path, mode, count=1, control=False):
    with path.with_suffix('.bin').open('rb') as f:
        page = PAGE.unpack(f.read(PAGE.size))
    if page[125] != (1 if control else 4) or not page[127]:
        raise ValueError('geometry mode mismatch')
    data = bursts(path.with_suffix('.log').read_text().splitlines(), count)
    samples = {s.cb: (s.cycle, s.side, s.frame) for batch in data.values() for s, _ in batch}
    g = capture(path.with_suffix('.bin'))
    tab = {k: group(g[k]) for k in (62, 64, 65, 66, 67, 68, 69, 70, 71)}
    results = defaultdict(list)
    for r in render_rows(g):
        cb, tag = r['cb'], r['tag']
        if cb not in samples or r['reach'][2:] != (3408, 2272) or len(r['draws']) != 3:
            continue
        key = samples[cb]
        if not control and not three_indexed(r):
            raise ValueError('wrong input pattern')
        if r['load'] != 1 or r['store'] != 1:
            raise ValueError('different load or store')
        points = one(tab[70], tag).v if mode else None
        if not mode and tab[70].get(tag):
            raise ValueError('instrumented reference')
        durations = stages(r, points, mode)
        helper = r['chunk'] != 0
        loan = bool(tab[71].get(tag))
        reduced = not r['full_preload']
        if control:
            if reduced or loan:
                raise ValueError('calibration changed preload')
        elif reduced != bool(tab[64].get(tag)):
            raise ValueError('area disagrees with geometry')
        if loan:
            if not helper or key[1] != 2 or not tab[67].get(tag):
                raise ValueError('unexpected helper proof')
            one(tab[71], tag)
            if one(tab[66], cb-1).v[1] != 2 or not one(tab[66], cb).v[1]:
                raise ValueError('missing publication')
            for i in (cb-1, cb):
                if (one(tab[68], i).v[1:8] != (1, 1, 0, 0, 0, 0, 0)
                        or one(tab[69], i).v[2]):
                    raise ValueError('unverified surface or waiting')
            if reduced:
                inputs = tab[65][tag]
                if (len(inputs) != 3 or {e.v[2] for e in inputs} != {0, 2, 3}
                        or any(e.v[7] for e in inputs) or not one(tab[62], tag).v[3]):
                    raise ValueError('missing verified geometry')
        if helper and reduced and not loan:
            raise ValueError('unexpected local helper')
        results[key].append((helper, loan, reduced, r['pixels'], durations,
                             points[2] if points else 0))
    width = 1 if control else 4
    if set(results) != set(samples.values()) or any(len(v) != width for v in results.values()):
        raise ValueError('missing target pass')
    return results


def medians(rows):
    return [round(median(col)/1e3, 3) for col in zip(*rows)]


def feedback(path, count):
    data = read_fixture(path, 0, count)
    for side in (0, 2):
        rows = [t for (_, arm, _), items in data.items() for t in items if arm == side and t[0]]
        print(path, side, 'secondary chunk local/total', sum(t[2] for t in rows), len(rows))


def phase_report(paths):
    for label in ['small', 'wide', 'M0', 'M1', 'M2', 'M3', 'paired']:
        control = label in ('small', 'wide')
        mode = int(label[1]) if label.startswith('M') else 1
        bins = defaultdict(list)
        coverage = Counter()
        changes = []
        sums = defaultdict(list)
        for path in paths:
            rows = read_fixture(path / label, mode, 6 if label == 'paired' else 1, control)
            for (cycle, side, index), items in rows.items():
                if cycle < (9 if control else 2 if label == 'paired' else 5):
                    continue
                sums[side].append((sum(t[4][0] for t in items), sum(t[3] for t in items)))
                for helper, loan, reduced, pixels, times, route in items:
                    bins[(side if control else int(reduced), route)].append(times)
                    if helper:
                        coverage[side, 'total'] += 1
                        coverage[side, 'loan'] += int(loan)
                        coverage[side, 'reduced'] += int(reduced)
                if side == 2:
                    a = rows[cycle, 0, index]
                    if control:
                        changes.append(tuple(y-x for x, y in zip(a[0][4], items[0][4])))
                    else:
                        changes.append((sum(r[4][0] for r in a)-sum(r[4][0] for r in items),))
        print(label, 'helper', dict(coverage), 'delta us', medians(changes))
        for arm in [0, 2]:
            print('arm', arm, 'total ns, pixels', [median(c) for c in zip(*sums[arm])])
        for key, values in sorted(bins.items()):
            print(key, len(values), 'median us', medians(values),
                  'zero counts', [u.count(0) for u in zip(*values)])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', type=Path, nargs='+')
    parser.add_argument('--old', action='store_true')
    args = parser.parse_args()
    if args.old:
        history(args.paths)
    else:
        phase_report(args.paths)
        for label in ('helper', 'same'):
            compare(args.paths, label)
