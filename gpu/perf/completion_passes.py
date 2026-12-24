#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join single-client CBPass events to split M2V_TRACE_PASSES GPU timings.

The completion end is the first start plus the sum of the parts, capped
at the last part's end (reims-vgpu graphics/decode/split.rs Parts::merged).
Other clients can submit between two parts. Only accept a unique ordered
subsequence matching both the GPU clock and the recorded render targets.
"""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from statistics import median

from completion_flow import ROW
from pass_times import HEADER

RENDER = re.compile(r"R(\d+)x(\d+)(?:/\S+)?@(\d+)=(\d+)")
SCREEN = (3840, 2160)
SNAPSHOT_LIMIT = 256 << 10


@dataclass(frozen=True)
class Part:
    start: int
    duration: int
    retiring: int
    passes: tuple
    screen_slots: tuple = ()
    labels: tuple = ()
    cpu_times: tuple = ()


def read_parts(lines, *, group_work=False, with_cpu=False):
    result = []
    for line in lines:
        header = HEADER.search(line)
        if not header or "?" in header.group(1, 2):
            continue
        start, duration, truncated, recording, commit, scheduled, retiring = header.groups()
        passes, labels = [], []
        if truncated == "false" and 0 < int(recording) <= int(commit) <= int(scheduled) <= int(retiring):
            for token in line[header.end():].split():
                match = RENDER.fullmatch(token)
                if not match or int(match[3]):
                    passes.clear()
                    break
                passes.append(((int(match[1]), int(match[2])), int(match[4])))
                if group_work:
                    labels.append(token.rsplit("@", 1)[0])
        slots = re.findall(r" R3840x2160/0#(\d+),", line[header.end():])
        times = (int(recording), int(commit), int(scheduled)) if with_cpu and passes else ()
        result.append(Part(int(start), int(duration), int(retiring), tuple(passes), tuple(slots),
                           tuple(labels) if passes else (), times))
    return sorted(result, key=lambda p: p.start)


def match(parts, starts, begin, end, observed, targets):
    """Match a render-only buffer. Never replace a missing first timestamp by a neighbour."""
    lo = bisect_left(starts, begin)
    hi = bisect_right(starts, observed)
    if not 0 < begin < end <= observed or not targets or lo >= hi or starts[lo] != begin:
        return None
    # Bound the work on long host stalls and traces with many possible combinations.
    if hi-lo > 28 or (lo+1 < hi and starts[lo+1] == begin):
        return None
    solutions = []
    budget = 4096

    def search(first, offset, remaining, path):
        nonlocal budget
        for index in range(first, hi if path else lo+1):
            budget -= 1
            if budget <= 0 or len(solutions) > 1:
                return
            part = parts[index]
            last = offset + len(part.passes)
            if (not part.passes or part.retiring > observed or last > len(targets)
                    or part.duration <= 0 or part.start + part.duration > observed):
                continue
            # The host knows the level-zero dimensions, the runtime the actual reach.
            # A clipped private atlas can be larger than the pass in either dimension.
            if any(w > a or h > b or ((w, h) == SCREEN) != ((a, b) == SCREEN)
                   for ((w, h), _), (a, b) in zip(part.passes, targets[offset:last])):
                continue
            if last == len(targets):
                summed_end = end - remaining + part.duration
                if min(summed_end, part.start + part.duration) == end:
                    solutions.append(path+(index,))
            elif part.start < end:
                search(index+1, last, remaining-part.duration, path+(index,))

    search(lo, 0, end-begin, ())
    return solutions[0] if budget > 0 and len(solutions) == 1 else None


def buffers(events, parts, start, stop, *, group_work=False, with_parts=False):
    if not events or len(events) % ROW.size or start >= stop:
        raise ValueError("invalid capture or interval")
    rows = ROW.iter_unpack(events)
    if next(rows)[0] < len(events)//ROW.size - 1:
        raise ValueError("unpublished host records")
    targets, draws = defaultdict(list), Counter()
    work = defaultdict(list)
    complete, posted = {}, {}
    owner = None
    for kind, t, q, client, seq, x, y, _ in rows:
        if owner is None:
            owner = client
        if owner != client:
            raise ValueError("mixed clients")
        key = q, seq
        if kind == 7:
            posted[key] = x if key not in posted else None
        elif kind == 9:
            targets[key].append((x >> 32, x & 0xffffffff))
            draws[key] += y
            if group_work:
                work[key].append((x, y))
        elif kind == 3:
            if key in complete:
                raise ValueError("duplicate completion")
            complete[key] = t, x, y

    starts = [p.start for p in parts]
    selected = {}
    for key, (t, begin, end) in complete.items():
        if start <= t < stop:
            selected[key] = None
            if posted.get(key) and posted[key] <= SNAPSHOT_LIMIT:
                selected[key] = match(parts, starts, begin, end, t, targets[key])
    # Two individually unique matches must not claim the same sample.
    used = Counter(i for indices in selected.values() if indices for i in indices)
    for key, indices in selected.items():
        if not indices or any(used[i] != 1 for i in indices):
            yield key, None
            continue
        _, begin, end = complete[key]
        ns, count = Counter(), Counter()
        for i in indices:
            for size, elapsed in parts[i].passes:
                ns[size] += elapsed
                count[size] += 1
        slots = [slot for i in indices for slot in parts[i].screen_slots]
        slot = int(slots[0]) if len(slots) == count[SCREEN] and len(set(slots)) == 1 else None
        row = dict(draws=draws[key], parts=len(indices), passes=sum(count.values()),
                   screen=count[SCREEN], gpu=end-begin, screen_ns=ns[SCREEN],
                   large_ns=ns[2786, 1972], rg_size_ns=ns[2592, 1792],
                   residual_ns=end-begin-sum(ns.values()), screen_slot=slot)
        if with_parts:
            row["indices"] = indices
        if group_work:
            # Only require matching labels for the target. Small atlas allocations
            # can differ across boots. Keep the ordering and slot reuse within the target.
            selected_work = []
            seen = {}
            offset = 0
            target_load = False
            adjacent = []
            for field in ("large_clear_ns", "large_load_ns", "next_screen_ns"):
                row[field] = 0
            for i in indices:
                if len(parts[i].labels) != len(parts[i].passes):
                    raise ValueError("missing render labels")
                for (size, elapsed), label in zip(parts[i].passes, parts[i].labels):
                    # Sequence only. The next full-size render need not sample this image.
                    if target_load and size == SCREEN:
                        row["next_screen_ns"] += elapsed
                        adjacent.append(len(selected_work))
                    target_load = False
                    if size == (2786, 1972):
                        slot = re.search(r"#(\d+),", label)
                        if not slot:
                            raise ValueError("missing target slot")
                        ordinal = seen.setdefault(slot[1], len(seen))
                        selected_work.append((work[key][offset], ordinal, label[slot.end():]))
                        if ",Load+Store>" in label:
                            row["large_load_ns"] += elapsed
                            target_load = True
                        elif ",Clear+Store>" in label:
                            row["large_clear_ns"] += elapsed
                    offset += 1
            row["work"] = (tuple(selected_work), tuple(adjacent), row["passes"], row["screen"],
                           row["draws"], row["parts"])
            row["interval"] = begin, max(parts[i].start + parts[i].duration for i in indices)
        yield key, row


def burst(events, rows, first, last):
    """Measure [first, last+1) from host observations, not actual guest post times."""
    queues = {q for q, seq in rows if first <= seq <= last+1}
    if len(queues) != 1 or last < first or last-first+2 > len(rows):
        raise ValueError("expected one queue and an ordered range")
    queue = queues.pop()
    entries = [rows.get((queue, i)) for i in range(first, last+2)]
    if not all(entries):
        raise ValueError("need matched buffers through the one following the range")
    posted, started = {}, {}
    for kind, t, q, _, seq, x, _, _ in ROW.iter_unpack(events):
        if q == queue and first <= seq <= last+1:
            if kind == 7:
                posted[seq] = t
            elif kind == 3:
                started[seq] = x
    for clock in posted, started:
        if any(clock[i] >= clock[i+1] for i in range(first, last+1)):
            raise ValueError("out-of-order burst")
    span = posted[last+1] - posted[first]
    group = entries[:-1]
    return dict(host_span_ns=span, start_offset_change_ns=started[last+1]-started[first]-span,
                gpu_ns=sum(r["gpu"] for r in group), screen_ns=sum(r["screen_ns"] for r in group),
                screen=sum(r["screen"] for r in group), slots=[r["screen_slot"] for r in group])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("timings", type=Path)
    parser.add_argument("start", type=Path)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--cb", action="append", type=int, default=[])
    parser.add_argument("--burst", type=int, nargs=2, action="append", metavar=("FIRST", "LAST"))
    args = parser.parse_args()
    start = int(args.start.read_text())
    with args.timings.open() as stream:
        parts = read_parts(stream)
    events = args.events.read_bytes()
    rows = dict(buffers(events, parts, start, start+args.seconds*10**9))
    hits = [row for row in rows.values() if row]
    print(f"matched={len(hits)} total={len(rows)}")
    if not hits:
        raise SystemExit("no complete unique render buffers")
    for label, group in (("all", hits), ("over_60hz_budget", [x for x in hits if 60*x["gpu"] > 10**9])):
        if group:
            print(label, len(group), "medians",
                  " ".join(f"{k}={median(x[k] for x in group):.0f}" for k in group[0] if k != "screen_slot"))
    print("screen_percent", round(100*sum(x["screen_ns"] for x in hits)/sum(x["gpu"] for x in hits), 2))
    for first, last in args.burst or []:
        print(first, last, burst(events, rows, first, last))
    missing = set(args.cb)
    for (queue, seq), row in rows.items():
        if seq in args.cb:
            print(f"queue={queue} cb={seq}", row or "unmatched")
            missing.discard(seq)
    if missing:
        parser.error(f"CBs outside capture: {sorted(missing)}")


if __name__ == "__main__":
    main()
