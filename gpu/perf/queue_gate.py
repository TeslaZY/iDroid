#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure ring consumption and host decoding with a private GateTime capture.

Each row is written after the walk. Queue numbers and CB serials can repeat
across clients. Also match the exact guest post stamp and reject duplicates.
Host timestamps use CLOCK_MONOTONIC, including the runtime recording start.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from struct import Struct

from completion_passes import read_parts
from guest_submission import Calibration, guest_times
from target_bursts import ownership

ROW = Struct("<28Q")
DEEP = Struct("<64Q")
CACHE = Struct("<96Q")
# Absolute host ticks are fields 3..19. The guest's raw posted_ns is field 2.
POINTS = ("loop", "take", "check", "backlog", "dependencies", "unpack",
          "handoff", "stage3", "pages", "setup", "begin", "dispatch", "job",
          "finish_entry", "finish_exit", "release", "return")
# Elapsed since the previous marker. The cache path can exit early. Do not
# attribute the remaining interval to a stage for which no start was recorded.
BEGIN = ("pending_and_turn", "parse", "managed", "unwalked", "decode_hold",
         "commit_order_lookup", "commit_order", "ranges", "queue_lookup",
         "escaped_copy", "uploads_written", "command_buffer", "names",
         "settle", "reach", "cache_entry", "cache_lock", "answer_wait",
         "unmade", "answer", "recovery", "fill_reached", "promote",
         "settle_cache", "move_in_place", "prepare_fills", "spares",
         "user_wait", "cache_uses", "surface_order", "prepared")


def gate_rows(raw, deep=False, cache=False):
    layout = CACHE if cache else DEEP if deep else ROW
    if not raw or len(raw) % layout.size:
        raise ValueError("empty or partial gate capture")
    result = {}
    for row in layout.iter_unpack(raw):
        key = row[:3]
        if not row[2] or row[27] or min(row[3:20]) <= 0 or any(
                a > b for a, b in zip(row[3:19], row[4:20])):
            raise ValueError("invalid gate stamps")
        if any(row[i] not in (0, 1) for i in (20, 21, 25)) or row[22]+row[23] > row[7]-row[6]:
            raise ValueError("invalid gate actions")
        if deep or cache:
            extra = row[64:70] if cache else ()
            markers = [row[12], *(t for t in (*row[28:56], *extra, *row[56:58]) if t), row[13]]
            if any(a > b for a, b in zip(markers, markers[1:])):
                raise ValueError("unordered begin markers")
        result[key] = None if key in result else row
    return result


def begin_spans(row):
    """No zero filling for unvisited cache branches. Return only measured spans."""
    if len(row) not in (64, 96):
        raise ValueError("expected a deep capture")
    stamps = (row[12], *row[28:58], row[13])
    return {name: b-a for name, a, b in zip(BEGIN, stamps, stamps[1:]) if a and b}


def cache_spans(row):
    """Durations within cache_uses. Nested accumulators are not additive."""
    if len(row) != 96:
        raise ValueError("expected cache capture")
    points = (row[55], *row[64:70], row[56])
    names = ("uses_loop", "return_spares", "drop_state", "drop_events", "return_locked",
             "drop_answer", "return_cache")
    values = {k: b-a for k, a, b in zip(names, points, points[1:]) if a and b}
    nested = ("relock", "commit_lock", "read_wait", "commit", "hand_over",
              "drop_resources", "commit_owed", "owed_read", "read_copy", "copy_pool")
    values.update(zip(nested, row[70:80]))
    return values


def cache_counts(row):
    """Work totals per walk. A carried read may use several worker threads."""
    if len(row) != 96:
        raise ValueError("expected cache capture")
    reads, buffers, images, size, spans, carried, workers, fallback, commits, blocks = row[80:90]
    if carried > reads or fallback > carried or (size and not spans):
        raise ValueError("inconsistent cache counters")
    totals = dict(page_reads=reads-carried, carried_reads=carried, read_bytes=size,
                  read_spans=spans, carried_workers_sum=workers, carried_fallbacks=fallback,
                  released_buffers=buffers, released_images=images, owed_commits=commits,
                  answered_blocks=blocks)
    # A walk can account for more than one release. Only classify a single read.
    mode, elapsed, touches, thread_minor, process_minor, errors = row[90:96]
    if mode:
        if errors or reads != 1 or carried or mode not in (1, 2, 3):
            totals["fault_probe"] = "excluded"
        else:
            totals.update(fault_probe={1: "control", 2: "source", 3: "populate"}[mode],
                          source_walk_ns=elapsed,
                          walk_thread_minor=thread_minor, copy_process_minor=process_minor)
            totals["pages_populated" if mode == 3 else "touches"] = touches
    return totals


def spans(row, offset, recording):
    """Signed deltas. Only the first term needs a guest-to-host clock conversion."""
    points = dict(zip(POINTS, row[3:20]))
    # The first runtime recording can happen before the off-thread walk.
    # Locate it independently instead of assuming the job owns it.
    values = dict(post_to_take=points["take"]-(row[2]+offset))
    for i in range(2, POINTS.index("finish_entry")+1):
        values[POINTS[i]] = points[POINTS[i]]-points[POINTS[i-1]]
    values["finish_to_record"] = recording-points["finish_entry"]
    values["post_to_record"] = recording-(row[2]+offset)
    return values


def samples(parts, mapping, guest, clock, rows, start, stop, counts):
    owners, observed = mapping
    first = {}
    for i in sorted(owners):
        first.setdefault(owners[i], i)
    for key, i in first.items():
        part = parts[i]
        if not start <= part.start < stop:
            continue
        counts['first'] += 1
        if key not in guest or not observed.get(key) or not part.cpu_times or not part.passes:
            counts['missing_source'] += 1
            continue
        row = rows.get((*key, guest[key][2]))
        if row is None:
            counts['unmatched_gate'] += 1
            continue
        offset = clock.offset(observed[key])
        if offset is None:
            counts['missing_clock'] += 1
            continue
        counts['paired'] += 1
        yield key, part, row, spans(row, offset, part.cpu_times[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("timings", "events", "stamps", "gate", "start"):
        ap.add_argument(name, type=Path)
    ap.add_argument("--seconds", type=int, required=True)
    ap.add_argument("--target", type=int, nargs=2, default=(2562, 1748))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--deep", action="store_true", help="read 64-word GateBegin records")
    mode.add_argument("--cache", action="store_true", help="read 96-word GateEnd records")
    args = ap.parse_args()
    if args.seconds <= 0 or min(args.target) <= 0:
        ap.error("positive duration and dimensions required")
    start = int(args.start.read_text())
    stop = start + args.seconds*10**9
    with args.timings.open() as stream:
        parts = read_parts(stream, with_cpu=True)
    if not parts or parts[0].start > start or parts[-1].start < stop:
        ap.error("timings do not bracket interval")
    raw = args.events.read_bytes()
    mapping = ownership(raw, parts, start, stop)
    rows = gate_rows(args.gate.read_bytes(), args.deep, args.cache)
    clock = Calibration(args.stamps.read_bytes())
    counts = Counter()
    groups = defaultdict(list)
    target = tuple(args.target)
    for key, part, row, values in samples(parts, mapping, guest_times(raw), clock, rows,
                                          start, stop, counts):
        size = part.passes[0][0]
        if args.cache:
            values = cache_spans(row)
            values["begin_total"] = row[13]-row[12]
        elif args.deep:
            values = begin_spans(row)
            values["begin_total"] = row[13]-row[12]
        if size == target:
            work = cache_counts(row) if args.cache else {}
            print("queue,cb", key, "start_s", f"{(part.start-start)/1e9:.4f}",
                  "waited", row[21], "lane", row[25], "message_bytes", row[24],
                  *(f"{k}={v}" for k, v in work.items()),
                  *(f"{k}={v/1e6:.4f}" for k, v in values.items()))
        if size in (target, (3840, 2160)):
            groups[size].append(values)
    print("coverage", dict(counts))
    if not counts["paired"]:
        ap.error("no matched gate records")
    for size, group in sorted(groups.items()):
        print("first render", size, "n", len(group), "min/median/p95/max ms")
        for name in dict.fromkeys(k for d in group for k in d):
            times = sorted(d[name] for d in group if name in d)
            print(name, *(f"{t/1e6:.4f}" for t in
                          (times[0], median(times), times[len(times)*95//100], times[-1])),
                  "n", len(times))


if __name__ == '__main__':
    main()
