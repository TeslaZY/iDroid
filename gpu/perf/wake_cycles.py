#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline S12 wake analysis. A scheduler edge is not an IPC message ID."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from pathlib import Path
from statistics import mean
import sys

from buffer_timeline import union_duration
from stall_windows import MS


def roles(path, uid):
    """A label is only a last-hop process, never an inferred method."""
    process = {}
    labels = {}
    for line in (path / 'threads').read_text().splitlines():
        owner, pid, tid, name = line.split(None, 3)
        if owner == str(uid):
            process[int(tid)] = int(pid)
            if pid == tid:
                labels[int(pid)] = name.strip('[]')
    return {t: labels.get(p, '') for t, p in process.items()}


class WakeCycles:
    """Count work between sleeps independently of the number of CPU migrations."""

    def __init__(self, events, offset, main, cpu, sends, owners):
        self.cpu = cpu
        self.sends = sends
        self.owners = owners
        self.out = []
        self.returns = {}
        last_out = {}
        resumed = {}
        # Require a directed wake to the same task and an uninterrupted
        # scheduling slice on the return leg. This cannot identify a payload.
        for stamp, waking, src, dst, core, _, _ in sorted(events):
            t = stamp-offset
            if not waking:
                resumed.pop(src, None)
                last_out.pop(src, None)
                if dst:
                    resumed[dst] = (t, core)
            elif src == main and dst and dst != main:
                self.out.append((t, dst))
                last_out[dst] = t
            elif dst == main:
                sent = last_out.get(src)
                ran, where = resumed.get(src, (-1, -1))
                direct = sent is not None and sent <= ran <= t and core == where
                self.returns.setdefault(t, []).append((src, sent if direct else None))

    def span(self, left, made, wakes):
        pairs = [(a, b) for a, b in wakes if left <= a < b < made]
        end = pairs[-1][1] if pairs else left
        first = pairs[0][1] if pairs else left
        begin_cpu = union_duration(self.cpu, left, first)
        middle_cpu = union_duration(self.cpu, first, end)
        direct = 0
        peer = Counter()
        prev = left
        for start, t in pairs:
            candidates = self.returns[t]
            src, sent = candidates[0] if len(candidates) == 1 else (None, None)
            if start < prev:
                raise ValueError("overlapping sleep intervals")
            peer[self.owners.get(src)] += 1
            direct += int(sent is not None and prev <= sent <= start)
            prev = t
        # A repeated destination may have valid, different messages.
        # Do not label a wake as redundant, even with no new socket send.
        seen = {}
        sent_repeat = repeated = 0
        wm = calc = 0
        outbound = self.out[bisect_left(self.out, (left,)):bisect_left(self.out, (made,))]
        for t, dst in outbound:
            if t >= end:
                break
            role = self.owners.get(dst)
            if role not in ('WindowManager', 'Calculator'):
                continue
            wm += role == 'WindowManager'
            calc += role == 'Calculator'
            if dst in seen:
                repeated += 1
                sent_repeat += (bisect_right(self.sends, t) == bisect_left(self.sends, seen[dst]))
            seen[dst] = t

        def nsend(limit):
            return bisect_left(self.sends, limit)-bisect_left(self.sends, left)

        targets = [t for t, dst in outbound
                   if self.owners.get(dst) in ('WindowManager', 'Calculator', 'LaunchOS')]

        # Use fixed windows, and mark absent destinations rather than charging
        # the entire interval to a late or missing first wake.
        first_out = targets[0] if targets else None
        early = left + 3*MS
        stop = left + 5*MS
        return dict(first_run_ms=begin_cpu/MS, between_wakes_ms=middle_cpu/MS,
                    between_runs=max(0, len(pairs)-1), direct_returns=direct,
                    wm_to_main=peer['WindowManager'], calculator_to_main=peer['Calculator'],
                    main_to_wm=wm, main_to_calculator=calc, same_tid_repeats=repeated,
                    repeats_without_new_send=sent_repeat, sends_before=nsend(made),
                    first_peer_ms=None if first_out is None else (first_out-left)/MS,
                    first_peer_cpu_ms=None if first_out is None else union_duration(self.cpu, left, first_out)/MS,
                    cpu_3ms=union_duration(self.cpu, left, early)/MS if early <= made else None,
                    sends_3ms=nsend(early) if early <= made else None,
                    peers_3ms=bisect_left(targets, early) if early <= made else None,
                    sends_5ms=nsend(stop) if stop <= made else None,
                    peers_5ms=bisect_left(targets, stop) if stop <= made else None)


def quartiles(rows, key='before'):
    ordered = sorted(rows, key=lambda r: r[key])
    n = len(ordered)//4
    if not n:
        raise ValueError("at least four complete cycles required")
    return ordered[:n], ordered[-n:]


def summary(rows):
    out = {}
    for k in ('cycle', 'before', 'running', 'prelude_wakes', 'cpu_before_last_wake',
              'first_run_ms', 'between_wakes_ms', 'between_runs', 'cpu_after_last_wake',
              'direct_returns', 'main_to_wm', 'main_to_calculator', 'wm_to_main',
              'calculator_to_main', 'same_tid_repeats', 'repeats_without_new_send',
              'sends_before', 'sends_5ms', 'peers_5ms', 'first_peer_ms', 'first_peer_cpu_ms',
              'cpu_3ms', 'sends_3ms', 'peers_3ms', 'wait'):
        out[k] = mean(row[k] for row in rows) if all(row[k] is not None for row in rows) else None
    return out


if __name__ == '__main__':
    from critical_spans import analyze
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', nargs='+', type=Path)
    parser.add_argument('--rank', choices=['before', 'cycle'], default='before')
    args = parser.parse_args()
    writer = None
    for path in args.capture:
        rows = list(analyze(path, wake_details=True))
        for label, sample in zip(('fast', 'slow'), quartiles(rows, args.rank)):
            result = dict(source=path.parents[1].name, capture=path.name,
                          rank=args.rank, group=label, n=len(sample), **summary(sample))
            if writer is None:
                writer = csv.DictWriter(sys.stdout, list(result))
                writer.writeheader()
            writer.writerow(result)
