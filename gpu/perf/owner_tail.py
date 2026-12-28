#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the worker schedule around the last observed owner render, offline.

The last render is not necessarily the last encoder. Scheduler edges do not
identify a condition variable. The absence of a later helper event never
proves that the helper finished.
"""
import argparse
import csv
from pathlib import Path
import sys

from late_geometry import analyze
from pass_rects import capture, frame_groups, group, one, render_rows
from stall_windows import trace_data


def episode(edges, owner, begin, end):
    """Return the last unambiguous sleep, wake and reschedule in this interval."""
    if not owner or end <= begin:
        raise ValueError("bad host interval")
    # Work backwards from the last switch onto this worker. An earlier
    # wake can race the switch out and must not be assigned to this sleep.
    resume = wake = None
    for stamp, waking, source, dest, _, state, _ in reversed(edges):
        if not begin < stamp < end:
            continue
        if not waking and dest == owner:
            if resume is not None:
                return None
            resume = stamp
        elif waking and dest == owner and resume is not None:
            if wake or stamp >= resume:
                return None
            wake = stamp, source
        elif not waking and source == owner:
            if state & 3 and wake and stamp < wake[0]:
                return stamp, *wake, resume
            return None
    return None


def previous_end(events, by_cb, cb):
    entries = [one(events, ticket) for ticket in by_cb[cb]]
    if not entries or any(e.v[1] != cb for e in entries):
        raise ValueError("missing or wrong command")
    return max(entries, key=lambda e: e.time)


def owner_tails(g, records, ordered_events):
    table = {k: group(g[k]) for k in (20, 27, 53, 57, 59, 65)}
    by_cb, commands, chunks = {}, {}, {}
    for e in g[20]:
        by_cb.setdefault(e.v[1], set()).add(e.v[0])
    for row in records:
        commands[row["queue"], row["seq"]] = row["cb"]
        chunks.setdefault(row["cb"], {}).setdefault(row["chunk"], []).append(row)
    for d in analyze(g, records):
        if (d["chunk"] or not d["last_render"] or not d["bounded_shape"]
                or d["decision"] != "predecessor" or not d["full"]):
            continue
        tag = d["tag"]
        _, cb, part = one(table[53], tag).v[:3]
        groups = chunks[cb]
        if set(groups) != {0, 1} or len(by_cb[cb]) != 2:
            continue
        owner, helper = groups[0], groups[1]
        if {r["part"] for r in owner} != {part} or any(r["part"] == part for r in helper):
            raise ValueError("merged or inconsistent parts")
        first = commands[d["queue"], d["first"]]
        prior = previous_end(table[27], by_cb, first)
        lookup, = (e for e in table[65][tag] if e.v[1:3] == (1, 0))
        load = one(table[57], tag)
        submit = one(table[20], part)
        if (not lookup.tid == load.tid == submit.tid or prior.time + d["lookup_ns"] != lookup.time
                or not lookup.time < load.time < submit.time):
            raise ValueError("wrong owner or time base")
        starts = [one(table[53], r["tag"]) for r in helper]
        if len({e.tid for e in starts}) != 1 or starts[0].tid == lookup.tid:
            raise ValueError("no distinct helper")
        last = max(e.time for r in helper for k in (53, 57, 59)
                   for e in table[k].get(r["tag"], ()))
        block = episode(ordered_events, lookup.tid, load.time, submit.time)
        row = dict(queue=d["queue"], first=d["first"], seq=d["seq"], index=d["index"],
                   owner_renders=len(owner), helper_renders=len(helper),
                   later_helper_ns=last - lookup.time, lookup_to_load_ns=load.time - lookup.time,
                   lookup_to_return_ns=prior.time - lookup.time, render_gpu_ns=d["gpu_ns"],
                   sleep_ns=None, wake_source_matches=None, after_return_ns=None,
                   running_to_submit_ns=None)
        if block:
            stop, wake, source, resume = block
            row.update(sleep_ns=wake - stop, wake_source_matches=source == prior.tid,
                       after_return_ns=wake - prior.time, running_to_submit_ns=submit.time - resume)
        yield row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    path = parser.parse_args().capture
    events = capture(path)
    excluded = []
    passes = list(render_rows(events, frame_groups(path, events), excluded))
    if excluded:
        print("Excluded commands", excluded, file=sys.stderr)
    _, _, edges, offset = trace_data(path / "run.pf", int((path / "uid").read_text()), 0, 1)
    # Unlike guest times, host event times already use CLOCK_MONOTONIC.
    timeline = sorted((t - offset, *rest) for t, *rest in edges)
    result = list(owner_tails(events, passes, timeline))
    if not result:
        sys.exit("No complete two-part owner tails")
    writer = csv.DictWriter(sys.stdout, list(result[0]))
    writer.writeheader()
    writer.writerows(result)
