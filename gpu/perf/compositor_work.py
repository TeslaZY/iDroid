#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay compositor CPU load offline. Neither proxy is an ADPF callback clock.

Input is a saved stall_windows capture plus run.sf. Feed only scheduled CPU
time into production FrameHint via framehinttest's fake service. Test several
fixed host durations instead of attributing aggregate logs to individual swaps.
"""
import argparse
import statistics
import subprocess
from pathlib import Path

from present import presentations
from stall_windows import MS, overlap, replay, scheduler, threads, trace_data


def counters(points, runs):
    if len(points) < 2 or any(a >= b for a, b in zip(points, points[1:])):
        raise ValueError("need consecutive ordered observations")
    if not runs or any(x >= y for x, y in runs) or any(
            e > x for (_, e), (x, _) in zip(runs, runs[1:])):
        raise ValueError("invalid CPU timeline")
    # A trace clipped inside the measurement period can silently omit CPU time.
    if points[0] < runs[0][0] or points[-1] > runs[-1][1]:
        raise ValueError("capture does not enclose the requested observations")
    n = 0
    yield points[0], n
    for x, y in zip(points, points[1:]):
        n += overlap(runs, x, y)
        yield y, n


def observations(path, uid, swap_only):
    start, end, _ = replay((path / "local.input").read_text().splitlines())
    actors = threads(path / "threads", uid)
    _, _, events, offset = trace_data(path / "run.pf", uid, 0, 1)
    marks, _, cpu, _, _, _ = scheduler(events, offset, actors, start, end, 4 * MS)
    period, frames = presentations((path / "run.sf").read_text().splitlines(), allow_period_changes=True)
    if swap_only:
        return period, {"swap-wake": list(counters(marks, cpu))}
    if any(ready is None for shown, ready in frames if start <= shown < end):
        raise ValueError("ambiguous buffer timestamp")
    ready = [r for _, r in frames if r is not None and start <= r < end]
    return period, {name: list(counters(values, cpu))
                    for name, values in [("swap-wake", marks), ("sf-ready", ready)]}


def compare(binary, period, samples, host):
    data = "".join(f"{t} {cpu} {period} {host}\n" for t, cpu in samples)
    traces = []
    for mode in ("off", "on"):
        result = subprocess.run([binary, "--replay-compositor", mode], input=data, text=True,
                                capture_output=True, check=True, timeout=30)
        reports = [tuple(map(int, line.split())) for line in result.stdout.splitlines()]
        if len(reports) != len(samples) or any(len(r) != 2 for r in reports):
            raise ValueError("incomplete report pairs")
        traces.append(reports)
    count = 0
    for i, (a, b) in enumerate(zip(*traces)):
        if a[0] != b[0] or a[1] > b[1]:
            raise ValueError("host report changed or guest bound fell")
        if b[1] > a[1]:
            if i < 2 or b[1] != samples[i][1] - samples[i - 1][1]:
                raise ValueError("increase does not equal measured CPU work")
            count += 1
    return count, [statistics.median(v for _, v in r[1:]) / MS for r in traces]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--uid", type=int)
    parser.add_argument("--swap-only", action="store_true",
                        help="omit SF proxy when readiness and display order diverge")
    args = parser.parse_args()
    print("name source assumed_host_ms intervals gt50ms median_cpu_ms raised median_a_ms median_b_ms period_ns clock")
    for path in args.paths:
        uid = args.uid if args.uid is not None else int((path / "uid").read_text())
        period, groups = observations(path, uid, args.swap_only)
        # Mixed dumps identify panel modes, not the instant a hint changed.
        # Compare the two constant-period policies separately in that case.
        periods = [period] if period is not None else sorted({
            int(line) for line in (path / "run.sf").read_text().splitlines()
            if len(line.split()) == 1
        })
        for name, samples in groups.items():
            gaps = [t - x for (x, _), (t, _) in zip(samples, samples[1:])]
            cpus = [b - a for (_, a), (_, b) in zip(samples, samples[1:])]
            for frame_ns in periods:
                for host in (4, 6, 10):
                    n, (a, b) = compare(args.binary.resolve(), frame_ns, samples, host * MS)
                    print(path.name, name, host, len(gaps), sum(g > 50 * MS for g in gaps),
                          round(statistics.median(cpus) / MS, 3), n, round(a, 3), round(b, 3),
                          frame_ns, "model" if period is None else "fixed")


if __name__ == "__main__":
    main()
