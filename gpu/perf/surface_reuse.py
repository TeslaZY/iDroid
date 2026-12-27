#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Follow intermediate GPU writes without treating a missing present as dead code.

Retain the cohort from submit_room.align. Only the subsequent read may use
the clamped endpoint from Parts::merged. Do not export raw GPU handles.
"""

import argparse
from bisect import bisect_left
from collections import Counter
import csv
from pathlib import Path
import re
from statistics import median
import sys

import submit_room as room
import swap_pressure as swap
from swap_pressure import require


def host(text, queue, writers):
    notifications, checks, _ = swap.read_host(text)
    inputs = re.findall(r"PGATE input id=(\d+) sid=(\d+) ", text)
    surfaces = {int(i): int(s) for i, s in inputs}
    pushes = re.findall(rf"PGATE push id=(\d+) t=\d+ depth=\d+ raw=\[\({queue}, (\d+)\)\]", text)
    by_id = {int(i): int(seq) for i, seq in pushes}
    require(
        len(inputs) == len(surfaces) == len(pushes) == len(by_id) == len(writers)
        and set(by_id.values()) == writers,
        "need exactly one push per display writer",
    )
    frames = {}
    for (i, queued, sid), (ack, state) in notifications.items():
        require(surfaces.get(i) == sid and i in by_id, "unmatched host surface")
        seq = by_id[i]
        require(
            seq not in frames and swap.single_writer(checks[i], queue, seq) and 0 < queued <= ack,
            "ambiguous writer or clock",
        )
        frames[seq] = (sid, queued, ack, state)
    require(frames.keys() == writers, "missing host frame")
    times = [frames[k][1] for k in sorted(frames)]
    require(all(b > a for a, b in zip(times, times[1:])), "nonmonotone swap time")
    return frames


def follow_group(seq, groups, finished, parts, starts):
    """Check both edges of a clamped span and the next recorded queue start."""
    if seq in groups:
        return groups[seq]
    if seq not in finished or seq + 1 not in finished:
        return []
    first, duration = finished[seq]
    i = bisect_left(starts, first)
    if i + 2 >= len(parts) or parts[i + 2].start > finished[seq + 1][0]:
        return []
    a, b = parts[i : i + 2]
    if not (
        a.start == first < b.start < a.end < b.end <= parts[i + 2].start
        and a.commit <= b.commit
        and a.retiring <= b.retiring
        and all(p.commit <= p.scheduled <= p.start and p.end <= p.retiring for p in (a, b))
    ):
        return []
    # No tolerance. The unmerged sum exceeds the wall interval by the
    # timestamp overlap. A gap, missing part or different end must fail.
    return [a, b] if duration == b.end - first else []


def triple(tokens, size, full=True):
    """Recognize only complete LOAD -> snapshot -> seed traces, with both bindings."""
    if len(tokens) != 3:
        return None
    r, copy, seed = tokens
    dim = re.escape(size)
    target = re.fullmatch(rf"R{dim}/0#(\d+),BGRA8Unorm,Private,Load\+Store>0\+0@0=\d+", r)
    pair = re.fullmatch(rf"Snapshot(\d+x\d+)/{dim}/([^/]+)/([^/]+)/(draw|transfer)@0=\d+", copy)
    if (
        not target
        or not pair
        or pair[2] == pair[3]
        or (full and (pair[1] != size or pair[4] != "draw"))
    ):
        return None
    if not re.fullmatch(rf"SeedAndDraw{pair[1]}/{re.escape(pair[2])}@0=\d+", seed):
        return None
    return target[1], pair[2], pair[3]


def touches(token, target, image, shadow):
    return f"#{target}," in token or any(
        f"/{h}/" in token or f"/{h}@" in token for h in (image, shadow)
    )


def display_map(frames, groups):
    # This capture uses a single full-sized target per displayed writer.
    # Ambiguity may indicate other views or ID reuse. Do not guess.
    surfaces = {}
    for seq, (sid, *_) in frames.items():
        if seq in groups:
            targets = {t for part in groups[seq] for t in part.targets}
            require(len(targets) == 1, "ambiguous display attachment")
            t = targets.pop()
            require(surfaces.setdefault(t, sid) == sid, "attachment mapped to different surfaces")
    return surfaces


def chain(seq, size, frames, surfaces, groups, expanded, finished, parts, starts, operations):
    """Only link explicit attachment and snapshot references, never infer pixel survival."""
    last = groups[seq][-1]
    old = triple(operations[last.start][-3:], size)
    pos = bisect_left(starts, last.start) + 1
    result = dict(
        match="unknown",
        path="incomplete",
        steps=0,
        next_read=None,
        next_present=None,
        next_state=None,
        next_commit_before_end_ns=None,
    )
    if not old or old[0] not in surfaces:
        return result
    sid = surfaces[old[0]]
    quality = "exact"
    for nxt in range(seq + 1, max(frames) + 1):
        group = follow_group(nxt, expanded, finished, parts, starts)
        if not group:
            return result
        if nxt not in groups:
            if nxt in expanded:
                quality = "partial_header"
            elif quality == "exact":
                quality = "clamped"
        used = False
        for part in group:
            while pos < len(parts) and parts[pos].start < part.start:
                if any(touches(t, *old) for t in operations[parts[pos].start]):
                    return result
                pos += 1
            if pos >= len(parts) or parts[pos] != part:
                return result
            pos += 1
            ops = operations[part.start]
            refs = [t for t in ops if touches(t, *old)]
            if not refs:
                continue
            if result["next_read"] is None:
                if part != group[0] or triple(ops[:3], size) != old:
                    return result
                result.update(
                    match=quality, next_read=nxt, next_commit_before_end_ns=last.end - part.commit
                )
            # Require a complete triplet even for a subsequent partial copy.
            if len(refs) % 3 or any(
                triple(refs[j : j + 3], size, full=False) != old for j in range(0, len(refs), 3)
            ):
                return result
            used = True
        if used:
            result["steps"] += 1
        if nxt in frames and (used or frames[nxt][0] == sid):
            if used and frames[nxt][0] == sid:
                result.update(next_present=nxt, next_state=frames[nxt][3], path=quality)
            return result
    return result


def span_headers(text, queue):
    # If the later wall time field was interrupted, retain only a complete
    # (start,end) pair. Never substitute it for a missing feedback timestamp.
    spans = {}
    for seq, a, b in re.findall(
        rf"PGATE finished q={queue} seq=(\d+) gpu=\((\d+), (\d+)\) t=", text
    ):
        require(int(seq) not in spans, "repeated GPU interval")
        spans[int(seq)] = (int(a), int(b) - int(a))
    return spans


def analyze(text, queue, size, count, hz, offset, events):
    parts, finished, sub, writers = room.read(text, queue, offset, size)
    groups = room.align(parts, finished)
    frames = host(text, queue, writers)
    surfaces = display_map(frames, groups)
    headers = span_headers(text, queue)
    expanded = room.align(parts, headers)
    require(all(expanded.get(s) == ps for s, ps in groups.items()), "inconsistent GPU spans")
    operations = {
        int(s): tail.split()
        for s, tail in re.findall(
            r"m2v-passes start=(\d+) ns=\d+ truncated=false recording=\d+ "
            r"commit=\d+ scheduled=\d+ retiring=\d+ (.*)",
            text,
        )
    }
    require(len(operations) == len(parts), "ambiguous GPU starts")
    starts = [p.start for p in parts]
    waits, _, _ = room.audit(groups, sub, writers, events, hz)
    prior = {seq: covered / delay for seq, delay, covered, _ in waits}
    rows, controls = [], []
    heavy = {k for k, g in groups.items() if sum(p.snapshots for p in g) >= count}
    for left, right, *_ in room.cycles(groups, writers, events, hz):
        middle = [s for s in range(left + 1, right) if s in heavy]
        require(left in sub, "missing preceding callback")
        a, _, notified, result = frames[left]
        b, queued, _, _ = frames[right]
        delay = sub[left] - groups[left][-1].scheduled
        previous = groups[left]
        candidate = middle[0] if middle else right
        last_commit = groups[candidate][-1].commit
        info = dict(
            heavy_ends=left in heavy and right in heavy,
            previous_delay_ns=delay,
            previous_start_after_candidate_ns=previous[0].start - last_commit,
            previous_sub_after_candidate_ns=sub[left] - last_commit,
            previous_wait_ns=previous[0].start - previous[0].commit,
            previous_gpu_ns=sum(p.ns for p in previous),
        )
        if not middle:
            controls.append(info)
        for seq in middle:
            require(seq in sub, "missing intermediate callback")
            path = chain(
                seq, size, frames, surfaces, groups, expanded, headers, parts, starts, operations
            )
            rows.append(
                dict(
                    previous=left,
                    seq=seq,
                    following=right,
                    same_page=a == b,
                    previous_state=result,
                    **info,
                    previous_overlap=prior.get(left),
                    notify_after_enqueue_ns=notified - queued,
                    previous_sub_after_enqueue_ns=sub[left] - queued,
                    enqueue_after_commit_ns=queued - groups[seq][-1].commit,
                    previous_start_after_middle_ns=previous[0].start - groups[seq][-1].commit,
                    gpu_after_enqueue_ns=groups[seq][0].start - queued,
                    **path,
                )
            )
    return rows, controls


def validate_rings(paths, period):
    counts = Counter()
    for path in paths:
        n, events = swap.analyze(path, period)
        with (path / "swaps.csv").open(newline="") as src:
            rows = list(csv.DictReader(src))
        require(len(rows) == n, "capture changed")
        taken = [i for i, r in enumerate(rows) if r["take_ms"]]
        for i, j in zip(taken, taken[1:]):
            evicted = sum(int(r["evictions"]) for r in rows[i + 1 : j + 1])
            require(evicted == j - i - 1, "unexplained untaken swap")
            counts[rows[i]["surface"] == rows[j]["surface"], evicted] += 1
        require(
            sum(int(r["evictions"]) for r in rows) == sum(e["replaced"] for e in events),
            "evictions differ from ring replay",
        )
    return counts


def report(rows, controls, period):
    require(rows, "no matching heavy submissions")
    intervals = list({r["previous"]: r for r in rows}.values())

    def values(key, source=intervals):
        return [r[key] for r in source if r.get(key) is not None]

    print(
        "intervals",
        len(intervals),
        "intermediate",
        len(rows),
        "matches",
        dict(Counter(values("match", rows))),
    )
    print(
        "to next display request",
        dict(Counter(values("path", rows))),
        "distinct endpoints",
        len(set(values("next_present", rows))),
    )
    print(
        "next replies",
        dict(
            Counter(
                {
                    r["next_present"]: r["next_state"]
                    for r in rows
                    if r["next_present"] is not None
                }.values()
            )
        ),
    )
    print(
        "same page",
        sum(values("same_page")),
        "previous reply",
        dict(Counter(values("previous_state"))),
    )
    print(
        "previous scheduled to callback median ms",
        median(values("previous_delay_ns")) / room.MS,
        "controls",
        len(controls),
        median(values("previous_delay_ns", controls)) / room.MS if controls else None,
    )
    for name, sample in (("with intermediate", intervals), ("without", controls)):
        matched = [r for r in sample if r["heavy_ends"]]
        if matched:
            print(
                name,
                "heavy ends n",
                len(matched),
                "previous start/sub after first following heavy commit",
                sum(r["previous_start_after_candidate_ns"] > 0 for r in matched),
                sum(r["previous_sub_after_candidate_ns"] > 0 for r in matched),
                "medians ms wait/gpu/callback",
                *(
                    round(median(values(col, matched)) / room.MS, 4)
                    for col in ("previous_wait_ns", "previous_gpu_ns", "previous_delay_ns")
                ),
            )
    overlap = values("previous_overlap")
    print(
        "prior overlap n",
        len(overlap),
        "at least 90%",
        sum(v >= 0.9 for v in overlap),
        "median",
        median(overlap) if overlap else None,
    )
    for name, source in (
        ("notify_after_enqueue_ns", intervals),
        ("previous_sub_after_enqueue_ns", intervals),
        ("previous_start_after_middle_ns", rows),
        ("enqueue_after_commit_ns", rows),
        ("gpu_after_enqueue_ns", rows),
        ("next_commit_before_end_ns", rows),
    ):
        v = values(name, source)
        if v:
            print(
                name,
                "positive",
                sum(x > 0 for x in v),
                "at least period",
                sum(x >= period for x in v),
                "min/median/max ms",
                *[round(x / room.MS, 4) for x in (min(v), median(v), max(v))],
            )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("log", type=Path)
    p.add_argument("--perfetto", type=Path, required=True)
    p.add_argument("--queue", type=int, required=True)
    p.add_argument("--gpu", type=int, default=1)
    p.add_argument("--gpu-hz", type=int, required=True)
    p.add_argument("--refresh", type=int, required=True)
    p.add_argument("--size", default="3408x2272")
    p.add_argument("--count", type=int, default=14)
    out = p.add_mutually_exclusive_group()
    out.add_argument("--csv", action="store_true", help="one row per intermediate, no handles")
    out.add_argument("--rings", type=Path, nargs="+", help="independent swap_pressure captures")
    args = p.parse_args()
    if min(args.count, args.gpu_hz, args.refresh) <= 0:
        p.error("need positive count and frequencies")
    period = 1_000_000_000 // max(60, args.refresh)
    rows, controls = analyze(
        args.log.read_text(),
        args.queue,
        args.size,
        args.count,
        args.gpu_hz,
        *room.clock(args.perfetto, args.gpu),
    )
    if args.csv:
        require(rows, "no matching heavy submissions")
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    else:
        report(rows, controls, period)
        if args.rings:
            print("independent (same surface, evictions)", dict(validate_rings(args.rings, period)))


if __name__ == "__main__":
    main()
