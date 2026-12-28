#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit the first two submissions of three-command S12 cycles, offline.

A candidate is an upper bound. The capture lacks actual vertices, per-word
PartSynced state, and the result of trying the order locks at recording time.
Durations cover whole render encoders and are not estimates of savings.
"""
import argparse
from bisect import bisect_right
from collections import defaultdict
import csv
from pathlib import Path
import sys

from geometry_inputs import attach
from pass_rects import capture, frame_groups, group, render_rows
from vertex_rejections import records


def bounded_tail(row):
    draws = row["draws"]
    full = row["reach"]
    if not draws or draws[0][1:] != (4103, full):
        return False
    for _, op, box in draws[1:]:
        if op not in (4103, 4104) or not box or box == full:
            return False
        x, y, w, h = box
        if not w or not h or x + w > full[2] or y + h > full[3]:
            return False
    return True


def prefix_reason(row, access, lookup, renders, tables):
    """Require positive, same-command records. Event 27 is not GPU completion."""
    starts, commits, uses, binds = tables
    first = [starts[r["tag"]][0] for r in renders if r["chunk"] == 0]
    if not first or len({e.tid for e in first}) != 1 or not row["chunk"]:
        return "unknown-owner"
    if lookup.tid != first[0].tid:
        return "helper"
    before = [r for r in renders if r["chunk"] < row["chunk"]]
    if {r["chunk"] for r in before} != set(range(row["chunk"])):
        return "missing-chunk"
    parts = {r["part"] for r in before}
    if row["part"] in parts or len(parts) != row["chunk"]:
        return "folded"
    # The scissor trace for this draw can be later than the index lookup.
    # Count an earlier render in this same chunk as a stronger upper bound.
    deadline = min([lookup.time] + [starts[r["tag"]][0].time for r in renders
                                    if r["chunk"] == row["chunk"]])
    covered = False
    offset = access["block_offset"] + access["byte"]
    length = access["width"] * access["indices"]
    if not length or not access["copy"] or access["byte"] + length > access["length"]:
        return "unknown-input"
    for part in sorted(parts):
        hits = commits.get(part, ())
        if len(hits) != 1 or hits[0].v[1] != row["cb"]:
            return "unknown-commit"
        if hits[0].time >= deadline:
            return "prefix-pending"
        for use in uses.get(part, ()):
            if use.v[2] != access["copy"]:
                continue
            if use.v[7] or use.v[8]:
                return "writer-or-alias"
            for bind in binds.get(use.v[1], ()):
                if bind.v[1] == access["copy"] and bind.v[7] <= offset and (
                        offset + length <= bind.v[7] + bind.v[8]):
                    covered = True
    if not covered:
        return "unknown-range"
    return "prefix-candidate" if bounded_tail(row) else "other-draw"


def last_commit(posts, commits):
    """Join every physical part by ticket and logical command, never by time alone."""
    parts = {e.v[0] for e in posts}
    if (not parts or len(parts) != len(posts) or len(commits) != len(parts)
            or parts != {e.v[0] for e in commits}
            or len({e.v[1] for e in [*posts, *commits]}) != 1
            or any(not 0 < e.v[2] <= e.time for e in commits)):
        return None
    return max(e.v[2] for e in commits), max(e.time for e in commits)


def tail_clocks(posts, copies, commits, render_times):
    """Keep the final ticket intact or decline the attribution."""
    span = last_commit(posts, commits)
    if not span:
        return None
    final = max(commits, key=lambda e: e.time)
    if (final.v[2], final.time) != span:
        return None
    post, = (e for e in posts if e.v[0] == final.v[0])
    matches = copies.get(final.v[0], ())
    if len(matches) != 1 or matches[0].v[1] != final.v[1]:
        return None
    copy, = matches
    if not 0 < post.time <= copy.v[2] <= copy.time <= span[0]:
        return None
    return sorted(render_times), post.time, copy.v[2], copy.time, *span


def submission_audit(g, rows):
    """Include partial preloads to avoid selecting on the result of the check."""
    starts, stops, clocks = defaultdict(list), defaultdict(list), {}
    renders, copies = group(g[50]), group(g[26])
    first = defaultdict(list)
    for e in g[20]:
        starts[e.v[1]].append(e)
    for e in g[27]:
        stops[e.v[1]].append(e)
    for r in rows:
        if r.get("command") == 1:
            key = r["queue"], r["frame_first"]
            first[key].append(r)
    for key, batch in first.items():
        cb, = {r["cb"] for r in batch}
        times = [renders[r["tag"]][0].time for r in batch]
        clocks[key] = tail_clocks(starts[cb], copies, stops[cb], times)
    times = group(g[65])
    paired = [r for r in rows if r.get("command") == 2 and r.get("wait_ms")
              and clocks.get((r["queue"], r["frame_first"]))]
    for a in attach(g[65], records(g, paired)):
        if a["role"] != "index" or a["draw"] != 1:
            continue
        lookup, = [e for e in times[a["tag"]] if e.v[1:3] == (1, 0)]
        order, post, copy_start, copy_end, start, end = clocks[a["queue"], a["first"]]
        yield dict(queue=a["queue"], first=a["first"], seq=a["seq"], index=a["index"],
                   tag=a["tag"], decision=a["decision"], full_preload=a["full_preload"],
                   later_render_records=len(order) - bisect_right(order, lookup.time),
                   until_host_commit_ns=post - lookup.time,
                   until_copy_ns=copy_start - lookup.time, until_copy_done_ns=copy_end - lookup.time,
                   until_last_enter_ns=start - lookup.time, until_last_return_ns=end - lookup.time)


def audit(g, rows):
    commands, by_tag, groups = defaultdict(list), defaultdict(list), defaultdict(set)
    for r in rows:
        if r.get("present_key") and r.get("wait_ms") and r["command"] in (1, 2):
            groups[r["queue"], r["frame_first"]].add(r["command"])
            commands[r["cb"]].append(r)
    selected = [r for batch in commands.values() for r in batch
                if groups[r["queue"], r["frame_first"]] == {1, 2}]
    for a in attach(g[65], records(g, selected)):
        if a["role"] == "index":
            by_tag[a["tag"]].append(a)
    tables = tuple(group(g[k]) for k in (50, 27, 22, 23))
    reject, hint, lookups = (group(g[k]) for k in (63, 64, 65))
    for row in selected:
        if not row["is_display"] or not row["full_preload"]:
            continue
        tag = row["tag"]
        idx = by_tag[tag]
        stops = reject.get(tag, ())
        if tag in hint:
            reason = "hint-recorded"
        elif len(idx) == 1 and idx[0]["draw"] == 1 and idx[0]["decision"] == "later-chunk":
            event, = [e for e in lookups[tag] if e.v[2] == 0]
            reason = prefix_reason(row, idx[0], event, commands[row["cb"]], tables)
        elif (len(idx) == 1 and idx[0]["success"] and bounded_tail(row)
              and len(stops) == 1 and stops[0].v[1] == 4104
              and 0 < stops[0].v[2] < len(row["draws"])
              and row["draws"][stops[0].v[2]][1] == 4104):
            reason = "instances-candidate"
        elif idx and idx[-1]["decision"] != "accepted":
            reason = idx[-1]["decision"]
        else:
            reason = "other-draw"
        yield dict(queue=row["queue"], first=row["frame_first"], command=row["command"],
                   seq=row["seq"], index=row["index"], tag=tag, reason=reason,
                   gpu_ns=row["gpu_ns"], part_inside_wait=row["part_inside_wait"],
                   instances=sum(op == 4104 for _, op, _ in row["draws"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--timing", action="store_true",
                        help="compare first index lookups to first submission commits")
    args = parser.parse_args()
    path = args.capture
    events = capture(path)
    errors = []
    passes = list(render_rows(events, frame_groups(path, events), errors))
    if errors:
        print("Excluded commands", errors, file=sys.stderr)
    analyze = submission_audit if args.timing else audit
    data = list(analyze(events, passes))
    if not data:
        sys.exit("No matching display passes from paired commands")
    writer = csv.DictWriter(sys.stdout, list(data[0]))
    writer.writeheader()
    writer.writerows(data)
