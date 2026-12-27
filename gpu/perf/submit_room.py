#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit expected_run from PGATE and m2v-passes. No driver or device required.

A guest writer is NOT a metal2vulkan Batch. Replay at commit and through
the submitted callback to bound sensitivity to the missing stage timestamp.
The samples are calibrated intervals, not the raw deltas fed to queue.ran.
"""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
import re
from statistics import median

from swap_pressure import covered

MS = 1_000_000
LIMIT = 16 * MS  # submit.rs GROUP_RUN, not a frame period
PERIOD = 1_000_000_000 // 60
MARGIN = 50_000
MAX_RUN = (1 << 64) - 2


@dataclass(frozen=True)
class Part:
    start: int
    ns: int
    commit: int
    scheduled: int
    retiring: int
    snapshots: int
    snapshot_ns: int
    full_ns: int
    targets: tuple = ()
    sources: tuple = ()
    load: bool = False
    whole: int = 0

    @property
    def end(self):
        return self.start + self.ns


def next_run(previous, ns):
    return ns if ns >= previous else previous - (previous - ns) // 2


def clock(path, gpu):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    offsets, events = [], []
    for packet in Trace.FromString(path.read_bytes()).packet:
        stamps = {c.clock_id: c.timestamp for c in packet.clock_snapshot.clocks}
        if 6 in stamps and 3 in stamps:
            offsets.append(stamps[6] - stamps[3])
        ftrace = packet.ftrace_events
        if ftrace.lost_events or (ftrace.event and ftrace.ftrace_clock):
            raise ValueError("incomplete ftrace or unrecognized clock")
        for event in ftrace.event:
            if event.HasField("gpu_frequency") and event.gpu_frequency.gpu_id == gpu:
                events.append((event.timestamp, event.gpu_frequency.state))
    if not offsets or max(offsets) - min(offsets) > MARGIN or not events:
        raise ValueError("missing GPU events or unstable clock offset")
    offset = round(median(offsets))
    return offset, sorted((t - offset, hz) for t, hz in events)


def stable(events, start, end, hz):
    left = bisect_left(events, (start - MARGIN,)) - 1
    right = bisect_right(events, (end + MARGIN, float("inf")))
    return left >= 0 and right < len(events) and all(rate == hz for _, rate in events[left:right])


def read(text, queue, offset, size):
    pattern = re.compile(
        r"m2v-passes start=(\d+) ns=(\d+) truncated=false recording=\d+ "
        r"commit=(\d+) scheduled=(\d+) retiring=(\d+) (.*)"
    )
    work = re.compile(rf"\b(Snapshot|SeedAndDraw){re.escape(size)}/\S*?@\d+=(\d+)")
    target = re.compile(rf"\bR{re.escape(size)}/0#(\d+),")
    source = re.compile(rf"\bSnapshot\d+x\d+/{re.escape(size)}/([^/ ]+)/")
    footprint = re.compile(r"\bSnapshot(\d+x\d+)/(\d+x\d+)/")
    parts = []
    for match in pattern.finditer(text):
        spans = work.findall(match[6])
        parts.append(
            Part(
                *map(int, match.groups()[:5]),
                sum(kind == "Snapshot" for kind, _ in spans),
                sum(int(ns) for kind, ns in spans if kind == "Snapshot"),
                sum(int(ns) for _, ns in spans),
                tuple(sorted(set(target.findall(match[6])))),
                tuple(sorted(set(source.findall(match[6])))),
                bool(re.match(rf"R{re.escape(size)}/0#\d+,\w+,\w+,Load\+Store", match[6])),
                sum(a == b for a, b in footprint.findall(match[6])),
            )
        )
    if len(parts) != text.count("m2v-passes ") or not parts:
        raise ValueError("missing, uncalibrated or truncated part trace")
    finished, submitted = {}, {}
    for seq, start, end in re.findall(
        rf"PGATE finished q={queue} seq=(\d+) gpu=\((\d+), (\d+)\) t=\d+", text
    ):
        if int(seq) in finished:
            raise ValueError("repeated queue sequence")
        finished[int(seq)] = int(start), int(end) - int(start)
    for seq, t in re.findall(rf"PGATE submitted q={queue} seq=(\d+) cb=\w+ t=(\d+)", text):
        if int(seq) in submitted:
            raise ValueError("repeated submitted callback")
        submitted[int(seq)] = int(t) - offset
    writers = [
        int(seq)
        for seq in re.findall(
            rf"PGATE check id=\d+ t=\d+ ready=true fill=None signal=None "
            rf"writers=\[\({queue}, (\d+), [^()]*\)\]",
            text,
        )
    ]
    pushed = re.findall(rf"PGATE push id=\d+ t=\d+ depth=\d+ raw=\[\({queue}, (\d+)\)\]", text)
    if len(writers) != len(set(writers)) or sorted(map(int, pushed)) != sorted(writers):
        raise ValueError("push/ready mismatch or repeated display writer")
    writers = set(writers)
    if not (writers & submitted.keys() & finished.keys()):
        raise ValueError("no single-writer callbacks for selected queue")
    return sorted(parts, key=lambda p: p.start), finished, submitted, writers


def align(parts, finished):
    """Parts::merged sums durations from the first start. Never fill a gap."""
    starts = [p.start for p in parts]
    duplicates = {t for t, n in Counter(starts).items() if n > 1}
    groups = {}
    for seq, (start, remaining) in finished.items():
        i = bisect_left(starts, start)
        if i == len(parts) or starts[i] != start:
            continue
        for j in range(i, len(parts)):
            p = parts[j]
            if (
                p.start in duplicates
                or p.ns <= 0
                or p.ns > remaining
                or not p.commit <= p.scheduled <= p.start < p.end <= p.retiring
                or (j > i and p.start < parts[j - 1].end)
            ):
                break
            remaining -= p.ns
            if not remaining:
                groups[seq] = parts[i : j + 1]
                break
    uses = Counter(p.start for group in groups.values() for p in group)
    return {s: g for s, g in groups.items() if all(uses[p.start] == 1 for p in g)}


def audit(groups, submitted, writers, events=(), hz=None):
    """Only use contiguous sequence history. Missing feedback invalidates both bounds."""
    last = None
    waits, pairs, singles = [], [], []
    for seq, parts in sorted(groups.items()):
        start, tail = parts[0], parts[-1]
        if last is None or seq != last + 1:
            history, retired = [], []
            lower, upper = [0], [MAX_RUN]
            by_count = defaultdict(lambda: deque(maxlen=3))
            seen = 0
        last = seq

        # A staged part may finish after later parts commit. Only learn
        # from retirements already visible at this commit, never the future.
        def predictions(items, before):
            nonlocal seen
            for p in history[seen:before]:
                by_count[p.whole].append(p.ns)
            seen = before
            plain = [p.ns for p in history[max(0, before - 3) : before]]
            fallback = lower[before]

            def cost(bank):
                return median(bank) if len(bank) == 3 else fallback

            return dict(
                estimated=len(items) * fallback,
                plain=len(items) * cost(plain),
                by_count=sum(cost(by_count[p.whole]) for p in items),
                measured=sum(p.ns for p in items),
            )

        if seq in writers and seq in submitted:
            sub = submitted[seq]
            delay = sub - tail.scheduled
            # Don't attribute the writer's own early parts to older sequences.
            if delay > PERIOD and history and history[0].end <= tail.scheduled:
                spans = [(p.start, p.end) for p in history if p.end > tail.scheduled]
                prior = covered(spans, tail.scheduled, sub)
                waits.append((seq, delay, prior, start.start < sub))
            # Probe a hypothetical two-member cost. No claim about real grouping.
            before = bisect_left(retired, start.commit - MARGIN)
            after = bisect_right(retired, tail.scheduled + MARGIN)
            until = bisect_right(retired, sub + MARGIN)
            if (
                len(parts) == 2
                and delay >= 0
                and before == after
                and before
                and lower[before] == upper[before]
                and (hz is None or stable(events, start.commit, tail.end, hz))
            ):
                values = lower[before : until + 1]
                pairs.append(
                    dict(
                        seq=seq,
                        **predictions(parts, before),
                        low=2 * min(values),
                        high=2 * max(values),
                        delay=delay,
                        last_ns=history[before - 1].ns,
                        last_count=history[before - 1].snapshots,
                        snapshots=sum(p.snapshots for p in parts),
                        snapshot_ns=sum(p.snapshot_ns for p in parts),
                        draw_ns=sum(p.full_ns - p.snapshot_ns for p in parts),
                        full_ns=sum(p.full_ns for p in parts),
                        gap=tail.start - start.end,
                    )
                )
        for p in parts:
            if history and (history[-1].retiring > p.retiring or history[-1].commit > p.commit):
                raise ValueError("out-of-order part in the selected queue")
            before = bisect_left(retired, p.commit - MARGIN)
            if (
                before == bisect_right(retired, p.scheduled + MARGIN)
                and lower[before] == upper[before]
                and (hz is None or stable(events, p.commit, p.end, hz))
            ):
                singles.append(predictions([p], before))
            history.append(p)
            retired.append(p.retiring)
            lower.append(next_run(lower[-1], p.ns))
            upper.append(next_run(upper[-1], p.ns))
    return waits, pairs, singles


def cycles(groups, writers, events, hz):
    """Partition time between first GPU starts. No missing queue sequences."""
    ordered = sorted(writers)
    for left, right in zip(ordered, ordered[1:]):
        if right - left >= len(groups) or not all(s in groups for s in range(left, right + 1)):
            continue
        a, b = groups[left][0], groups[right][0]
        if b.start <= a.start or b.commit <= a.commit:
            continue
        if hz is not None and not stable(events, a.commit, b.start, hz):
            continue
        spans = [(p.start, p.end) for s in range(left, right) for p in groups[s]]
        demand = covered(spans, a.start, b.start)
        gap = b.start - a.start - demand
        delta = b.commit - a.commit
        yield left, right, delta, demand, gap, demand + gap - delta


def cycle_report(rows, groups, count):
    def heavy(seq):
        return sum(p.snapshots for p in groups[seq]) >= count

    def targets(seq):
        return {name for p in groups[seq] for name in p.targets}

    def reuse(seq):
        # Same attachment index AND same snapshot source handle. Do not infer
        # allocation generation, reads of a given pixel or actual visibility.
        ids = targets(seq)
        images = {image for p in groups[seq] for image in p.sources}
        if len(ids) != 1 or len(images) != 1:
            return False
        other = seq + 1
        while other in groups:
            if targets(other) & ids:
                first = groups[other][0]
                return targets(other) == ids and first.load and set(first.sources) == images
            other += 1
        return False

    extras = []
    alternated = 0
    for left, right, *_ in rows:
        middle = [s for s in range(left + 1, right) if heavy(s)]
        extras.extend(middle)
        if len(middle) == 1:
            a, b, c = map(targets, (left, middle[0], right))
            alternated += len(a) == len(b) == 1 and a == c and a != b
    total = sum(p.ns for seq in extras for p in groups[seq])
    print(
        f"unnamed heavy={len(extras)} ms={total / MS:.3f} "
        f"ABA_with_one={alternated} next_load_same_source={sum(map(reuse, extras))}"
    )

    def summary(label, selected):
        if selected:
            growing = [row for row in selected if row[-1] > MS]
            print(
                f"{label} n={len(selected)} growing={len(growing)} "
                f"demand_gt_delta_when_growing={sum(row[3] > row[2] for row in growing)} "
                "median_ms delta demand gap growth",
                *(f"{median(col) / MS:.3f}" for col in list(zip(*selected))[2:]),
            )

    summary("adjacent", rows)
    summary("growth > 1ms", [r for r in rows if r[-1] > MS])
    subset = [r for r in rows if heavy(r[0]) and heavy(r[1])]
    for n in (0, 1, 2):
        selected = [r for r in subset if sum(heavy(s) for s in range(r[0] + 1, r[1])) == n]
        summary(f"heavy ends with {n} intermediate heavy", selected)


def report(waits, pairs, singles, count):
    if waits:
        print(
            f"scheduled to callback > 1/60s n={len(waits)} "
            f"median_ms={median(d for _, d, _, _ in waits) / MS:.3f} "
            f"prior_union={median(p / d for _, d, p, _ in waits):.2%} "
            f"prior_at_least_90pct={sum(p >= 0.9 * d for _, d, p, _ in waits)} "
            f"started_before_callback={sum(b for *_, b in waits)}"
        )
    for title, rows in [("all runtime parts", singles), ("two-part proxy", pairs)]:
        print(f"{title} n={len(rows)}")
        if not rows:
            continue
        for key in ("estimated", "plain", "by_count"):
            errors = [abs(x[key] - x["measured"]) for x in rows]
            print(
                f"{key} median_abs_ms={median(errors) / MS:.3f} "
                f"mean_abs_ms={sum(errors) / len(errors) / MS:.3f} "
                f"below={sum(x[key] <= LIMIT < x['measured'] for x in rows)} "
                f"above={sum(x[key] > LIMIT >= x['measured'] for x in rows)}"
            )
    for label, subset in [
        ("low", [x for x in pairs if x["estimated"] <= LIMIT < x["measured"]]),
        ("high", [x for x in pairs if x["measured"] <= LIMIT < x["estimated"]]),
        ("both within", [x for x in pairs if max(x["estimated"], x["measured"]) <= LIMIT]),
        ("both above", [x for x in pairs if min(x["estimated"], x["measured"]) > LIMIT]),
        (f"count >= {count}", [x for x in pairs if x["snapshots"] >= count]),
        (f"count < {count}", [x for x in pairs if x["snapshots"] < count]),
    ]:
        if not subset:
            continue
        stats = " ".join(
            f"{key}={median(x[key] for x in subset) / MS:.3f}"
            for key in (
                "estimated",
                "measured",
                "snapshot_ns",
                "draw_ns",
                "full_ns",
                "last_ns",
                "delay",
                "gap",
            )
        )
        print(
            f"{label} n={len(subset)} over_frame={sum(x['measured'] > PERIOD for x in subset)} "
            f"crossed={sum(x['low'] <= LIMIT < x['high'] for x in subset)} "
            f"no_full_prev={sum(x['last_count'] == 0 for x in subset)} medians_ms {stats}"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--queue", type=int, required=True)
    parser.add_argument("--size", default="3408x2272", help="snapshot dimensions to report")
    parser.add_argument("--count", type=int, default=14, help="descriptive split, not a policy")
    parser.add_argument("--seq", type=int, help="print relative timeline for this guest writer")
    clock_source = parser.add_mutually_exclusive_group(required=True)
    clock_source.add_argument("--perfetto", type=Path)
    clock_source.add_argument("--offset-ns", type=int, help="BOOTTIME minus MONOTONIC")
    parser.add_argument("--gpu", type=int, default=1)
    parser.add_argument("--hz", type=int, help="require stable GPU clock for two-part analysis")
    args = parser.parse_args()
    if args.hz and not args.perfetto:
        parser.error("--hz needs --perfetto")
    offset, events = clock(args.perfetto, args.gpu) if args.perfetto else (args.offset_ns, [])
    parts, finished, submitted, writers = read(args.log.read_text(), args.queue, offset, args.size)
    groups = align(parts, finished)
    if not groups:
        parser.error("no exact matches")
    print(
        f"offset={offset} matched={len(groups)}/{len(finished)} "
        f"writers={len(writers.intersection(groups))}/{len(writers)}"
    )
    waits, pairs, singles = audit(groups, submitted, writers, events, args.hz)
    report(waits, pairs, singles, args.count)
    rows = list(cycles(groups, writers, events, args.hz))
    cycle_report(rows, groups, args.count)
    if args.seq is not None:
        if args.seq not in groups or args.seq not in submitted:
            parser.error("sequence unmatched or missing callback")
        t = groups[args.seq][-1].scheduled
        print("seq commit scheduled callback start end retiring (relative ms) target counts writer")
        for seq in range(args.seq - 4, args.seq + 1):
            if seq in submitted:
                for p in groups.get(seq, []):
                    print(
                        seq,
                        *(
                            f"{(v - t) / MS:.3f}"
                            for v in (
                                p.commit,
                                p.scheduled,
                                submitted[seq],
                                p.start,
                                p.end,
                                p.retiring,
                            )
                        ),
                        p.targets,
                        p.snapshots,
                        seq in writers,
                    )
        for row in rows:
            if args.seq - 4 <= row[0] <= args.seq:
                print("cycle", *row)
        for pair in pairs:
            if pair["seq"] == args.seq:
                print(pair)


if __name__ == "__main__":
    main()
