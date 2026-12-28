#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare S12 cached surface writes and mapped-heap trials on the host.

The fixture uses allocations with known, independent owners. Neither a
different virtual address nor a guest object number proves disjointness.
No device access. Times marked DOWN include the artificial verification
download, which is not an Android present.
"""
import argparse
from collections import Counter
from pathlib import Path
from statistics import mean, median

from geometry_dependencies import proof_times
from owner_pipeline import pairs, report, p95
from pass_rects import capture, frame_groups, group, one, render_rows
from preload_audit import submission_audit


def observed(g, rows):
    """Count replayable facts only; old traces cannot certify an actual mapping."""
    refusals = [r for r in submission_audit(g, rows) if r["decision"] == "predecessor"]
    keys = {(r["queue"], r["first"]) for r in refusals}
    commands, surface = {}, {}
    for e in g[49]:
        key = e.v[1:3]
        if key in commands:
            raise ValueError("duplicate command")
        commands[key] = e.v[0]
    for e in g[40]:
        surface.setdefault(e.v[:2], []).append(e)
    targets, readers = group(g[19]), group(g[9])
    summary = Counter(cycles=len(keys), refusals=len(refusals))
    for q, seq in keys:
        both = [surface.get((q, s), ()) for s in (seq, seq+1)]
        if any(len(b) != 1 for b in both):
            continue
        a, b = (events[0] for events in both)
        if a.v[2] != b.v[2] or not (a.v[7] & b.v[7] & 1):
            continue
        summary["same_written_block"] += 1
        summary["same_cpu_generation"] += a.v[3] == b.v[3]
        summary["no_fill_recorded"] += a.v[9] == b.v[9] == 0
        summary["second_pending_or_deferring"] += bool(b.v[8] & 16)
        cb = commands[q, seq+1]
        ids = {e.v[2] for e in targets[cb] if e.v[2]}
        bindings = readers[cb]
        if len(ids) == 1 and bindings and all(e.v[7] in ids for e in bindings):
            summary["reads_output_surface"] += 1
            summary["matching_bindings"] += len(bindings)
    return summary


def downloads(lines, matched):
    marks = {}
    for line in lines:
        if "DOWN " in line:
            cb, ns = map(int, line.split("DOWN ", 1)[1].split())
            if cb in marks:
                raise ValueError("duplicate writeback")
            marks[cb] = ns
    result = []
    for pair in matched:
        if any(t.cb not in marks or marks[t.cb] < t.completed for t in pair):
            raise ValueError("missing or premature writeback")
        result.append(tuple(marks[t.cb] for t in pair))
    return result


def early_proofs(g, trials):
    """Join the mapping guard and the actual input words to prior commit times."""
    table = {k: group(g[k]) for k in (49, 50, 65, 68)}
    writes = {}
    for e in g[40]:
        writes.setdefault(e.v[:2], []).append(e)
    owners = {}
    for e in g[53]:
        tag, cb, _ = e.v[:3]
        if one(table[50], tag).v[1:3] == (0, 5):
            if cb in owners:
                raise ValueError("duplicate tail")
            owners[cb] = tag
    for row in proof_times(g, trials):
        cb = row["cb"]
        blocks = []
        for job in (cb-1, cb):
            event = one(table[68], job)
            if event.v[1:8] != (1, 1, 0, 0, 0, 0, 0):
                raise ValueError("cache or order gate failed")
            key = one(table[49], job).v[1:3]
            use = one(writes, key)
            if not use.v[7] & 1:
                raise ValueError("not a cache writer")
            blocks.append((use.v[2], use.v[3]))
        if blocks[0] != blocks[1]:
            raise ValueError("changed surface or generation")
        words = table[65][owners[cb]]
        # Fixture identity only. No interpretation of an unrecorded word.
        if (len({e.v[9] for e in words}) != 1 or
                any(e.v[10] != 65536 or not e.v[8] & 16 or e.v[11] != 262144 for e in words)):
            raise ValueError("unexpected heap placement")
        yield row


def audit(paths, level):
    samples, writeback, proofs = [], [], []
    for base in paths:
        for run in range(4):
            lines = (base / f"run{run}_{level}.log").read_text().splitlines()
            tests = pairs(lines)
            if len(tests) != 54:
                raise ValueError("incomplete paired run")
            samples.extend(tests)
            writeback.extend(downloads(lines, tests))
        if level != 1:
            trace = base / f"proof{level}"
            lines = trace.with_suffix(".log").read_text().splitlines()
            controls = pairs(lines)
            if len(controls) != 36:
                raise ValueError("incomplete annotated run")
            downloads(lines, controls)
            proofs.extend(early_proofs(capture(trace.with_suffix(".bin")), [b for a, b in controls]))
    performance, delta = report(samples)
    for summary, trials, times in zip(performance, zip(*samples), zip(*writeback)):
        summary.update(mean_wait_us=mean(t.blocked for t in trials)/1e3,
                       download_ms=median(times)/1e6, download_p95_ms=p95(times)/1e6)
    print(level, performance, delta)
    if proofs:
        print("confirmed", len(proofs), "before runtime entry",
              sum(r["before_enter_ns"] > 0 for r in proofs), "median lead us",
              median(r["before_enter_ns"] for r in proofs)/1e3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--old", action="store_true")
    args = parser.parse_args()
    if args.old:
        for path in args.folders:
            g = capture(path)
            excluded = []
            rows = list(render_rows(g, frame_groups(path, g), excluded))
            print(path.name, observed(g, rows), "excluded", excluded)
    else:
        for level in (1, 12, 32):
            audit(args.folders, level)
