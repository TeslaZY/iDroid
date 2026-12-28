#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate paired S12 host bursts. Never interpret a callback as presentation."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from owner_pipeline import Trial, p95
from pass_rects import PAGE, capture, group, one, render_rows


@dataclass(frozen=True)
class Sample:
    cycle: int
    cb: int
    side: int
    cap: int
    frame: int
    start: int
    issued: int
    first: int
    done: int


def records(lines, prefix, cls):
    result = {}
    for line in lines:
        if prefix + ' ' not in line:
            continue
        row = cls(*map(int, line.split(prefix + ' ', 1)[1].split()))
        if row.cb in result:
            raise ValueError('duplicate command')
        result[row.cb] = row
    return result


def bursts(lines, count):
    if not any("test result: ok. 1 passed; 0 failed" in line for line in lines):
        raise ValueError('incomplete run')
    samples = records(lines, 'STREAM', Sample)
    flows = records(lines, 'FLOW', Trial)
    if not samples or samples.keys() != flows.keys():
        raise ValueError('unmatched command')
    groups = defaultdict(list)
    for slot, (cb, sample) in enumerate(samples.items()):
        flow = flows[cb]
        pair, index = divmod(slot, count)
        cycle, side = divmod(pair, 2)
        if (sample.cycle, sample.side, sample.frame) != (cycle, 2 * (side ^ (cycle % 2)), index):
            raise ValueError('missing or reordered side')
        if (flow.layout, flow.policy) != (cycle, sample.side) or flow.ready not in (0, 1):
            raise ValueError('inconsistent worker')
        if not (0 <= sample.start < sample.issued and sample.start < sample.first <= sample.done
                and abs(sample.done - sample.start - flow.completed) <= 2
                and 0 <= flow.entered <= flow.returned and 0 <= flow.blocked <= flow.returned-flow.entered):
            raise ValueError('inconsistent callback interval')
        group_rows = groups[cycle, sample.side]
        if group_rows:
            previous = group_rows[-1][0]
            if (previous.cb + 2 != cb or previous.done > sample.first or
                    previous.issued > sample.start or previous.cap != sample.cap):
                raise ValueError('out of order')
        group_rows.append((sample, flow))
    if len(samples) % (count * 2):
        raise ValueError('truncated burst')
    return groups


def read(path, count, trace):
    with path.with_suffix('.bin').open('rb') as f:
        head = PAGE.unpack(f.read(PAGE.size))
    if head[0] or head[125] != 4 or not head[127] or bool(head[128]) != trace:
        raise ValueError('wrong probe mode')
    if not trace and not sum(head[1:125]):
        raise ValueError('inactive control page')
    return bursts(path.read_text().splitlines(), count)


def summary(rows):
    first = rows[0][0]
    end = rows[-1][0]
    n = len(rows)
    if n < 2:
        raise ValueError('throughput requires a burst')
    return dict(issue=end.issued/n, whole=end.done/n, interval=(end.done-first.done)/(n-1),
                first=first.done, outstanding=end.done-end.issued,
                ready=sum(f.ready for _, f in rows), blocked=sum(f.blocked for _, f in rows)/n)


def compare(paths, name):
    # Each replicate swaps the actual implementation labels on odd runs.
    pairs = []
    for path in paths:
        for i in range(4):
            groups = read(path / f'{name}{i}.log', 6, False)
            if len(groups) != 58:
                raise ValueError('unexpected group size')
            for cycle in range(5, 29):
                pair = [summary(groups[cycle, side]) for side in (0, 2)]
                pairs.append(pair[::-1] if i % 2 else pair)
    print(name, 'matched bursts', len(pairs))
    for column in zip(*pairs):
        print('median/P95 us', {k: (round(median(r[k] for r in column)/1e3, 2),
                                   round(p95([r[k] for r in column])/1e3, 2))
                                for k in column[0] if k != 'ready'},
              'permission count', sum(r['ready'] for r in column))
    for k in ('issue', 'whole', 'interval'):
        changes = [a[k]-b[k] for a, b in pairs]
        print('paired saving', k, round(median(changes)/1e3, 2), 'us',
              'wins', sum(x > 0 for x in changes))


def guard(first, final, retried):
    if retried not in (0, 1) or (retried and first not in (1, 2)) or (not retried and first != final):
        raise ValueError('invalid lock retry')
    return first, final, retried


def inspect(path, count):
    controls = read(path, count, True)
    samples = {s.cb: s.side for burst in controls.values() for s, _ in burst}
    events = capture(path.with_suffix('.bin'))
    index = {k: group(events[k]) for k in (64, 65, 66, 67, 68, 69)}
    results = [Counter(), Counter()]
    seen = set()
    for row in render_rows(events):
        cb, tag = row['cb'], row['tag']
        if cb not in samples or row['index'] != 5:
            continue
        if cb in seen or row['reach'][2:] != (3408, 2272):
            raise ValueError('wrong target')
        seen.add(cb)
        r = results[samples[cb] // 2]
        local = bool(index[64].get(tag))
        if local != (0 < row['pixels'] < 3408*2272):
            raise ValueError('actual preload disagrees with hint')
        explicit = bool(index[67].get(tag))
        if explicit and local:
            roles = index[65][tag]
            if (one(index[66], cb-1).v[1] != 2 or len(roles) != 3
                    or {e.v[2] for e in roles} != {0, 2, 3} or any(e.v[7] for e in roles)):
                raise ValueError('incomplete geometry proof')
        facts = []
        for job in [cb-1, cb]:
            if not index[69].get(job):
                if explicit or index[68].get(job):
                    raise ValueError('missing eligibility')
                continue
            state = guard(*one(index[69], job).v[1:4])
            if (not state[1]) != bool(one(index[68], job).v[2]) or (explicit and state[1]):
                raise ValueError('invalid permission')
            facts.append(state)
        r['total'] += 1
        r['local'] += int(local)
        r['busy'] += int(any(s[0] == 1 for s in facts))
        r['busy_then_local'] += int(local and explicit and any(s[2] for s in facts))
    if seen != samples.keys():
        raise ValueError('incomplete rendering')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', type=Path, nargs='+')
    parser.add_argument('--compare', choices=['ref', 'fast', 'base', 'parts', 'same'])
    parser.add_argument('--count', type=int, choices=[1, 6], default=6)
    args = parser.parse_args()
    if args.compare:
        compare(args.paths, args.compare)
    else:
        for path in args.paths:
            print(path, inspect(path, args.count))
