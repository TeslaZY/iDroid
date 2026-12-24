#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Locate short runs of a render extent near a long presentation interval.

Use continuous M2V_TRACE_PASSES timings on the same monotonic clock as the
panel. An extent is not an image ID. Part timestamps bound the GPU work,
not individual draws. Temporal association alone does not show causality.
"""
import argparse
from collections import Counter
from pathlib import Path

from completion_flow import ROW
from completion_passes import SCREEN, buffers, read_parts
from display_flow import interval, records
from present import presentations


def groups(parts, size, quiet_ns):
    """Separate bursts at gaps between part starts. Retain multiple hits per part."""
    hits = []
    for p in parts:
        values = [ns for dim, ns in p.passes if dim == size]
        if not values:
            continue
        if hits and p.start - hits[-1][0] >= quiet_ns:
            yield hits
            hits = []
        hits.append((p.start, len(values), sum(values)))
    if hits:
        yield hits


def frame_gaps(trace, display, start, stop):
    if trace is not None:
        slow = []
        counts = interval(trace, display, start, stop-start, slow_pairs=slow)
        return counts["frames"], slow, {seq: trace[1][seq][4] for seq, _ in slow}
    # No callbacks available. Label with presentation times, never synthetic sequence IDs.
    period, frames = display
    if stop <= start or frames[0][0] > start or frames[-1][0] < stop:
        raise ValueError("interval outside display capture")
    times = [t for t, _ in frames if start <= t < stop]
    slow = [(a, b) for a, b in zip(times, times[1:]) if 2*(b-a) > 3*period]
    return len(times), slow, {a: a for a, _ in slow}


def summarize(parts, display, trace, start, stop, size, quiet_ns=100_000_000):
    if min(size) <= 0 or quiet_ns <= 0:
        raise ValueError("positive dimensions and quiet interval required")
    if not parts or parts[0].start > start or parts[-1].start < stop:
        raise ValueError("render timing coverage does not bracket measurement")
    period, _ = display
    count, slow, at = frame_gaps(trace, display, start, stop)
    # Group before filtering. Do not turn a burst cut by a window into a complete one.
    events = []
    for row in groups(parts, size, quiet_ns):
        first, last = row[0][0], row[-1][0]
        if first < start or last >= stop:
            continue
        nearby = [(a, b, at[a] - first) for a, b in slow if 0 <= at[a] - first <= 3*period]
        events.append((first, last, sum(n for _, n, _ in row), sum(t for _, _, t in row), nearby))
    return count, slow, events


def ownership(raw, parts, start, stop):
    """Return only unambiguous split-buffer matches. Never infer an owner from size."""
    matched = buffers(raw, parts, start, stop, with_parts=True)
    owners = {}
    posted = {}
    for key, row in matched:
        if row:
            for index in row["indices"]:
                owners[index] = key
    rows = ROW.iter_unpack(raw)
    next(rows)
    for kind, t, q, _, seq, *_ in rows:
        if kind == 7:
            posted[q, seq] = t if (q, seq) not in posted else None
    return owners, posted


def command_rows(parts, ownership_data, size, spans):
    """One line per CB with matching work in a complete burst, including unmatched totals."""
    owners, posted = ownership_data
    costs = Counter()
    hits = Counter()
    begins = {}
    spans = iter(spans)
    span = next(spans, None)
    for i, part in enumerate(parts):
        while span and part.start > span[1]:
            span = next(spans, None)
        if not span:
            break
        key = owners.get(i)
        begins.setdefault(key, part.start)
        if part.start >= span[0]:
            for dim, ns in part.passes:
                if dim == size:
                    pair = (span[0], key)
                    hits[pair] += 1
                    costs[pair] += ns
    for (first, key), count in hits.items():
        post = posted.get(key)
        offset = begins[key] - post if post else None
        yield first, key, count, costs[first, key], offset


def next_offsets(parts, ownership_data):
    """Measure from the actual last GPU part, not the merged completion timestamp."""
    owners, posted = ownership_data
    first, last = {}, {}
    for i, key in owners.items():
        first[key] = min(first.get(key, i), i)
        last[key] = max(last.get(key, i), i)
    for key, i in last.items():
        q, cb = key
        following = (q, cb+1)
        if following not in first or not posted.get(following):
            continue
        j = first[following]
        end = parts[i].start + parts[i].duration
        # Negative deltas and intervening work are both relevant. Neither this
        # trace nor a lack of samples measures system-wide idle time.
        yield key, (posted[following]-end, parts[j].start-end, max(0, j-i-1))


def window(parts, display, trace, start, stop):
    count, slow, _ = frame_gaps(trace, display, start, stop)
    screen = Counter()
    for part in parts:
        if start <= part.start < stop:
            screen["gpu"] += part.duration
            if not part.passes:
                screen["unclassified"] += 1
            for dim, ns in part.passes:
                if dim == SCREEN:
                    screen["passes"] += 1
                    screen["ns"] += ns
    seconds = (stop - start) / 1e9
    return (f'frames={count} slow={len(slow)} screen_passes={screen["passes"]} '
            f'screen_ms_per_s={screen["ns"]/1e6/seconds:.3f} gpu_ms_per_s={screen["gpu"]/1e6/seconds:.3f} '
            f'unclassified_parts={screen["unclassified"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timings", type=Path)
    parser.add_argument("panel", type=Path, nargs="?")
    parser.add_argument("glass", type=Path)
    parser.add_argument("start", type=Path)
    parser.add_argument("--glass-only", action="store_true", help="omit panel file and use SF timestamps as IDs")
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--completions", type=Path, help="single-client CBPass event capture")
    parser.add_argument("--target", nargs=2, type=int, action="append", metavar=("W", "H"), required=True)
    parser.add_argument("--section", nargs=2, type=int, action="append", metavar=("OFFSET", "SECONDS"))
    args = parser.parse_intermixed_args()
    start = int(args.start.read_text())
    stop = start + args.seconds * 10**9
    with args.timings.open() as f:
        parts = read_parts(f)
    with args.glass.open() as f:
        display = presentations(f)
    if args.glass_only != (args.panel is None):
        parser.error("omit the panel capture only with --glass-only")
    trace = None if args.glass_only else records(args.panel.read_bytes())
    print("gap_labels=glass_ns" if trace is None else "gap_labels=panel_sequence")
    mapping = ownership(args.completions.read_bytes(), parts, start, stop) if args.completions else None
    following = dict(next_offsets(parts, mapping)) if mapping else {}
    for off, seconds in args.section or [(0, args.seconds)]:
        if off < 0 or seconds <= 0 or off + seconds > args.seconds:
            parser.error("section outside measurement")
        a = start + off * 10**9
        b = a + seconds * 10**9
        print(f"offset={off}s", window(parts, display, trace, a, b))
    for dims in args.target:
        size = tuple(dims)
        _, slow, events = summarize(parts, display, trace, start, stop, size)
        related = set()
        for first, last, n, cost, nearby in events:
            related.update((i, j) for i, j, _ in nearby)
            labels = " ".join(f"{i}-{j}@+{d/1e6:.3f}ms" for i, j, d in nearby)
            print(f"{size[0]}x{size[1]} start_s={(first-start)/1e9:.4f} "
                  f"start_span_ms={(last-first)/1e6:.3f} passes={n} cost_ms={cost/1e6:.3f} "
                  f"gaps={labels or '-'}")
        print(f"bursts={len(events)} near_distinct_gaps={len(related)}/{len(slow)}")
        if mapping:
            for first, key, count, cost, offset in command_rows(parts, mapping, size, events):
                owner = f"queue={key[0]} cb={key[1]}" if key else "unmatched"
                delta = f"{offset/1e6:.3f}" if offset is not None else "?"
                suffix = ""
                if key in following:
                    posted, begin, between = following[key]
                    suffix = (f" next_host_minus_last_end_ms={posted/1e6:.3f}"
                              f" next_gpu_minus_last_end_ms={begin/1e6:.3f} intervening_parts={between}")
                print(f"burst_s={(first-start)/1e9:.4f} {owner} passes={count} "
                      f"cost_ms={cost/1e6:.3f} gpu_start_minus_host_observation_ms={delta}{suffix}")


if __name__ == "__main__":
    main()
