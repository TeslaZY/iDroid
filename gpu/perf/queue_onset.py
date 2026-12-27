#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Trace existing surface_reuse samples to the onset of consecutive early commits.

The unit is a run of writes to a single display attachment. It need not have
a SwapEnd. Only direct writers can supply swap timestamps. Neither runtime
commit nor scheduled means the driver has already received the work.
"""

import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
import re
from statistics import median
import sys

import submit_room as room
import surface_reuse as reuse
import swap_pressure as swap
from swap_pressure import require, covered


def match_parts(parts, headers, copies):
    """An intervening display copy can be removed from matching, never from time."""
    spans = Counter((p.start, p.end) for p in parts)
    require(len(copies) == len(set(copies)), "duplicate display copy")
    require(all(a < b and spans[a, b] == 1 for a, b in copies), "unmatched display copy")
    require(
        not {a for a, b in copies}.intersection(a for a, n in headers.values()), "copy is a writer"
    )
    excluded = set(copies)
    kept = [p for p in parts if (p.start, p.end) not in excluded]
    starts = [p.start for p in kept]
    require(len(set(starts)) == len(starts), "ambiguous start")
    exact = room.align(kept, headers)
    groups = {}
    for seq in sorted(headers):
        group = reuse.follow_group(seq, exact, headers, kept, starts)
        if group:
            groups[seq] = group
    require(
        max(Counter(p.start for group in groups.values() for p in group).values(), default=0) <= 1,
        "duplicate part attribution",
    )
    return groups


def end_writes(groups, frames):
    """A target change closes a run. Never bridge missing sequences."""
    pages = reuse.display_map(frames, groups)
    require(len(pages) == len(set(pages.values())) == 2, "need two distinct display pages")
    targets = {}
    for seq, group in groups.items():
        ids = {target for part in group for target in part.targets}
        require(len(ids) == 1 and ids <= pages.keys(), "unknown or multiple attachments")
        targets[seq] = ids.pop()
    ends = []
    for seq in sorted(targets):
        if seq + 1 in targets and targets[seq] == targets[seq + 1]:
            require(seq not in frames, "direct writer inside target run")
        else:
            ends.append(seq)
    return ends


def bursts(groups, ends, anchors, margin):
    """A -> B is not definitely early. From B through each anchor every link is."""
    require(margin >= 0, "negative clock guard")
    need = set(anchors)
    active = None
    found = defaultdict(list)
    for index, (p, n) in enumerate(zip(ends, ends[1:])):
        if any(s not in groups for s in range(p, n + 1)):
            active = None
            continue
        if groups[n][-1].commit + margin >= groups[p][0].start:
            active = index + 1
        elif n in need and active is not None:
            found[active].append(n)
            need.remove(n)
    require(not need, "left-censored, missing or non-leading anchor")
    return found


def cost(groups, copies, left, right):
    """Clip actual segments. Overlaps within the writer ledger count once."""
    p, n = groups[left][0], groups[right][0]
    spans = [(part.start, part.end) for s in range(left, right) for part in groups[s]]
    busy = covered(spans, p.start, n.start)
    duration = n.start - p.start
    arrival = n.commit - p.commit
    require(duration > 0 and arrival > 0, "invalid ordering")
    # Count only copy time outside this queue's segments.
    outside = covered(spans + copies, p.start, n.start) - busy
    return dict(
        arrivals_ns=arrival,
        queue_ns=busy,
        copy_ns=outside,
        residual_ns=duration - busy - outside,
        growth_ns=duration - arrival,
    )


def analyze(text, queue, size, count, offset, events, hz, margin):
    rows, _ = reuse.analyze(text, queue, size, count, hz, offset, events)
    anchors = [row["seq"] for row in rows]
    require(anchors and len(set(anchors)) == len(anchors), "empty or repeated cohort")
    parts, finished, sub, writers = room.read(text, queue, offset, size)
    frames = reuse.host(text, queue, writers)
    pushes = {
        int(seq): int(t) - offset
        for t, seq in re.findall(
            rf"PGATE push id=\d+ t=(\d+) depth=\d+ raw=\[\({queue}, (\d+)\)\]", text
        )
    }
    copies = [
        (int(a), int(b))
        for a, b in re.findall(r"PGATE copy id=\d+ gpu=Some\(\((\d+), (\d+)\)\)", text)
    ]
    groups = match_parts(parts, reuse.span_headers(text, queue), copies)
    original = room.align(parts, finished)
    require(all(groups.get(s) == g for s, g in original.items()), "changed baseline attribution")
    ends = end_writes(groups, frames)
    found = bursts(groups, ends, anchors, margin)
    result = []
    for index, members in found.items():
        a, b, c = ends[index - 1 : index + 2]
        require({a, b, c} <= writers, "onset without three direct writers")
        first = next(s for s in ends[index + 1 :] if s not in frames)
        require(first <= members[0], "no intermediate at anchor")
        prev, cur, nxt = groups[a], groups[b], groups[c]
        start = cur[0].start
        result.append(
            dict(
                a=a,
                b=b,
                c=c,
                first_unreferenced=first,
                first_anchor=members[0],
                anchors=len(members),
                stable=room.stable(events, prev[0].commit, groups[first][-1].end, hz),
                previous_margin_ns=cur[-1].commit - prev[0].start,
                b_snapshots=sum(p.snapshots for p in cur),
                swap_interval_ns=frames[c][1] - frames[b][1],
                commit_interval_ns=nxt[0].commit - cur[0].commit,
                service_ns=covered([(p.start, p.end) for p in cur], start, nxt[0].start),
                next_start_ns=nxt[0].start - start,
                push_before_swap_ns=frames[c][1] - pushes[b],
                lead_ns=start - nxt[-1].commit,
                scheduled_lead_ns=start - nxt[-1].scheduled,
                callback_after_ns=sub[c] - start,
                wait_at_onset_ns=start - cur[0].commit,
                wait_at_first_ns=groups[first][0].start - groups[first][0].commit,
                parts_per_writer_max=max(len(groups[s]) for s in range(b, first + 1)),
                **cost(groups, copies, b, first),
            )
        )
    print(
        "same cohort, last scheduled before P start / PGATE submitted after P start",
        len(rows),
        sum(groups[r["seq"]][-1].scheduled + margin < groups[r["previous"]][0].start for r in rows),
        sum(sub[r["seq"]] > groups[r["previous"]][0].start + margin for r in rows),
        file=sys.stderr,
    )
    return result


def transitions(ids, tags, seen, collisions, margin):
    """Use all kernel arrivals C, including those never taken. Only A and B need GPU stamps."""
    result = []
    for a, b, c in zip(ids, ids[1:], ids[2:]):
        if a not in seen or b not in seen:
            continue
        queued_b, queued_c = tags[swap.QUEUE][b][1], tags[swap.QUEUE][c][1]
        if queued_b <= seen[a][1] + margin or queued_c >= seen[b][1] - margin:
            continue
        end = tags[swap.END][c][1]
        taken = tags[swap.TAKE][b][1]
        require((c in collisions) == (taken > queued_c) or taken == queued_c, "prior take order")
        result.append(
            dict(
                swap_id=c,
                protected=c in collisions,
                wait_ns=end - queued_c,
                early_return=end + margin < seen[b][1],
                seen_lead_ns=queued_c - seen[c][0] if c in seen else None,
            )
        )
    return result


def check_ring(path, queue, gpu, margin):
    # Only the selection of swaps comes from the CSV. Re-read timestamps
    # and identities from the original three sources.
    with (path / "swaps.csv").open(newline="") as stream:
        ids = [int(r["swap"]) for r in csv.DictReader(stream)]
    tags, stream = swap.read_ring((path / "ring").read_bytes(), ids)
    collisions = {c for _, _, c, *_ in swap.replay(stream, tags)}
    text = (path / "run.gpu").read_text()
    offset, _ = room.clock(path / "run.pf", gpu)
    taken = re.findall(rf"PGATE taken q={queue} seq=(\d+) t=(\d+)", text)
    times = {int(s): int(t) - offset for s, t in taken}
    _, checks, spans = swap.read_host(text)
    starts = {s: t for s, t, _ in spans[queue]}
    require(len(times) == len(taken) and len(starts) == len(spans[queue]), "duplicate writer")
    seen = {}
    prior = -1
    for key, post in tags[swap.POST].items():
        pid = post[4]
        require(post[5:7] == tags[swap.QUEUE][key][4:6], "wrong surface or enqueue time")
        if not checks[pid]:
            continue
        match = re.match(rf"^\[\({queue}, (\d+), ", checks[pid][-1][-1])
        if not match:
            continue
        seq = int(match[1])
        if seq not in times or seq not in starts or not swap.single_writer(checks[pid], queue, seq):
            continue
        require(seq > prior and times[seq] < starts[seq], "reordered or repeated direct writer")
        prior = seq
        seen[key] = (times[seq], starts[seq])
    require(seen, "missing PGATE taken or GPU time")
    leads = [tags[swap.QUEUE][key][1] - t for key, (t, _) in seen.items()]
    return leads, transitions(ids, tags, seen, collisions, margin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--perfetto", type=Path, required=True)
    parser.add_argument("--queue", type=int, required=True)
    parser.add_argument("--gpu-hz", type=int, required=True)
    parser.add_argument("--gpu", type=int, default=1)
    parser.add_argument("--size", default="3408x2272")
    parser.add_argument("--count", type=int, default=14)
    parser.add_argument("--margin-ns", type=int, default=room.MARGIN)
    parser.add_argument("--rings", type=Path, nargs="+")
    args = parser.parse_args()
    margin = args.margin_ns
    rows = analyze(
        args.log.read_text(),
        args.queue,
        args.size,
        args.count,
        *room.clock(args.perfetto, args.gpu),
        args.gpu_hz,
        margin,
    )
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    if args.rings:
        leads, events = [], []
        for path in args.rings:
            fresh, changes = check_ring(path, args.queue, args.gpu, margin)
            leads.extend(fresh)
            events.extend(changes)
        print(
            "direct writers / taken before enqueue / median lead ms",
            len(leads),
            sum(v > margin for v in leads),
            median(leads) / room.MS,
            file=sys.stderr,
        )
        if events:
            at_entry = [x["seen_lead_ns"] for x in events if x["seen_lead_ns"] is not None]
            print(
                "swap transitions / guarded / early admission end / median admission ns",
                len(events),
                sum(x["protected"] for x in events),
                sum(x["early_return"] for x in events),
                median(x["wait_ns"] for x in events),
                file=sys.stderr,
            )
            print(
                "incoming with matched writer / taken before admission",
                len(at_entry),
                sum(v > margin for v in at_entry),
                file=sys.stderr,
            )


if __name__ == "__main__":
    main()
