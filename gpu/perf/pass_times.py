#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Break down sampled M2V_TRACE_PASSES command buffers, not displayed frames."""

import argparse
import heapq
import itertools
import math
import re
import statistics
import sys
from collections import defaultdict


HEADER = re.compile(
    r"m2v-passes start=(\d+|\?) ns=(\d+|\?) truncated=(true|false) "
    r"recording=(\d+) commit=(\d+) scheduled=(\d+) retiring=(\d+)(?=\s|$)"
)
PASS = re.compile(r" (\S+?)@\d+=(\d+|\?)(?=\s|$)")
TARGET = re.compile(r"([A-Za-z]+\d+x\d+)")


def overlap(buffers):
    """Prior sampled buffers outstanding at each commit, across all queues in one run."""
    pending = []
    in_use = []
    result = {"older_unscheduled": 0, "older_unretired": 0, "peak_older_unretired": 0}
    for commit, group in itertools.groupby(sorted(buffers), key=lambda row: row[0]):
        # A shared timestamp establishes no ordering among the new commits.
        for heap in (pending, in_use):
            while heap and heap[0] <= commit:
                heapq.heappop(heap)
        previous = len(in_use)
        unscheduled = bool(pending)
        result["peak_older_unretired"] = max(result["peak_older_unretired"], previous)
        for _, scheduled, retiring in group:
            result["older_unscheduled"] += unscheduled
            result["older_unretired"] += previous > 0
            heapq.heappush(pending, scheduled)
            heapq.heappush(in_use, retiring)
    return result


def summarize(lines, target=None, window=None):
    """Group stage durations in ns. Keep CPU measurements without GPU calibration."""
    stages = defaultdict(list)
    spans = defaultdict(list)
    counts = defaultdict(int)
    buffers = []
    for line in lines:
        match = HEADER.search(line)
        if not match:
            continue
        start, duration, truncated, *cpu = match.groups()
        if window is not None:
            if start == "?" or duration == "?":
                continue
            begin, end = window
            if not (begin <= int(start) < end and int(start) + int(duration) <= end):
                continue
            if not (int(cpu[2]) <= int(start) and int(start) + int(duration) <= int(cpu[3])):
                counts["clock_mismatch"] += 1
                continue
        passes = PASS.findall(line, match.end())
        if truncated == "true" or not passes:
            counts["incomplete"] += 1
            continue
        names = []
        for label, ns in passes:
            size = TARGET.match(label)
            names.append((size[1] if size else label.split("~")[0], ns))
        if target and not any(name == target for name, _ in names):
            continue
        recording, commit, scheduled, retiring = map(int, cpu)
        if not 0 < recording <= commit <= scheduled <= retiring:
            counts["invalid_cpu"] += 1
            continue
        counts["buffers"] += 1
        buffers.append((commit, scheduled, retiring))
        stages["record to commit"].append(commit - recording)
        stages["commit to scheduled"].append(scheduled - commit)
        stages["commit to retire"].append(retiring - commit)
        if start != "?" and duration != "?":
            begin, elapsed = int(start), int(duration)
            if scheduled <= begin <= begin + elapsed <= retiring:
                stages["scheduled to GPU"].append(begin - scheduled)
                stages["GPU span"].append(elapsed)
                stages["GPU end to retire"].append(retiring - begin - elapsed)
            else:
                counts["clock_mismatch"] += 1
        else:
            counts["uncalibrated"] += 1
        for name, ns in names:
            if ns == "?":
                counts["missing_pairs"] += 1
            else:
                spans[name].append(int(ns))
    return counts, stages, spans, buffers


def report(lines, target, window=None):
    counts, stages, spans, buffers = summarize(lines, target, window)
    print(" ".join(f"{key}={value}" for key, value in sorted(counts.items())))
    if not counts["buffers"]:
        return False
    print(" ".join(f"{key}={value}" for key, value in overlap(buffers).items()))
    print("stage, samples, median ms, p90 ms")
    for name, values in stages.items():
        p90 = sorted(values)[math.ceil(len(values) * 0.9) - 1]
        print(f"{name}, {len(values)}, {statistics.median(values)/1e6:.3f}, {p90/1e6:.3f}")
    total = sum(map(sum, spans.values()))
    if total:
        print("interval, samples, median ms, share of measured intervals (including stalls)")
        for name, values in sorted(spans.items(), key=lambda pair: -sum(pair[1])):
            print(f"{name}, {len(values)}, {statistics.median(values)/1e6:.3f}, "
                  f"{sum(values)/total:.2%}")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window-ns", type=int, nargs=2, metavar=("BEGIN", "END"),
                        help="only complete GPU spans in this CLOCK_MONOTONIC interval")
    parser.add_argument("--target", help="only buffers containing this pass, e.g. R3840x2160")
    parser.add_argument("log", nargs="?", type=argparse.FileType("r", errors="replace"),
                        default=sys.stdin)
    args = parser.parse_args()
    if args.window_ns and not 0 <= args.window_ns[0] < args.window_ns[1]:
        parser.error("expected 0 <= BEGIN < END")
    sys.exit(0 if report(args.log, args.target, args.window_ns) else 1)
