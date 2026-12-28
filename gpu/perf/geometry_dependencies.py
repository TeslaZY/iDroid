#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Separate early read evidence in the S12 synthetic host fixture from old device coverage."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from owner_pipeline import evidence, pairs
from pass_rects import capture, frame_groups, group, one, render_rows
from preload_audit import submission_audit


def old_coverage(g, rows):
    """Do not infer a pre-execution write set from a use list captured at commit."""
    prior = [c for c in submission_audit(g, rows) if c["decision"] == "predecessor"]
    cycles = {(c["queue"], c["first"]) for c in prior}
    surfaces = {e.v[:2] for e in g[40] if e.v[7] & 1}
    images = {e.v[0] for e in g[19] if e.v[2]}
    bindings = {e.v[0] for e in g[9]}
    output = Counter(cycles=len(cycles), refusals=len(prior))
    by_key = defaultdict(list)
    for r in rows:
        by_key[r["queue"], r["seq"]].append(r)
    for queue, first in cycles:
        for j in (0, 1):
            key = queue, first+j
            records = by_key[key]
            cb, = {r["cb"] for r in records}
            prefix = f"cb{j+1}_"
            output[prefix+"surface_write"] += int(key in surfaces)
            output[prefix+"io_target"] += int(cb in images)
            output[prefix+"large_binding"] += int(cb in bindings)
            output[prefix+"discard"] += int(any(r["load"] == 0 for r in records))
            output[prefix+"instances"] += int(any(d[1] == 4104 for r in records for d in r["draws"]))
    return output


def at_commit(g, checks):
    """Retrospective use only. An absent binding is not a pre-decode proof."""
    headers = {e.v[1:3]: e.v[0] for e in g[49]}
    inputs = group(g[65])
    uses = group(g[22])
    by_cb = defaultdict(list)
    for part in g[26]:
        by_cb[part.v[1]].append(part)
    result = Counter()
    for check in checks:
        if check["decision"] != "predecessor":
            continue
        first = headers[check["queue"], check["first"]]
        index, = (e for e in inputs[check["tag"]] if e.v[1:3] == (1, 0))
        if not index.v[9] or not by_cb[first]:
            result["unknown"] += 1
            continue
        prior = by_cb[first]
        copies = [e for part in prior for e in uses[part.v[0]] if e.v[2] == index.v[9]]
        result["matched"] += 1
        result["same_copy"] += int(bool(copies))
        result["same_copy_write"] += int(any(e.v[7] for e in copies))
        result["unbound_write"] += int(any(e.v[5] for e in prior))
    return result


def negative_results(g, candidates):
    """Read the exercised input role from actual rejection records, not a case name."""
    tab = {k: group(g[k]) for k in (50, 55, 62, 64, 65, 66, 67)}
    for link in g[53]:
        tag, cb = link.v[:2]
        if cb not in candidates or one(tab[50], tag).v[1:3] != (0, 5):
            continue
        retired = one(tab[55], tag)
        end = one(tab[62], tag)
        if not retired.v[10] or retired.v[9] or retired.v[3] != 1:
            raise ValueError("invalid render retirement")
        denied = [(e.v[2], e.v[7]) for e in tab[65].get(tag, ()) if e.v[7]]
        reduced = bool(tab[64].get(tag))
        if reduced != (0 < retired.v[4] < 3408*2272):
            raise ValueError("hint and pixels disagree")
        if denied and (end.v[3] or reduced or retired.v[4] != 3408*2272):
            raise ValueError("unsafe reduction despite input refusal")
        yield cb, reduced, denied


def proof_times(g, controls):
    """Return only proofs tied to a complete pass and the preceding command in this fixture."""
    tab = {k: group(g[k]) for k in (50, 62, 64, 65, 66, 67)}
    starts, finishes, targets = defaultdict(list), defaultdict(list), defaultdict(list)
    for e in g[20]:
        starts[e.v[1]].append(e)
    for e in g[27]:
        finishes[e.v[1]].append(e)
    for e in g[53]:
        tag, cb = e.v[:2]
        if one(tab[50], tag).v[1:3] == (0, 5):
            targets[cb].append(tag)
    measures = evidence(g, controls)
    for test, (pixels, elapsed, merged) in zip(controls, measures):
        tag, = targets[test.cb]
        if not tab[67].get(tag):
            continue
        # The fixture issues an actual predecessor immediately before this CB.
        cb = test.cb - 1
        predecessor = one(tab[66], cb)
        read = one(tab[67], tag)
        done = one(tab[62], tag)
        if (predecessor.v[1] != 2 or predecessor.time > read.time or read.time > done.time
                or read.v[1] != 1 or done.v[1] != read.v[1]):
            raise ValueError("unmatched proof or wrong operation order")
        used = tab[65][tag]
        if any(e.v[1] != 1 or not read.time <= e.time <= done.time for e in used):
            raise ValueError("input outside proof")
        if (not done.v[3] or not tab[64].get(tag) or any(e.v[7] for e in used)):
            continue
        if len(used) != 3 or {e.v[2] for e in used} != {0, 2, 3}:
            raise ValueError("expected index, position and parameter evidence")
        if any(not e.v[9] or e.v[4] + e.v[5] > e.v[11] for e in used):
            raise ValueError("invalid input copy")
        if len(starts[cb]) != 1 or len(finishes[cb]) != 1:
            raise ValueError("fixture expects one physical predecessor")
        post, end = starts[cb][0], finishes[cb][0]
        if post.v[0] != end.v[0] or not post.time <= end.v[2] <= end.time:
            raise ValueError("incomplete predecessor")
        yield dict(cb=test.cb, before_enter_ns=end.v[2]-done.time,
                   before_return_ns=end.time-done.time, pixels=pixels, gpu_ns=elapsed,
                   shared_part=merged)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--old", action="store_true")
    args = parser.parse_args()
    if args.old:
        g = capture(args.path)
        excluded = []
        rows = list(render_rows(g, frame_groups(args.path, g), excluded))
        print("excluded", excluded)
        print(old_coverage(g, rows))
        print("retrospective only", at_commit(g, submission_audit(g, rows)))
    else:
        for n in (12, 32):
            base = args.path / f"proof{n}"
            controls = [b for _, b in pairs(base.with_suffix(".log").read_text().splitlines())]
            seen = list(proof_times(capture(base.with_suffix(".bin")), controls))
            lead = [r["before_enter_ns"] for r in seen]
            print(n, "verified", len(seen), "of", len(controls),
                  "before previous runtime entry", sum(i > 0 for i in lead),
                  "median lead in ns", median(lead) if lead else None)
