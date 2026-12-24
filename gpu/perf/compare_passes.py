#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare CBPass traces with the same target draws and aggregate work counts.

One vote per common group. Does not match shader inputs or scissors. Always
check coverage and wall-clock frame times. Optional frequency matching uses
uncompressed Android Perfetto traces with ftrace timestamps in BOOTTIME.
"""
import argparse
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path
from statistics import median

from completion_passes import buffers, read_parts


def frequency_events(path, gpu):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    offsets, events = [], []
    for packet in Trace.FromString(path.read_bytes()).packet:
        clocks = {c.clock_id: c.timestamp for c in packet.clock_snapshot.clocks}
        if 6 in clocks and 3 in clocks:
            offsets.append(clocks[6] - clocks[3])
        bundle = packet.ftrace_events
        if bundle.lost_events or (bundle.event and bundle.ftrace_clock):
            raise ValueError("lost events or unexpected ftrace clock")
        for event in bundle.event:
            if event.HasField("gpu_frequency") and event.gpu_frequency.gpu_id == gpu:
                events.append((event.timestamp, event.gpu_frequency.state))
    if not offsets or max(offsets) - min(offsets) > 50_000 or not events:
        raise ValueError("missing GPU frequency events or unstable BOOTTIME offset")
    offset = round(median(offsets))
    return sorted((t - offset, rate) for t, rate in events)


def stable_rate(events, start, stop):
    # Bracket the entire submission, including gaps between its parts. Allow
    # for clock conversion uncertainty and reject any reported transition.
    left = bisect_right(events, (start - 50_000,)) - 1
    right = bisect_right(events, (stop + 50_000, float("inf")))
    if left < 0 or right == len(events):
        return None
    rate = events[left][1]
    return rate if rate and all(x == rate for _, x in events[left:right]) else None


def capture(paths, seconds, rates=None):
    events, timings, start_file = map(Path, paths)
    start = int(start_file.read_text())
    with timings.open() as stream:
        parts = read_parts(stream, group_work=True)
    grouped = defaultdict(list)
    total = matched = 0
    for _, row in buffers(events.read_bytes(), parts, start, start + seconds * 10**9, group_work=True):
        total += 1
        if row:
            matched += 1
            if row["large_ns"] and row["rg_size_ns"] and row["screen"] > 4:
                rate = stable_rate(rates, *row["interval"]) if rates is not None else 0
                if rate is not None:
                    grouped[rate, row.pop("work")].append(row)
    print(events.stem, "total", total, "matched", matched, "selected", sum(map(len, grouped.values())))
    return grouped


def compare(a, b, minimum):
    keys = [k for k in a.keys() & b.keys() if min(len(a[k]), len(b[k])) >= minimum]
    if not keys:
        raise ValueError("no sufficiently repeated common groups")
    counts = [sum(len(t[k]) for k in keys) for t in (a, b)]
    results = {}
    for field in ("gpu", "large_ns", "large_clear_ns", "large_load_ns", "next_screen_ns",
                  "rg_size_ns", "screen_ns", "residual_ns"):
        pairs = [(median(r[field] for r in a[k]), median(r[field] for r in b[k])) for k in keys]
        delta = [y - x for x, y in pairs]
        results[field] = (median(x for x, _ in pairs), median(y for _, y in pairs),
                          median(delta), sum(d < 0 for d in delta))
    return len(keys), counts, results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for tag in ("a", "b"):
        parser.add_argument("--" + tag, nargs=3, required=True, metavar=("EVENTS", "TIMINGS", "START"))
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--minimum", type=int, default=3)
    parser.add_argument("--traces", nargs=2, type=Path, metavar=("A_PF", "B_PF"))
    parser.add_argument("--frequency-gpu", type=int, default=1)
    args = parser.parse_args()
    if min(args.seconds, args.minimum) < 1:
        parser.error("positive duration and group sizes required")
    rates = [frequency_events(p, args.frequency_gpu) for p in args.traces] if args.traces else [None, None]
    a_groups = capture(args.a, args.seconds, rates[0])
    b_groups = capture(args.b, args.seconds, rates[1])
    try:
        groups, counts, results = compare(a_groups, b_groups, args.minimum)
    except ValueError as exc:
        parser.error(str(exc))
    print("groups", groups, "samples", *counts)
    for name, (a, b, delta, wins) in results.items():
        print(f"{name} A_ms={a/1e6:.4f} B_ms={b/1e6:.4f} paired_delta_ms={delta/1e6:+.4f} faster={wins}/{groups}")


if __name__ == "__main__":
    main()
