#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline audit of B1/B2 in an S9 ABBA capture. All internal times are MONOTONIC ns."""

import argparse
import struct
from bisect import bisect_right
from pathlib import Path
from statistics import median

from submit_room import clock

MS = 1_000_000
NS = 1000 * MS
PERIOD = NS / 120  # nominal guest period, not an assumption about Android
QUEUE, TAKE, RETURN, LIMIT = 7, 8, 14, 19


def active_runs(rows):
    # UID work is not tied to a particular swap. Never invent the location of
    # idle time by spreading a partial occupancy interval across its envelope.
    runs = []
    for a, b, active in sorted(rows):
        if b <= a or active != b - a or (runs and runs[-1][1] > a):
            raise ValueError("partial, empty or overlapping GPU work period")
        if runs and runs[-1][1] == a:
            runs[-1] = runs[-1][0], b
        else:
            runs.append((a, b))
    return runs


def present_times(path):
    earliest = {}
    for line in path.read_text().splitlines():
        fields = list(map(int, line.split()))
        if len(fields) == 3 and 0 < min(fields) and max(fields) < 2**63 - 1:
            _, actual, ready = fields
            earliest[ready] = min(actual, earliest.get(ready, actual))
    return sorted(earliest.items())


def drops(events):
    return [t for (_, old), (t, new) in zip(events, events[1:]) if new < old]


def gaps(runs, start, stop):
    # Only fully bounded gaps. Exclude the idle lead-in and the unfinished tail.
    return [(x, y) for (_, x), (y, _) in zip(runs, runs[1:]) if start <= x < y <= stop]


def overlap(g, a, b):
    return [(max(x, a), min(y, b)) for x, y in g if a < y and x < b]


def frequency(events, start, stop):
    before = [hz for t, hz in events if t <= start]
    if not before:
        raise ValueError("no initial frequency")
    prev, value, area = start, before[-1], 0
    for t, hz in events:
        if start < t < stop:
            area += (t - prev) * value
            prev, value = t, hz
    return (area + (stop - prev) * value) / (stop - start)


def slow_pairs(swaps, idle, down, threshold):
    # Compare only the idle portion INSIDE consecutive queue marks. A drop
    # between the next queue mark and GPU resumption is outside this interval.
    for (a, sid), (b, _) in zip(swaps, swaps[1:]):
        if b - a <= 1.5 * PERIOD:
            continue
        x, y = max(overlap(idle, a, b), key=lambda pair: pair[1] - pair[0], default=(a, a))
        if y - x >= threshold:
            yield sid, x - a, b - x, any(a <= t < x for t in down), any(x <= t < b for t in down)


class Run:
    def __init__(self, path, uid):
        from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

        self.key = path.name
        lines = (path / "local.input").read_text().splitlines()
        self.start = int(lines[0])
        self.input = [int(line.split()[1]) for line in lines[1:]]
        self.display = present_times(path / "run.sf")
        pf = path / "run.pf"
        # Frequency event timestamps need BOOTTIME conversion. GPU work
        # payloads already use MONOTONIC. These tracepoints use different IDs.
        _, self.freq = clock(pf, 1)
        self.down = drops(self.freq)
        rows = []
        for packet in Trace.FromString(pf.read_bytes()).packet:
            for event in packet.ftrace_events.event:
                if event.HasField("gpu_work_period"):
                    p = event.gpu_work_period
                    if p.uid == uid and p.gpu_id == 0:
                        rows.append((p.start_time_ns, p.end_time_ns, p.total_active_duration_ns))
        self.runs = active_runs(rows)
        ring = (path / "ring").read_bytes()
        records = sorted(r for r in struct.iter_unpack("<8Q", ring[64:]) if r[0])
        if not records or records[0][1] > self.start or any(
            b[0] != a[0] + 1 for a, b in zip(records, records[1:])
        ):
            raise ValueError("incomplete S9 history")
        self.mark = {k: {} for k in (QUEUE, TAKE, RETURN, LIMIT)}
        for row in records:
            _, t, k, sid, *_ = row
            if self.start <= t < self.start + 12 * NS and k in self.mark:
                if sid in self.mark[k]:
                    raise ValueError("ambiguous swap ID")
                self.mark[k][sid] = row
        first = min(self.mark[LIMIT].values(), key=lambda r: r[1])
        if not first[6]:
            raise ValueError("expected S9 enabled")
        self.stop, self.hit = first[1], first[3]
        if not (self.runs[0][0] < self.start < self.stop < self.runs[-1][1]
                and self.freq[-1][0] >= self.stop):
            raise ValueError("incomplete Perfetto coverage")

    def swaps(self, stop):
        return sorted((r[1], r[3]) for r in self.mark[QUEUE].values() if r[1] < stop)

    def summary(self, duration):
        a, b = self.start, self.start + duration
        if b > self.stop:
            raise ValueError("window includes S9 waiting")
        swaps = self.swaps(b)
        shown = sum(a <= t < b for t in {v for _, v in self.display})
        busy = sum(y - x for x, y in overlap(self.runs, a, b))
        motion = [t for t in self.input if a <= t < b]
        def ms(t):
            return (t - a) / MS

        print(f"{self.key} {duration/MS:.6f} ms swaps={len(swaps)} shown={shown} "
              f"active_ms={busy/MS:.3f} active_ms/swap={busy/MS/len(swaps):.3f} "
              f"MHz={frequency(self.freq, a, b)/MS:.3f} "
              f"max_input_ms={max(y-x for x,y in zip(motion,motion[1:]))/MS:.3f}")
        idle = gaps(self.runs, a, b)
        big = [(x, y) for x, y in idle if y - x >= PERIOD]
        times = [t for t, _ in swaps]
        if big:
            left = [bisect_right(times, x) for x, _ in big]
            if any(i == 0 or i == len(times) for i in left):
                raise ValueError("unbracketed idle interval")
            before = sum(any(times[i-1] <= t < x for t in self.down)
                         for i, (x, _) in zip(left, big))
            during = sum(any(x <= t < y for t in self.down) for x, y in big)
            inside = sum(times[i] < y for i, (_, y) in zip(left, big))
            longest = max(big, key=lambda pair: pair[1] - pair[0])
            print(f"  gaps>=T {len(big)} total_ms={sum(y-x for x,y in big)/MS:.3f} "
                  f"drop_before={before} drop_inside={during} next_swap_inside={inside} "
                  f"longest_ms={tuple(round(ms(t),3) for t in longest)}")
        def pairs(n):
            return list(slow_pairs(swaps, idle, self.down, PERIOD * n))

        times_by_id = {sid: t for t, sid in swaps}
        slow = pairs(.5)
        if slow:
            def maximum(k):
                return max(self.mark[k][sid][1] - times_by_id[sid] for sid, *_ in slow) / MS
            print("  slow>1.5T with idle>=0/.25/.5/.75/1T",
                  [len(pairs(n)) for n in (0, .25, .5, .75, 1)])
            print(f"  >=.5T drop_before={sum(r[3] for r in slow)} "
                  f"drop_after={sum(r[4] for r in slow)} "
                  f"median_q_to_idle={median(r[1] for r in slow)/MS:.3f} "
                  f"median_idle_to_q={median(r[2] for r in slow)/MS:.3f} "
                  f"max_admit={maximum(RETURN):.3f} max_take={maximum(TAKE):.3f}")

            longer = {row[0] for row in pairs(.75)}
            mids = [row for row in slow if row[0] not in longer]
            ends = {sid: end for (_, sid), (end, _) in zip(swaps, swaps[1:])}
            edges = [t for (t, hz), (_, prev) in zip(self.freq[1:], self.freq) if hz != prev]
            if mids:
                stable = sum(not any(times_by_id[s] <= t < ends[s] for t in edges)
                             for s, *_ in mids)
                print(f"  [.5T,.75T) n={len(mids)} stable={stable} "
                      f"median_interval={median(ends[s]-times_by_id[s] for s,*_ in mids)/MS:.3f}")

    def onset(self):
        def ms(t):
            return (t - self.start) / MS

        print(self.key, "first motion/swap/work(ms)", ms(self.input[0]),
              ms(self.swaps(self.stop)[0][0]), ms(next(x for x, _ in self.runs if x >= self.start)))
        print("  first drops", [(ms(t), hz/MS) for t, hz in self.freq
                                 if t in self.down and 0 < ms(t) < 100])
        a, b = next((x, y) for x, y in self.runs if x <= self.stop < y)
        print(f"  at first limit {self.hit} active={ms(a):.3f}..{ms(b):.3f} "
              f"budget={self.mark[LIMIT][self.hit][4]/MS:.6f} ms")
        print("  freq changes in active run", [(ms(t), hz/MS)
              for (t, hz), (_, prev) in zip(self.freq[1:], self.freq)
              if a <= t < self.stop and hz != prev])
        print("  swap queue_ms admission_ms take_ms_from_queue delta_queue_ms delta_take_ms")
        tail = self.swaps(self.stop)[-10:]
        for (prev, old), (t, sid) in zip(tail, tail[1:]):
            taken = self.mark[TAKE][sid][1]
            print(f"  {sid} {ms(t):.3f} {(self.mark[RETURN][sid][1]-t)/MS:.3f} "
                  f"{(taken-t)/MS:.3f} {(t-prev)/MS:.3f} {(taken-self.mark[TAKE][old][1])/MS:.3f}")
        print("  SF independent ready/actual ms", [(round(ms(r), 3), round(ms(p), 3))
              for r, p in self.display if self.stop - 60 * MS <= r < self.stop])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    uid = int((root / "version").read_text().splitlines()[2])
    runs = [Run(root / name, uid) for name in ("B1", "B2")]
    common = min(r.stop - r.start for r in runs)
    for run in runs:
        for duration in sorted({2 * NS, common, run.stop - run.start}):
            run.summary(duration)
        run.onset()


if __name__ == "__main__":
    main()
