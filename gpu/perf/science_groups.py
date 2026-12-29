#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit S12 scientific calculator passes and completion-chain overlap offline.

Recognize a repeated shape only within complete, adjacent command buffers
on the presented writer's queue. Never group passes across frames by size.
The shape classifies work; it does not prove equivalent inputs or outputs.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from pass_rects import capture, present_edges, render_rows
from stall_windows import MS, replay, scheduler, threads, trace_data


def chains(rows):
    # These dimensions belong to this saved HiDPI experiment only.
    screen = (0, 0, 3408, 2272)
    expected = [(156, 128), (156, 128), (138, 94), (156, 128)]
    hits = []
    for i, row in enumerate(rows):
        if i < 4 or row["reach"] != screen or row["load"] != 1 or row["store"] != 1:
            continue
        if [r["reach"][2:] for r in rows[i-4:i]] != expected:
            continue
        draws = row["draws"]
        if ([op for _, op, _ in draws] != [4103] * 3 or draws[0][2] != screen
                or len(row["preloads"]) != 1 or row["interrupts"] or row["samples"] != 1):
            continue
        hits.append(i)
    if len(hits) != 4 or len({rows[i]["target"] for i in hits}) != 1:
        return []
    if [rows[i]["draws"][-1][2][2:] for i in hits] != [(138, 94), (136, 92)] * 2:
        return []
    return hits


def stable_frequency(events, start, stop):
    # The frequency sample preceding the earliest GPU segment must be known.
    prior = None
    for t, value in events:
        if t > stop:
            break
        if t <= start:
            prior = value
        elif value != prior:
            return None
    return prior


def inspect(path):
    raw = capture(path)
    rows = defaultdict(list)
    rejected = []
    for row in render_rows(raw, errors=rejected):
        rows[row["queue"], row["seq"]].append(row)
    uid = int((path / "uid").read_text())
    actors = threads(path / "threads", uid)
    _, hz, events, offset = trace_data(path / "run.pf", uid, 0, 1)
    start, end, _ = replay((path / "local.input").read_text().splitlines())
    _, waits, *_ = scheduler(events, offset, actors, start, end, 4 * MS)
    edges = present_edges(raw)
    presented = {e.v[0] for e in raw[36]}
    skipped = Counter()
    result = []
    for (previous_q, prev), (q, last) in zip(sorted(edges), sorted(edges)[1:]):
        if previous_q != q or last - prev != 3 or edges[q, last]["present_key"] not in presented:
            skipped["writer"] += 1
            continue
        first, second, third = [rows[q, s] for s in range(prev+1, last+1)]
        indexes = chains(second)
        if not indexes or not first or not third:
            skipped["structure"] += 1
            continue
        page = second[indexes[0]]["target"]
        if any(not any(e["target"] == page for e in part) for part in (first, third)):
            skipped["page"] += 1
            continue
        left = min(r["part_gpu_start"] for r in second)
        right = max(r["part_gpu_end"] for r in second)
        tail = min(r["part_gpu_start"] for r in third)
        if not start <= left < right <= tail <= end:
            skipped["interval"] += 1
            continue
        inside = [(x, y) for x, y, _ in waits if x <= left and right <= y < tail]
        writes = [second[i] for i in indexes]
        small = [r for i in indexes for r in second[i-4:i]]
        if any(e["gpu_ns"] is None for e in writes + small):
            skipped["untimed"] += 1
            continue
        full = [e["gpu_ns"]/MS for e in writes if e["full_preload"]]
        local = [e["gpu_ns"]/MS for e in writes if not e["full_preload"]]
        result.append(dict(second=last-1, matched=len(inside) == 1,
                           small=sum(e["gpu_ns"] for e in small)/MS,
                           screen=sum(full+local), span=(right-left)/MS,
                           full=full, local=local, hz=stable_frequency(hz, left, right)))
    print(path.name, "rejected commands", len(rejected), "excluded intervals", dict(skipped))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, nargs="+")
    data = [s for p in parser.parse_args().captures for s in inspect(p)]
    matched = [r for r in data if r["matched"]]
    print("cycles", len(data), "enclosed by completion chain", len(matched))
    if not matched:
        raise ValueError("no complete wait")
    for key in ("span", "small", "screen"):
        print(key, "ms per matched cycle", round(mean(x[key] for x in matched), 4))
    # One observation per cycle, even when two pairs are available.
    for hz in sorted({r["hz"] for r in matched if r["hz"]}):
        pairs = [t for t in matched if t["hz"] == hz and t["full"] and t["local"]]
        if pairs:
            print(hz, "Hz", len(pairs), "paired cycles, mean full/local pass ms",
                  *(round(mean(mean(t[k]) for t in pairs), 4) for k in ("full", "local")))


if __name__ == "__main__":
    main()
