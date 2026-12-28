#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pair the S12 host preflight trials, retaining long waits and their uncertainty."""
import argparse
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, median

from owner_pipeline import evidence, p95, pairs, report
from pass_rects import capture
from surface_mapping import downloads, early_proofs


@dataclass(frozen=True)
class Stage:
    job: int
    cb: int
    policy: int
    take: int
    preflight: int
    resolve: int
    names: int
    headers: int
    verified: int
    skipped: int
    start: int
    slept: int
    waits: int


def collect(lines, label):
    records = {}
    for line in lines:
        if label + ' ' not in line:
            continue
        values = [int(n) for n in line.split(label + ' ', 1)[1].split()]
        if len(values) != {'SCAN': 13, 'NAMES': 4, 'EDGE': 3}[label] or min(values) < 0:
            raise ValueError('invalid measurement')
        key = values[1] if label in ('SCAN', 'NAMES') else values[0]
        if key in records:
            raise ValueError('duplicate command')
        records[key] = values
    return records


def split_wait(trial, edge):
    """Use the interval bracketing drop(turn). Count only unambiguous time.

    The worker timer measures the blocking path, which includes setting up
    and removing the wait, not just kernel sleep. After release does not
    imply a specific cause such as a scheduler wakeup delay.
    """
    cb, passed, start = edge
    if cb != trial.cb or passed < trial.released:
        raise ValueError('wrong release bracket')
    if trial.waits == 0:
        if start or trial.blocked:
            raise ValueError('time without wait')
        return 0, 0, 0
    if trial.waits != 1 or not trial.entered <= start <= start + trial.blocked <= trial.returned:
        raise ValueError('ambiguous wait interval')
    end = start + trial.blocked
    pre = max(0, min(end, trial.released) - start)
    post = max(0, end - max(passed, start))
    return pre, trial.blocked - pre - post, post


def stage_stats(lines, trial, expected):
    records, names = lines
    result = []
    for job, cb in ((1, trial.cb - 1), (2, trial.cb)):
        s = Stage(*records[cb])
        role, ident, looked, read = names[cb]
        if (s.job, s.cb, s.policy) != (job, cb, expected) or (role, ident) != (job, cb):
            raise ValueError('wrong worker or policy')
        if (s.skipped not in (0, 1) or s.verified not in (0, 1)
                or s.skipped and (not s.verified or s.policy not in (4, 5) or read or looked)):
            raise ValueError('unverified name suppression')
        if s.resolve > s.preflight or looked > read:
            raise ValueError('inconsistent stage counters')
        if job == 2 and (s.slept != trial.blocked or s.waits != trial.waits):
            raise ValueError('wrong waiter')
        result.append((s, looked, read))
    return result


def profile(folders):
    grouped = {}
    for path in (p for f in folders for p in sorted(f.glob('stage*_12.log'))):
        folder = path.parent
        lines = path.read_text().splitlines()
        lookups = collect(lines, 'SCAN'), collect(lines, 'NAMES')
        tests = pairs(lines)
        if len(tests) != 36:
            raise ValueError('incomplete stage file')
        for pair in tests:
            for t, arm in zip(pair, folder.name):
                for s, misses, refs in stage_stats(lookups, t, int(arm)):
                    grouped.setdefault((s.policy, s.job), []).append((s, misses, refs))
    for k, rows in sorted(grouped.items()):
        metrics = [s for s, _, _ in rows]

        def med(fn):
            return round(median(fn(s) for s in metrics) / 1000, 3)

        print('arm/job', k, 'n', len(rows), 'take check resolve names total us',
              med(lambda s: s.take), med(lambda s: s.preflight), med(lambda s: s.resolve),
              med(lambda s: s.names), med(lambda s: s.take + s.preflight + s.names),
              'verified/skipped', sum(s.verified for s in metrics), sum(s.skipped for s in metrics),
              'misses/refs after proof', sum(m for s, m, r in rows if s.verified),
              sum(r for s, m, r in rows if s.verified))


def coverage(folders, level):
    """Check the actual load and the proof separately. A ready turn can also reduce a load."""
    actual = [[], []]
    proved = []
    for folder in folders:
        trace = folder / f'proof{level}'
        lines = trace.with_suffix('.log').read_text().splitlines()
        tests = pairs(lines)
        if len(tests) != 36:
            raise ValueError('incomplete proof file')
        downloads(lines, tests)
        events = capture(trace.with_suffix('.bin'))
        for i, trials in enumerate(zip(*tests)):
            actual[i].extend(evidence(events, trials))
        proved.extend(early_proofs(events, [b for a, b in tests]))
    print('level', level, 'early proof', len(proved), 'before prior runtime',
          sum(r['before_enter_ns'] > 0 for r in proved))
    for column in actual:
        print('local/all, median pixels, median GPU ns',
              sum(px < 3408*2272 for px, _, _ in column), len(column),
              median(px for px, _, _ in column), median(ns for _, ns, _ in column))


def orient(tests, label, reference):
    """pairs() removes per-round alternation. Reverse the actual arm codes only once."""
    if len(reference) != 2 or not set(reference) <= set('02345'):
        raise ValueError('unknown preflight comparison')
    if label == reference:
        return tests
    if label == reference[::-1]:
        return [(b, a) for a, b in tests]
    raise ValueError('different trial arms')


def relative_timing(left, right, edges):
    """Only compare arrivals when both workers actually took the blocking path.

    Wait starts are reconstructed from a clock read immediately after the
    wait and the inside duration. The residual includes measurement skew.
    """
    if not left.waits or not right.waits:
        return None
    for t in (left, right):
        split_wait(t, edges[t.cb])
    entered = right.entered - left.entered
    release = right.released - left.released
    start = edges[right.cb][2] - edges[left.cb][2]
    blocked = right.blocked - left.blocked
    return dict(release=release, entered=entered, to_wait=start - entered, start=start,
                residual=blocked - release + start, blocked=blocked)


def analyze(folders, level):
    rows, written, edges, timing = [], [], [], []
    for folder in folders:
        for i in range(4):
            lines = (folder / f'run{i}_{level}.log').read_text().splitlines()
            tests = orient(pairs(lines), folder.name, folders[0].name)
            if len(tests) != 54:
                raise ValueError('incomplete group')
            data = collect(lines, 'EDGE')
            edges.extend(tuple(split_wait(t, data[t.cb]) for t in pair) for pair in tests)
            for a, b in tests:
                change = relative_timing(a, b, data)
                if change is not None:
                    timing.append(change)
            rows.extend(tests)
            written.extend(downloads(lines, tests))
    stats, delta = report(rows)
    for stat, service, waits in zip(stats, zip(*written), zip(*edges)):
        stat['writeback_ms'] = median(service)/1e6
        for key, values in zip(('before', 'bracket', 'after'), zip(*waits)):
            stat[key+'_us'] = mean(values)/1e3
        stat['wait_mean_us'] = mean(sum(s) for s in waits)/1e3
        stat['wait_p95_us'] = p95([sum(s) for s in waits])/1e3
    differences = sorted((b.blocked-a.blocked)/1e3 for a,b in rows)
    count = len(differences)//20
    delta['mean_wait_change_us'] = mean(differences)
    delta['trimmed_change_us'] = mean(differences[count:len(rows)-count])
    if timing:
        delta['both_slept'] = len(timing)
        delta['both_slept_delta_us'] = {
            k: mean(row[k] for row in timing)/1e3 for k in timing[0]
        }
    return stats, delta


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', type=Path, nargs='+')
    args = parser.parse_args()
    ref = args.folders[0].name
    for folder in args.folders:
        orient([], folder.name, ref)
        if not folder.is_dir() or not list(folder.glob('*.log')):
            parser.error(f'missing trial files in {folder}')
    profile(args.folders)
    for level in [1, 12, 32]:
        traces = [p for p in args.folders if (p / f'proof{level}.bin').exists()]
        if traces:
            if any(p.name != ref for p in traces):
                parser.error('annotated trials require the candidate on the right')
            coverage(traces, level)
        runs = [p for p in args.folders if list(p.glob(f'run*_{level}.log'))]
        if runs:
            print(level, 'folders', *runs, analyze(runs, level))
