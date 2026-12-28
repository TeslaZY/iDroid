#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Where does a geometry decision sit relative to the previous runtime commit?

All timestamps are host nanoseconds. A positive delta is not permission to read.
The actual turn release is *not* in the capture. No device access.
"""
import argparse
from collections import defaultdict
import csv
from pathlib import Path
import sys

from pass_rects import capture, frame_groups, group, one, render_rows
from preload_audit import bounded_tail, last_commit, submission_audit


def milestones(lookup, stages, previous, post):
    """The aligned render begin follows stage_preload. It is already too late."""
    chain = [lookup] + list(stages)
    if [e.kind for e in chain] != [65, 50, 53, 54, 59, 57]:
        raise ValueError("incomplete pass")
    if len({(e.v[0], e.tid) for e in chain}) != 1 or lookup.v[1:3] != (1, 0):
        raise ValueError("cross-pass or wrong index")
    stamps = [e.time for e in chain] + [post]
    if previous <= 0 or stamps[0] <= 0 or stamps != sorted(stamps):
        raise ValueError("misordered pass")
    labels = ["lookup", "wire", "encoder", "prepared", "begin", "preload", "commit"]
    return {name + "_ns": t - previous for name, t in zip(labels, stamps)}


def timeline(header, posts, commits, retired):
    """Stress model: translate the entire observed recording, including old waits.

    No GPU start or previous return is known to the scheduler in advance.
    The shift to first host commit is a what-if, not an observed stall.
    """
    span = last_commit(posts, commits)
    if not span or header.kind != 49 or header.v[0] != posts[0].v[1]:
        raise ValueError("missing command boundary")
    expected = {e.v[0] for e in posts}
    if (len(retired) != len(expected) or {e.v[0] for e in retired} != expected
            or any(e.v[1] != header.v[0] or not 0 < e.v[4] < e.v[5] for e in retired)):
        raise ValueError("unmatched GPU parts")
    by_ticket = {e.v[0]: e for e in posts}
    if any(not 0 < header.time <= by_ticket[e.v[0]].time <= e.v[2] for e in commits):
        raise ValueError("invalid recording interval")
    lead = min(e.v[4] for e in retired) - span[1]
    shift = min(e.time for e in posts) - header.time
    return dict(lead_ns=lead, shift_ns=shift, margin_ns=lead - shift)


def analyze(g, rows):
    by_tag = {r["tag"]: r for r in rows}
    if len(by_tag) != len(rows):
        raise ValueError("duplicate pass")
    table = {k: group(g[k]) for k in (20, 49, 50, 53, 54, 57, 59, 65)}
    parts = {k: defaultdict(list) for k in (20, 21, 27)}
    for k, batches in parts.items():
        for e in g[k]:
            batches[e.v[1]].append(e)
    last = {}
    for r in rows:
        key = r["cb"], r["chunk"]
        last[key] = max(last.get(key, -1), r["ordinal"])
    clocks = {}
    for check in submission_audit(g, rows):
        tag = check["tag"]
        r = by_tag[tag]
        cb = r["cb"]
        if not r["preloads"]:
            continue
        if cb not in clocks:
            header = one(table[49], cb)
            if header.v[1:3] != (r["queue"], r["seq"]):
                raise ValueError("wrong queue or sequence")
            clocks[cb] = timeline(header, parts[20][cb], parts[27][cb], parts[21][cb])
        lookup, = (e for e in table[65][tag] if e.v[1:3] == (1, 0))
        prev = lookup.time + check["until_last_return_ns"]
        stages = [one(table[k], tag) for k in (50, 53, 54)]
        stages += [table[k][tag][0] for k in (59, 57)]
        post = one(table[20], r["part"])
        if post.v[1] != cb or stages[1].v[1:3] != (cb, r["part"]):
            raise ValueError("wrong physical part")
        delta = milestones(lookup, stages, prev, post.time)
        # A last *render* does not exclude a following compute/blit, event
        # or message. Never use this column as a runtime safety predicate.
        yield dict(queue=r["queue"], first=r["frame_first"], seq=r["seq"], index=r["index"],
                   tag=tag, chunk=r["chunk"], decision=check["decision"],
                   bounded_shape=bounded_tail(r), last_render=r["ordinal"] == last[cb, r["chunk"]],
                   full=r["full_preload"], gpu_ns=r["gpu_ns"], pixels=r["pixels"],
                   inside_wait=r["part_inside_wait"], hz=r.get("first_two_hz"),
                   **delta, **clocks[cb])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    path = parser.parse_args().capture
    events = capture(path)
    excluded = []
    passes = list(render_rows(events, frame_groups(path, events), excluded))
    if excluded:
        print("Excluded commands", excluded, file=sys.stderr)
    result = list(analyze(events, passes))
    if not result:
        sys.exit("No paired preloads with index timing")
    writer = csv.DictWriter(sys.stdout, list(result[0]))
    writer.writeheader()
    writer.writerows(result)
