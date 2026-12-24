#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join WindowServer GUEST_TIMES to matched GPU parts. All time values in ns.

The guest stamps the ring before publishing. The host's observation is a
diagnostic scan, not necessarily the first consumer of this buffer.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path
from statistics import median
from struct import Struct

from completion_flow import ROW
from completion_passes import read_parts
from display_flow import interval, pace_by_sequence, pace_counts, records
from present import presentations
from target_bursts import ownership

MARK = Struct("<40Q")


class Calibration:
    """Bracket each host observation with nearby SwapEnd clock readings."""

    def __init__(self, raw):
        self.times = []
        self.offsets = []
        if len(raw) % ROW.size:
            raise ValueError("partial swap stamp")
        base = None
        for kind, _, before, _, after, ticks, numer, denom in ROW.iter_unpack(raw):
            if kind != 21:
                continue
            if not (0 < before <= after and ticks and numer and denom):
                raise ValueError("invalid timebase sample")
            if base is not None and base != (numer, denom):
                raise ValueError("timebase changed")
            base = numer, denom
            if after - before > 2_000:
                continue
            midpoint = (before + after) // 2
            if self.times and midpoint <= self.times[-1]:
                raise ValueError("out of order timebase sample")
            self.times.append(midpoint)
            self.offsets.append(midpoint - ticks * numer // denom)
        if len(self.times) < 2:
            raise ValueError("missing calibration records")

    def offset(self, t):
        i = bisect_left(self.times, t)
        if not i or i == len(self.times) or self.times[i] - self.times[i-1] > 100_000_000:
            return None
        left, right = self.offsets[i-1:i+1]
        if abs(right - left) > 5_000:
            return None
        return (left + right) // 2


def guest_times(raw):
    if not raw or len(raw) % ROW.size:
        raise ValueError("partial event capture")
    rows = ROW.iter_unpack(raw)
    if next(rows)[0] < len(raw)//ROW.size - 1:
        raise ValueError("unpublished event records")
    data = {}
    client = None
    for kind, _, q, who, cb, begin, commit, post in rows:
        if client is None:
            client = who
        if who != client:
            raise ValueError("mixed clients")
        if kind != 10:
            continue
        if (q, cb) in data:
            raise ValueError("duplicate guest times")
        if not 0 < begin <= commit <= post:
            raise ValueError("bad guest timestamp order")
        data[q, cb] = begin, commit, post
    if not data:
        raise ValueError("no GUEST_TIMES events")
    return data


def shadow_samples(raw, stamps, observed, start, end, *, clock=None):
    """GDetail: bracket the shadow sync separately from upload range notification."""
    if len(raw) % MARK.size or start >= end:
        raise ValueError("partial GDetail capture or invalid interval")
    # ownership marks duplicate observations with None. We can't tell
    # which side of a measurement boundary those observations fell on.
    if any(t is None for t in observed.values()):
        raise ValueError("ambiguous GDetail observation")
    pending = {k for k, t in observed.items() if start <= t < end}
    samples = []
    for r in MARK.iter_unpack(raw):
        key = r[16], r[17]
        if key not in observed or not start <= observed[key] < end:
            continue
        if key not in pending or key not in stamps:
            raise ValueError("duplicate or unpaired GDetail sample")
        pending.remove(key)
        _, commit, post = stamps[key]
        if not (0 < r[0] <= commit <= r[1] <= r[5] <= r[39] <= r[6] <= r[14] <= post <= r[15]):
            raise ValueError("GDetail and guest times disagree")
        sample = dict(commit=post-commit, sync=r[39]-r[5], upload=r[6]-r[39],
                      writable_bytes=r[25], readonly_bytes=r[29], changed_chunk_bytes=r[32],
                      large_buffers=r[34], large_bytes=r[35])
        if clock is not None:
            offset = clock.offset(observed[key])
            if offset is None:
                raise ValueError("missing calibration for shadow sample")
            sample["sync_return"] = r[39] + offset
        samples.append(sample)
    if pending or not samples:
        raise ValueError("missing GDetail samples")
    return samples


def preceding_syncs(samples, pace, slow_pairs, period):
    """Inspect returns near enqueue, without asserting ownership of a frame."""
    ordered = sorted(samples, key=lambda s: s["sync_return"])
    ends = [s["sync_return"] for s in ordered]
    for i, j in slow_pairs:
        flags = pace_counts(pace, i, j, period, "slow")
        if not flags["slow_consecutive_request_and_target_gap"]:
            continue
        enqueue = pace[i][3]
        lo = bisect_right(ends, enqueue - period)
        hi = bisect_right(ends, enqueue)
        yield i, ordered[lo:hi]


def stages(parts, mapping, stamps, clock, target):
    owners, observed = mapping
    first, last = {}, {}
    hits = Counter()
    for i, key in owners.items():
        part = parts[i]
        first[key] = min(first.get(key, i), i)
        last[key] = max(last.get(key, 0), part.start+part.duration)
        hits[key] += sum(dim == target for dim, _ in part.passes)
    for key in sorted(first):
        q, cb = key
        previous = q, cb-1
        t = observed.get(key)
        if key not in stamps or not t or previous not in last:
            continue
        offset = clock.offset(t)
        if offset is None:
            continue
        begin, commit, post = (x + offset for x in stamps[key])
        # Preserve overlap with the previous command buffer and with host scans.
        part = parts[first[key]]
        values = dict(
            begin_after_previous=begin-last[previous], encode=commit-begin, commit_to_stamp=post-commit,
            scan_after_stamp=t-post, gpu_after_stamp=part.start-post, span=last[key]-part.start,
            gap=part.start-last[previous])
        if part.cpu_times:
            record, submit, scheduled = part.cpu_times
            values.update(stamp_to_record=record-post, record_to_submit=submit-record,
                          scheduling=scheduled-submit, scheduled_to_gpu=part.start-scheduled)
        yield key, hits[key], values


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("events", "stamps", "timings", "start"):
        ap.add_argument(name, type=Path)
    ap.add_argument("--seconds", type=int, required=True)
    ap.add_argument("--target", type=int, nargs=2, default=(2400, 1230))
    ap.add_argument("--min-passes", type=int, default=18)
    ap.add_argument("--cb", type=int, action="append")
    ap.add_argument("--marks", type=Path, help="optional GDetail records from the same WindowServer")
    ap.add_argument("--display", nargs=3, type=Path, metavar=("TRANSACTIONS", "PACE", "PANEL"),
                    help="inspect one refresh before enqueue for consecutive request/target gaps")
    args = ap.parse_args()
    if args.display and not args.marks:
        ap.error("--display requires --marks")
    if args.min_passes <= 0 or min(args.target) <= 0 or args.seconds <= 0:
        ap.error("positive extent, count and duration required")
    raw = args.events.read_bytes()
    stamps = guest_times(raw)
    clock = Calibration(args.stamps.read_bytes())
    start = int(args.start.read_text())
    end = start + args.seconds*10**9
    with args.timings.open() as f:
        parts = read_parts(f, with_cpu=True)
    mapping = ownership(raw, parts, start, end)
    if args.marks:
        samples = shadow_samples(args.marks.read_bytes(), stamps, mapping[1], start, end,
                                 clock=clock if args.display else None)
        print("samples", len(samples), "changed", sum(s["changed_chunk_bytes"] > 0 for s in samples))
        for field in samples[0]:
            if field == "sync_return":
                continue
            values = sorted(s[field] for s in samples)
            print(field, "p50/p95/p99/max", median(values), values[len(values)*95//100],
                  values[len(values)*99//100], values[-1])
        if args.display:
            tx, raw_pace, panel = args.display
            trace = records(tx.read_bytes())
            pace = pace_by_sequence(raw_pace.read_bytes(), trace[0])
            display = presentations(panel.read_text().splitlines())
            pairs = []
            counts = interval(trace, display, start, end-start, pace=pace, slow_pairs=pairs)
            print("slow", len(pairs), "paired", counts["slow_paired"])
            for seq, xs in preceding_syncs(samples, pace, pairs, display[0]):
                print("preceding", seq, "changed", sum(s["changed_chunk_bytes"] > 0 for s in xs),
                      "sync_ns", *(s["sync"] for s in xs))
    rows = list(stages(parts, mapping, stamps, clock, tuple(args.target)))
    if not rows:
        ap.error("no matching consecutive buffers with clock coverage")
    keys = {(q, cb+i) for (q, cb), hits, _ in rows if hits >= args.min_passes for i in (-1, 0, 1, 2)}
    print("paired", len(rows), "clock_samples", len(clock.times))
    print("queue cb passes", *rows[0][2], "(ms)")
    for key, hits, row in rows:
        if key in keys or key[1] in (args.cb or []):
            print(*key, hits, *(f"{x/1e6:.3f}" for x in row.values()))
    print("column_medians", *(f"{median(row[k] for _, _, row in rows)/1e6:.3f}" for k in rows[0][2]))


if __name__ == "__main__":
    main()
