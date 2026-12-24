#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare Android GPU work periods for one UID with panel presentation gaps.

Use an uncompressed Perfetto trace of power/gpu_work_period and overlapping
SurfaceFlinger --latency snapshots. The interval, payload timestamps and
panel times must share CLOCK_MONOTONIC. Do not use ftrace delivery timestamps.
"""

import argparse
from bisect import bisect_right
from pathlib import Path

from present import frames


def read_periods(path, uid, gpu):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    rows = []
    for packet in Trace.FromString(path.read_bytes()).packet:
        bundle = packet.ftrace_events
        if bundle.lost_events:
            raise ValueError("lost ftrace events")
        for event in bundle.event:
            if event.HasField("gpu_work_period"):
                w = event.gpu_work_period
                if w.uid == uid and w.gpu_id == gpu:
                    rows.append((w.start_time_ns, w.end_time_ns, w.total_active_duration_ns))
    return rows


class WorkPeriods:
    def __init__(self, rows):
        self.rows = sorted(rows)
        self.ends = []
        for a, b, active in self.rows:
            if a < 0 or b <= a or not 0 <= active <= b - a:
                raise ValueError("invalid work period")
            if self.ends and a < self.ends[-1]:
                raise ValueError("overlapping work periods for one UID and GPU")
            self.ends.append(b)

    def bounds(self, start, end):
        """Bounds in ns on reported activity inside [start, end)."""
        if end <= start or not self.rows or start < self.rows[0][0] or end > self.ends[-1]:
            raise ValueError("interval outside GPU activity recording or empty")
        low = high = 0
        for i in range(bisect_right(self.ends, start), len(self.rows)):
            a, b, active = self.rows[i]
            if a >= end:
                break
            overlap = min(b, end) - max(a, start)
            # The driver gives a duration, with no placement inside the period.
            low += max(0, active - (b - a - overlap))
            high += min(active, overlap)
        return low, high

    def gaps(self, start, end):
        """Unreported intervals for this UID. Partial activity within a row has no known placement."""
        self.bounds(start, end)  # verify coverage even if no gaps are found
        for i in range(max(1, bisect_right(self.ends, start)), len(self.rows)):
            a, b = max(start, self.ends[i-1]), min(end, self.rows[i][0])
            if a >= end:
                break
            if a < b:
                yield a, b


def measure(work, panel, start, end):
    low, high = work.bounds(start, end)
    period, times = frames(panel)
    if times[0] > start or times[-1] < end:
        raise ValueError("panel recording does not cover the interval")
    shown = [t for t in times if start <= t < end]
    gaps = [(a, b) for a, b in zip(shown, shown[1:]) if 2 * (b - a) > 3 * period]
    busy = sum(100 * work.bounds(a, b)[0] >= 95 * (b - a) for a, b in gaps)
    span = end - start
    return len(shown) * 1e9 / span, low * 100 / span, high * 100 / span, len(gaps), busy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("panel", type=Path)
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--gpu", type=int, default=0)
    parser.add_argument("--start-ns", type=int, required=True)
    parser.add_argument("--end-ns", type=int, required=True)
    parser.add_argument("--gap-us", type=int, help="report gaps between UID periods longer than this threshold")
    args = parser.parse_args()
    if args.gap_us is not None and args.gap_us < 0:
        parser.error("negative gap threshold")
    work = WorkPeriods(read_periods(args.trace, args.uid, args.gpu))
    with args.panel.open() as panel:
        fps, low, high, gaps, busy = measure(work, panel, args.start_ns, args.end_ns)
    print(f"{fps:.2f} FPS, reported GPU active {low:.4f}–{high:.4f}%, "
          f"{gaps} intervals over 1.5 refreshes, {busy} at least 95% active")
    if args.gap_us is not None:
        durations = [b-a for a, b in work.gaps(args.start_ns, args.end_ns) if b-a > args.gap_us * 1000]
        print(f"UID gaps > {args.gap_us} us: {len(durations)}, {sum(durations)/1e6:.3f} ms total")


if __name__ == "__main__":
    main()
