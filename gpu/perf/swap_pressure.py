#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay serialized, eventless macOS SwapEnd traces. Read-only, no device required.

swaps.csv selects the original capture window and carries clock-aligned PGATE
columns. The ring, not gaps in swap IDs or the absence of host logs, determines
which picture was pending. preceding_gpu_ns uses merged guest times and
can shift gaps between runtime parts. Refuse other queue shapes rather than guessing.
"""
import argparse
import csv
from collections import defaultdict, deque
from pathlib import Path
from statistics import median
import re
import struct
import sys

MS = 1_000_000
RECORD = struct.Struct("<8Q")
QUEUE, TAKE, END, IMAGE, GLASS, POST, PAIR = 7, 8, 14, 15, 16, 17, 18


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ns(value):
    return round(float(value) * MS)


def covered(intervals, start, end):
    """Length of a clipped union. Spans can overlap and include internal waits."""
    cursor = start
    elapsed = 0
    for left, right in sorted(intervals):
        if left >= end:
            break
        elapsed += max(0, min(right, end) - max(cursor, left))
        cursor = max(cursor, right)
    return elapsed


def read_ring(data, ids):
    events = sorted(r for r in RECORD.iter_unpack(data[RECORD.size:]) if r[0])
    by_tag = defaultdict(dict)
    selected = set(ids)
    require(ids and len(ids) == len(selected), "empty or duplicate swap IDs")
    for record in events:
        _, _, tag, swap, *_ = record
        if swap in selected and tag in (QUEUE, TAKE, END, IMAGE, GLASS, POST, PAIR):
            require(swap not in by_tag[tag], f"ambiguous tag {tag} for swap {swap}")
            by_tag[tag][swap] = record
    require(list(by_tag[QUEUE]) == ids and list(by_tag[END]) == ids, "missing or reordered swaps")
    start = by_tag[QUEUE][ids[0]][0]
    # A new enqueue can precede the last take but be outside the drag.
    stop = by_tag[END][ids[-1]][0]
    prior = [r for r in events if r[0] < start and r[2] in (QUEUE, TAKE, END)]
    require(len(prior) >= 2 and prior[-2][2:5] == (END, prior[-1][3], 1)
            and prior[-1][2] == TAKE, "unknown initial queue")
    stream = [r for r in events if prior[-1][0] <= r[0] <= stop]
    require(all(b[0] == a[0] + 1 for a, b in zip(stream, stream[1:])), "ring gap")
    require(len({r[7] for r in by_tag[TAKE].values()}) == 1, "expected one display worker")
    require(all(r[3] in selected for r in stream[1:] if r[2] in (QUEUE, TAKE, END, PAIR)),
            "unselected queue event inside capture")
    return by_tag, stream[1:]


def replay(records, tagged):
    """Use the order stamped under g_swaps_lock. Freeze P and O before observing the outcome."""
    pending = deque()
    worker = active = None
    for _, at, tag, swap, x, y, _, _ in records:
        if tag == QUEUE:
            require(active is None, "concurrent producers")
            active = swap
            previous = worker
            old = pending[0] if pending else None
            start = at
            pending.append(swap)
        elif tag == TAKE:
            require(pending and pending.popleft() == swap, "unexpected take order")
            require(x == tagged[QUEUE][swap][4], "take refers to another generation")
            worker = swap
        elif tag == END:
            require(active == swap and x == 1 and y in (0, 1), "unsupported admission")
            active = None
            if y:
                require(old is not None and pending.popleft() == old, "unexplained eviction")
            require(list(pending) == [swap], "missing take or unexpected queue depth")
            pair = tagged[PAIR].get(swap)
            if tagged[PAIR]:
                require((old is None and not pair) or (pair and pair[4] == old and start <= pair[1] <= at),
                        "recorded pair disagrees with queue replay")
            if old is not None:
                require(previous is not None, "missing in-service swap")
                yield previous, old, swap, pair[1] if pair else start, at, bool(y)
    require(active is None, "truncated capture")


def read_host(text):
    notified = {}
    checks = defaultdict(list)
    spans = defaultdict(list)
    for line in text.splitlines():
        frame = re.search(r"op=present surface=(\d+) swap_ns=(\d+) wait=0:0 release=0:0 "
                          r"seq=(\d+) state=(drawn|pending) result=\S+ ns=([\d,]+)", line)
        if frame:
            surface, queued, seq, state, stamps = frame.groups()
            key = (int(seq), int(queued), int(surface))
            require(key not in notified, "ambiguous host frame")
            notified[key] = (int(stamps.split(",")[4]), state)
        gate = re.search(r"PGATE check id=(\d+) t=\d+ ready=(\w+) fill=(\S+) signal=(\S+) writers=(.*)", line)
        if gate:
            checks[int(gate[1])].append(gate.groups()[1:])
        done = re.search(r"PGATE finished q=(\d+) seq=(\d+) gpu=\((\d+), (\d+)\)", line)
        if done:
            queue, seq, begin, end = map(int, done.groups())
            if 0 < begin < end:
                spans[queue].append((seq, begin, end))
    return notified, checks, spans


def confirmed(tags, swap):
    image = tags[IMAGE].get(swap)
    shown = tags[GLASS].get(swap)
    return bool(image and image[5] and shown and shown[4] == image[4] and shown[5])


def single_writer(checks, queue, seq):
    prefix = f"[({queue}, {seq}, "
    return bool(checks and checks[-1][0] == "true" and all(
        fill == signal == "None" and writers.startswith(prefix) and writers.count("(") == 1
        for _, fill, signal, writers in checks))


def analyze(path, period):
    with (path / "swaps.csv").open(newline="") as src:
        rows = list(csv.DictReader(src))
    ids = [int(row["swap"]) for row in rows]
    rows_by_id = dict(zip(ids, rows))
    late = (path / "late.ring").is_file()
    tags, stream = read_ring((path / ("late.ring" if late else "ring")).read_bytes(), ids)
    notified, checks, spans = read_host((path / ("late.gpu" if late else "run.gpu")).read_text(errors="replace"))
    queued = tags[QUEUE]
    origins = {queued[i][1] - ns(row["queued_ms"]) for i, row in rows_by_id.items()}
    require(len(origins) == 1, "inconsistent capture clock")
    origin = origins.pop()
    takes = list(tags[TAKE])
    successor = dict(zip(takes, takes[1:]))
    require(set(takes) == set(tags[POST]), "partially posted capture")
    require(len(ids) == len(takes) + sum(r[5] for r in tags[END].values()),
            "missing take or unexpected eviction outside capture")
    result = []
    for p, o, n, start, end, dropped in replay(stream, tags):
        row = rows_by_id[p]
        post = tags[POST][p]
        seq = post[4]
        require(post[5:7] == queued[p][4:6] and int(row["present_id"]) == seq, "present identity mismatch")
        ack, state = notified[(seq, post[5], post[6])]
        require(ack == ns(row["reply_ms"]) + origin and state == row["reply"], "wrong host notification")
        require(dropped == bool(int(rows_by_id[n]["evictions"])), "eviction mismatch")
        require(not dropped or o not in tags[TAKE], "evicted swap was also taken")
        require(not dropped or not confirmed(tags, o), "evicted swap has a display timestamp")
        require(p in successor, "unknown next take")
        next_take = tags[TAKE][successor[p]][1]
        require(start <= next_take and ack <= next_take and (dropped or successor[p] == o),
                "display worker order mismatch")
        pair = tags[PAIR].get(n)
        if pair:
            require(pair[5] in (period, min(2 * period, 1_000_000_000 // 60)), "wrong startup rate")
        gate = submitted = overlap = None
        if row["writer_seq"] and row["gate_open_ms"]:
            queue, writer = int(row["writer_queue"]), int(row["writer_seq"])
            if single_writer(checks[seq], queue, writer) and ns(row["gate_first_ms"]) + origin <= start:
                gate = ns(row["gate_open_ms"]) + origin
                require(gate >= ns(row["gate_first_ms"]) + origin, "invalid gate clock")
                if row["submitted_callback_ms"]:
                    submitted = ns(row["submitted_callback_ms"]) + origin
                    if submitted > start and spans[queue]:
                        earlier = [(a, b) for serial, a, b in spans[queue] if serial < writer]
                        overlap = covered(earlier, start, submitted)
        # Only the queue ages below are local to enqueue_swap. Gate and host
        # milestones require separate observation. Outcomes are never inputs.
        result.append(dict(
            run=path.name, worker=p, pending=o, incoming=n, present=seq,
            old_age_ns=start - queued[o][4], worker_age_ns=start - tags[TAKE][p][1],
            budget_ns=pair[5] if pair else period,
            gate_at_entry=None if gate is None else int(gate <= start),
            writer=row["writer_seq"] if gate is not None else "",
            submit_delta_ns=None if submitted is None else submitted - start,
            preceding_gpu_ns=overlap, gate_delta_ns=None if gate is None else gate - start,
            notified_delta_ns=ack - start, state=state, worker_next_take_ns=next_take - start,
            admission_ns=end - start, replaced=int(dropped), old_confirmed=int(confirmed(tags, o))))
    return len(ids), result


def summary(events, period):
    def group(name, subset):
        if subset:
            print(f"{name}: {len(subset)} contests, {sum(not e['replaced'] for e in subset)} taken, "
                  f"{sum(e['old_confirmed'] for e in subset)} confirmed, "
                  f"median next take {median(e['worker_next_take_ns'] for e in subset) / MS:.3f} ms")

    group("pending < period", [e for e in events if e["old_age_ns"] < period])
    group("pending >= period", [e for e in events if e["old_age_ns"] >= period])
    group("host wait ended by entry", [e for e in events if e["notified_delta_ns"] <= 0])
    group("taken after first budget or evicted with extended budget",
          [e for e in events if e["budget_ns"] > period and e["worker_next_take_ns"] > period])
    gated = [e for e in events if e["gate_at_entry"] is not None]
    if not gated:
        return
    group("gate open at entry", [e for e in gated if e["gate_at_entry"]])
    group("gate closed at entry", [e for e in gated if not e["gate_at_entry"]])
    drops = [e for e in gated if e["replaced"]]
    before_gate = sum(e["gate_delta_ns"] > e["admission_ns"] for e in drops)
    before_notify = sum(e["notified_delta_ns"] > e["admission_ns"] for e in drops)
    # The host timeout may precede the gate. Do not subtract non-nested totals.
    after_gate = [e for e in drops if e["gate_delta_ns"] <= e["admission_ns"]]
    print(f"{len(drops)} evictions, {before_gate} before gate, {before_notify} before host wait ended, "
          f"{sum(e['notified_delta_ns'] > e['admission_ns'] for e in after_gate)} between the two")
    for replaced, name in enumerate(("taken", "evicted")):
        subset = [e for e in gated if e["replaced"] == replaced and e["preceding_gpu_ns"] is not None]
        if subset:
            overlap = [e["preceding_gpu_ns"] / e["submit_delta_ns"] for e in subset]
            print(f"{name}: {len(subset)} awaiting submission, "
                  f"median {median(e['submit_delta_ns'] for e in subset) / MS:.3f} ms, "
                  f"median preceding guest interval overlap {median(overlap):.2%}, "
                  f"{sum(value >= .9 for value in overlap)} at least 90%")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, nargs="+")
    parser.add_argument("--hz", type=int, required=True, help="guest startup refresh rate")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--csv", action="store_true", help="print per-collision data instead")
    options.add_argument("--summary", action="store_true", help="pool captures with the same policy")
    args = parser.parse_args()
    period = 1_000_000_000 // max(60, args.hz)
    output = None
    pooled = []
    if not args.csv:
        print("capture  swaps  collisions  taken  confirmed  replaced  before_notify  before_gate  wait_ms")
    for path in args.captures:
        count, events = analyze(path, period)
        if args.csv:
            if events and output is None:
                output = csv.DictWriter(sys.stdout, fieldnames=list(events[0]))
                output.writeheader()
            if output:
                output.writerows(events)
            continue
        if args.summary:
            pooled.extend(events)
        dropped = [e for e in events if e["replaced"]]
        gates = [e for e in dropped if e["gate_delta_ns"] is not None]
        print(path.name, count, len(events), len(events) - len(dropped),
              sum(e["old_confirmed"] for e in events), len(dropped),
              sum(e["notified_delta_ns"] > e["admission_ns"] for e in dropped),
              f'{sum(e["gate_delta_ns"] > e["admission_ns"] for e in gates)}/{len(gates)}',
              f'{sum(e["admission_ns"] for e in events) / MS:.2f}')

    if args.summary:
        summary(pooled, period)


if __name__ == "__main__":
    main()
