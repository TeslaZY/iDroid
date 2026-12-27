#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline P0 analyzer. All time fields are ns. Missing samples stay missing."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import os
from pathlib import Path
from statistics import median
import struct
import sys

ROW = struct.Struct('<16Q')
SIZE = 16 << 20
ARM = 0x50305430
FEATURE = 1 << 44
LIMIT = 250_000_000


@dataclass(frozen=True)
class Event:
    k: int
    at: int
    pid: int
    tid: int
    v: tuple


def template(path):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
        f.write(struct.pack('<QQ', 0, ARM))
        f.truncate(SIZE)


def load(path):
    data = path.read_bytes()
    if len(data) != SIZE:
        raise ValueError('wrong trace length')
    count, state = struct.unpack_from('<QQ', data)
    if state != ARM or not 0 < count < SIZE//ROW.size:
        raise ValueError('trace not stopped, empty or overflowed')
    out = []
    for i in range(1, count+1):
        ticket, k, at, pid, tid, *v = ROW.unpack_from(data, i*ROW.size)
        if ticket != i or not at:
            raise ValueError('incomplete record')
        out.append(Event(k, at, pid, tid, tuple(v)))
    return out


def index(events, key):
    # Ambiguous keys may denote a reused identity or a restart. Never take the last.
    result = {}
    for e in events:
        k = key(e)
        result[k] = None if k in result else e
    return result


def calibration(anchors, guest_ns):
    """Estimate guest minus RAW locally. Reject stale or disagreeing readings."""
    i = bisect_left(anchors, (guest_ns,))
    if i == 0 or i == len(anchors):
        return None
    left, right = anchors[i-1:i+1]
    if any(abs(g-guest_ns) > LIMIT or not 0 <= b-a <= 20_000 for g, a, b in (left, right)):
        return None
    lo = min(g-b for g, a, b in (left, right))-100
    hi = max(g-a for g, a, b in (left, right))+100
    if hi-lo > 25000:
        return None
    return (lo+hi)//2, (hi-lo+1)//2


def wake(receives, fired, previous, begin, error, creator):
    if not creator or not previous or not creator.tid:
        return {}
    # Only an expiry that arrived *during* the last wait, on the creating thread.
    candidates = [e for e in receives if e.tid == creator.tid and previous < e.at <= begin+error]
    if len(candidates) != 1:
        return {}
    e, = candidates
    t = fired.get((e.pid, *e.v[:3]))
    entry, dequeue, waiting, resumed, loops = e.v[3:8]
    if not (t and loops and entry <= waiting <= t.at <= resumed <= dequeue <= e.at <= begin-error):
        return {}
    return dict(timer=e.v[0], timer_seq=e.v[2], wait_loops=loops, resume_raw=resumed,
                enqueue_to_resume=resumed-t.at, resume_to_create=begin-resumed,
                timer_return_to_create=begin-e.at)


def analyze(host, guest):
    by = defaultdict(list)
    for e in host+guest:
        by[e.k].append(e)
    if len(by[10]) != 1 or not all(x & FEATURE for x in by[10][0].v[:2]):
        raise ValueError('require one session with GUEST_TIMES offered and negotiated')
    if len({e.pid for e in by[1]}) != 1:
        raise ValueError('require one display process')
    pid = by[1][0].pid
    contexts = index(by[2], lambda e: e.v[0])
    swaps = index(by[1], lambda e: e.v[0])
    links = index(by[12], lambda e: e.v[1])
    fired = index(by[3], lambda e: (e.pid, *e.v[:3]))
    receives = [e for e in by[4] if e.pid == pid]
    anchors = sorted((e.v[3], e.v[2], e.v[4]) for e in by[1])
    db = {k: index(by[k], lambda e: e.v[:2]) for k in (11, 30, 31, 32, 33, 40, 41)}
    display = index(by[34], lambda e: e.v[1:3])
    ordered = sorted(by[1], key=lambda e: e.at)
    prior = {b.v[0]: a.at for a, b in zip(ordered, ordered[1:])}
    counts = Counter()
    rows = []
    for key, msg in db[30].items():
        q, seq = key
        context = contexts.get(q >> 40)
        if not context or context.pid != pid:
            counts['other_or_unknown_context'] += 1
            continue
        info, work, stage = (db[k].get(key) for k in (31, 32, 33))
        if not (msg and info and work and stage and work.v[6]):
            counts['incomplete_command'] += 1
            continue
        _, _, count, began, commit, posted, free, take, pre, gate, leave = msg.v
        need, own, done, after, answered, waits, note, hand, returned = info.v[2:]
        if not (0 < began <= commit <= posted and
                0 < take <= pre <= gate <= leave <= note <= hand <= stage.at <= returned):
            counts['stamp_missing_or_order'] += 1
            continue
        row = dict(queue=q, seq=seq, take_raw=take, encode=commit-began, commit_to_stamp=posted-commit,
                   take_to_stage=stage.at-take, precheck=pre-take, backlog=gate-pre,
                   gate=leave-gate, after_gate=stage.at-leave, gate_required=waits,
                   early_answer=answered, control_target=need, lane_target=own,
                   control_before=done, control_after=after, wait_offering=work.v[2],
                   help_lane=work.v[3], take_control=work.v[4], helpers=work.v[5],
                   # Time from an unsatisfied predicate to its next evaluation.
                   # This can include scheduling and helping, not just sleep.
                   control_recheck_ns=work.v[7], lane_recheck_ns=work.v[8],
                   control_rechecks=work.v[9], lane_rechecks=work.v[10])
        rows.append(row)
        writer = display.get(key)
        link = writer and links.get(writer.v[0])
        swap = link and swaps.get(link.v[0])
        if swap and swap.v[1] == link.v[2]:
            row.update(swap=swap.v[0], swap_raw=swap.at)
        cal = calibration(anchors, posted)
        start_cal = calibration(anchors, began)
        if not cal or not start_cal:
            counts['no_clock_pair'] += 1
            continue
        off, err = cal
        begin = began-start_cal[0]
        row.update(begin_raw=begin, clock_error=max(err, start_cal[1]))
        creator = db[40].get((q, began))
        if creator and swap and 'swap' in row:
            row.update(wake(receives, fired, prior.get(swap.v[0]), begin, start_cal[1], creator))
        batch, direct = db[11].get((q, count)), db[41].get(key)
        if bool(batch) == bool(direct) or (direct and direct.v[2] != count):
            counts['no_unique_publish'] += 1
            continue
        if direct:
            a, b = direct.v[3:5]
            if not posted <= a <= b:
                counts['invalid_publish'] += 1
                continue
            lo, hi = a-off-err, b-off+err
            cmin, cmax = a-commit, b-commit
        else:
            lo, hi = batch.v[2:4]
            if not posted-off-err <= batch.v[5] <= lo <= hi:
                counts['invalid_batch'] += 1
                continue
            cmin, cmax = max(posted-commit, lo+off-err-commit), hi+off+err-commit
        if lo > take or hi-lo > 50_000 or free > take:
            counts['publish_uncertain'] += 1
            continue
        row.update(route='direct' if direct else 'batch', commit_to_publish_min=cmin,
                   commit_to_publish_max=cmax, publish_to_take_min=max(0, take-hi),
                   publish_to_take_max=take-lo, ring_free_raw=free or None)
        if free:
            row.update(behind_previous_min=max(0, free-hi), behind_previous_max=max(0, free-lo),
                       transport_min=max(0, take-max(free, hi)), transport_max=take-max(free, lo))
    if not rows:
        raise ValueError('no matched display command buffers')
    return sorted(rows, key=lambda r: r['take_raw']), counts

def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('directory', type=Path)
    cli.add_argument('--templates', action='store_true', help='only create two new empty local files')
    args = cli.parse_args()
    host, guest = (args.directory/n for n in ('p0.bin', 'idroid-p0.bin'))
    if args.templates:
        args.directory.mkdir(exist_ok=True, parents=True)
        for target in (host, guest):
            template(target)
        return
    rows, counts = analyze(load(host), load(guest))
    columns = list(dict.fromkeys(k for r in rows for k in r))
    csvout = csv.DictWriter(sys.stdout, fieldnames=columns)
    csvout.writeheader()
    csvout.writerows(rows)
    print('matched', len(rows), 'writers', sum('swap' in r for r in rows),
          'routes', Counter(r.get('route', 'unknown') for r in rows), 'excluded', dict(counts),
          file=sys.stderr)
    for field in ('resume_to_create', 'encode', 'commit_to_publish_min', 'commit_to_publish_max',
                  'publish_to_take_min', 'publish_to_take_max', 'take_to_stage', 'gate'):
        data = [r[field] for r in rows if field in r]
        print(field, 'n', len(data), 'median_ns', median(data) if data else None, file=sys.stderr)


if __name__ == '__main__':
    main()
