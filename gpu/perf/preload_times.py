#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Summarize full-surface stage_preload probes in X-tagged M2V_TRACE_PASSES logs."""

import argparse
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from pass_times import HEADER

SPAN = re.compile(r" (\S+?)@(\d+)=(\d+|\?)(?=\s|$)")
EXTRA = re.compile(r" X(\d+):([PT][12])((?:,\d+)+)(?=\s|$)")


def collect(lines, isolated=False, full_count=None):
    """Keep original span indices. P2 in the isolated run adds work, never pool it with P1."""
    if full_count is not None and full_count < 1:
        raise ValueError("full_count must be positive")
    groups = defaultdict(list)
    dropped = Counter()
    for line in lines:
        match = HEADER.search(line)
        if not match:
            continue
        start, duration, truncated, _, _, scheduled, _ = match.groups()
        if truncated == "true" or "?" in (start, duration):
            dropped["incomplete_buffers"] += 1
            continue
        extra = defaultdict(list)
        for index, tag, values in EXTRA.findall(line):
            extra[int(index)].append((tag, list(map(int, values[1:].split(",")))))
        total = 0
        count = 0
        spans = defaultdict(list)
        incomplete = False
        for index, (label, interrupts, ns) in enumerate(SPAN.findall(line)):
            tag = label.rpartition("!")[2]
            if not label.startswith("R3840x2160/") or tag not in ("P0", "P1", "P2"):
                continue
            if ns == "?" or interrupts != "0":
                dropped["interrupted_or_unavailable"] += 1
                incomplete = True
                continue
            value = int(ns)
            if tag != "P0":
                if len(extra[index]) != 1 or extra[index][0][0] != tag:
                    dropped["unpaired"] += 1
                    incomplete = True
                    continue
                parts = extra[index][0][1]
                if len(parts) != (5 if tag == "P1" else 7) or abs(sum(parts) - value) > 16:
                    dropped["inconsistent"] += 1
                    incomplete = True
                    continue
                if tag == "P1":
                    names = ("setup", "pre_barrier", "snapshot", "post_barrier", "seed_draw_store")
                elif isolated:
                    names = ("setup", "pre_barrier", "snapshot", "post_barrier",
                             "seed_store_probe", "extra_barrier", "seed_draw_store")
                    spans["P2.paired_delta"].append(parts[6] - parts[4])
                else:
                    names = ("setup", "pre_barrier", "snapshot", "post_barrier",
                             "before_inline", "inline", "after_inline")
                for key, part in zip(names, parts):
                    spans[f"{tag}.{key}"].append(part)
            spans[f"{tag}.total"].append(value)
            count += 1
            total += value
        if full_count is not None and (incomplete or count != full_count):
            dropped["outside_cohort"] += 1
            continue
        if count:
            for key, values in spans.items():
                groups[key].extend(values)
            groups["buffer.ns"].append(int(duration))
            groups["buffer.full_ns"].append(total)
            groups["buffer.full_count"].append(count)
            groups["buffer.schedule_to_start"].append(int(start) - int(scheduled))
    return groups, dropped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated-seed", action="store_true",
                        help="P2 measures an extra seed-only pass, not inline timestamps")
    parser.add_argument("--full-count", type=int,
                        help="require exactly this many tagged full draws and no invalid full probes per buffer")
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    if args.full_count is not None and args.full_count < 1:
        parser.error("--full-count must be positive")
    for path in args.logs:
        with path.open(errors="replace") as stream:
            groups, dropped = collect(stream, args.isolated_seed, args.full_count)
        if not groups:
            parser.error(f"{path.name}: no complete 4K preload probes")
        print(path.name, "skipped", dict(dropped))
        for name, values in sorted(groups.items()):
            divisor, unit = (1, "count") if name.endswith("_count") else (1000, "us")
            print(f"{name} n={len(values)} median={statistics.median(values)/divisor:.3f} {unit}"
                  f" mean={statistics.mean(values)/divisor:.3f} {unit} negative={sum(v < 0 for v in values)}")
        if not args.isolated_seed and sum(groups["buffer.ns"]):
            print(f"full spans in sampled buffers: {sum(groups['buffer.full_ns'])/sum(groups['buffer.ns']):.2%}")


if __name__ == "__main__":
    main()
