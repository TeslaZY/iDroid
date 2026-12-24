#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join one display transaction capture to the exact presentation fence times.

See docs/gpu/xring-o3-stage-preload.md for the test-only record layout. Do not
combine captures from different guest runs or replace missing fence times by
the third column of dumpsys SurfaceFlinger --latency.
"""

import argparse
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import median
from struct import Struct

from completion_flow import Completions
from present import presentations

RECORD = Struct("<8q")
PACE = Struct("<8Q")


def pace_by_sequence(raw, applied):
    """Join the kernel's not-before timestamps only when unique on both sides."""
    if len(raw) % PACE.size:
        raise ValueError("partial pace record")
    kernel = {}
    for entry in PACE.iter_unpack(raw):
        target = entry[5]
        if target:
            kernel[target] = None if target in kernel else entry
    uses = Counter(data[1] for data in applied.values())
    paired = {}
    for seq, (_, target, before, *_) in applied.items():
        entry = kernel.get(target)
        if entry is None or uses[target] != 1:
            continue
        if not (0 < entry[3] <= entry[7] <= before and entry[6]):
            raise ValueError(f"invalid kernel timing for {seq}")
        paired[seq] = entry
    return paired


def pace_counts(pairs, previous, seq, period, group):
    """Classify the two displayed endpoints. Never infer missing intervening swaps."""
    counts = Counter()
    a, b = pairs.get(previous), pairs.get(seq)
    if not a or not b:
        counts[group + "_unpaired"] += 1
        return counts
    counts[group + "_paired"] += 1
    if seq != previous + 1:
        counts[group + "_intervening"] += 1
    if a[1] != b[1]:
        counts[group + "_depth_change"] += 1
    # kernel/commpage.h: guest mach ticks convert to ns at 125/3.
    if b[6] < a[6]:
        counts[group + "_request_reversed"] += 1
    elif (b[6] - a[6]) * 250 > 9 * period:
        counts[group + "_request_gap"] += 1
        if seq != previous + 1:
            counts[group + "_request_gap_intervening"] += 1
        elif 2 * (b[5] - a[5]) > 3 * period:
            counts[group + "_consecutive_request_and_target_gap"] += 1
    if 2 * (b[5] - a[5]) > 3 * period:
        counts[group + "_target_gap"] += 1
    if 2 * (b[3] - a[3]) > 3 * period:
        counts[group + "_enqueue_gap"] += 1
    return counts


def last_post_windows(rows, begin, at):
    """Select the final observed signal before each successful timed wait returned.

    Several workers can take permits concurrently. The last post in the
    observed batch need not be the one that actually woke this thread.
    """
    by_wait = {}
    for kind, code, t, _, end, a, b, _ in rows:
        if kind not in (14, 15, 17, 18, 19):
            continue
        start = a if kind in (15, 17) else b if kind == 18 else t
        group = by_wait.setdefault(start, {})
        group[kind] = None if kind in group else (code, t, end, a, b)
    for start, group in by_wait.items():
        if not all(group.get(k) for k in (14, 15, 17, 18, 19)):
            continue
        result, _, done, _, attempts = group[14]
        poster, when, sent, _, wait_end = group[15]
        acquired, sleep, resumed, _, return_end = group[17]
        pid, post_start, post_end, context, _ = group[18]
        flags, _, check_end, advances, counts = group[19]
        # Same generation, live object, in-range signal, same process,
        # latest sequence. Reject broadcasts and incomplete histories.
        if (result or not attempts or not poster or not pid or pid != context >> 32
                or flags not in (119, 127) or advances != (counts & 0xffffffff) + 1
                or done != wait_end or done != return_end or done != check_end
                or (when, sent) != (post_start, post_end)
                or not start <= sleep <= when <= sent <= resumed <= acquired <= done <= at):
            continue
        if begin < when:
            yield poster, max(begin, sleep), when, resumed


def waker_times(history, windows, raw=b"", posts=None):
    """Clip the waker's recent syscalls to each matched lock wait.

    Each history is a bounded snapshot. A thread can wake several waits,
    carrying a copy of the same call in each. Use both thread and serial.
    Tags describe nested intervals and must not be summed across layers.
    """
    if len(history) % PACE.size:
        raise ValueError("partial waker record")
    layers = {11: "mach", 12: "bsd", 13: "ipc", 14: "sem_result"}
    values = Counter()
    seen = set()
    snapshots = {}
    for row in PACE.iter_unpack(history):
        kind, code, t, tid, finish, _, _, serial = row
        if (tid, serial) not in windows:
            continue
        snapshots.setdefault((tid, serial), []).append(row)
        if kind not in layers:
            continue
        if finish < t:
            raise ValueError("reversed waker call")
        begin, at = windows[tid, serial]
        elapsed = min(at, finish) - max(begin, t)
        if elapsed <= 0:
            continue
        key = (tid, serial, kind, code, t, finish)
        if key in seen:
            raise ValueError("duplicate waker call")
        seen.add(key)
        values[f"waker_{layers[kind]}_{code}"] += elapsed
    for key, rows in snapshots.items():
        for poster, start, when, resumed in last_post_windows(rows, *windows[key]):
            if posts is not None:
                posts.append((poster, start, when))
            values["waker_to_last_post"] += when - start
            values["waker_last_post_to_resume"] += resumed - when
            for kind, sel, t, thread, finish, *_ in PACE.iter_unpack(raw):
                if kind == 9 and thread == poster and sel == 0x107 and start < finish <= when:
                    if t > finish:
                        raise ValueError("reversed completion wait")
                    values["last_poster_wait_completions"] += finish - max(start, t)
    return values


def producer_times(raw, pace, seq, history=b"", posts=None):
    """Time the same producer thread between consecutive submissions, without adding nested calls."""
    if seq not in pace or seq-1 not in pace:
        raise ValueError(f"unpaired producer endpoints for {seq}")
    if len(raw) % PACE.size:
        raise ValueError("partial producer record")
    ends, wakes = {}, {}
    for kind, swap, *data in PACE.iter_unpack(raw):
        if kind == 2:
            if swap in ends:
                raise ValueError(f"duplicate SwapEnd {swap}")
            ends[swap] = data
        elif kind == 8:
            # Anonymous wait serial, not a swap ID. Multiple wakers are ambiguous.
            wakes[swap] = None if swap in wakes else data

    def endpoint(frame):
        swap, _, _, queued, _, _, requested, _ = pace[frame]
        row = ends.get(swap)
        if not row or row[-1] != requested or not 0 < row[0] <= queued:
            raise ValueError(f"missing or inconsistent SwapEnd {swap}")
        return row

    start, tid, cpu, wait, _, _ = endpoint(seq-1)
    end, other, cpu_end, wait_end, _, _ = endpoint(seq)
    if tid != other or not tid or end <= start or not cpu or cpu_end < cpu or wait_end < wait:
        raise ValueError("incomparable producer counters")
    values = {"elapsed": end-start, "running": cpu_end-cpu, "runnable": wait_end-wait}
    wake_windows = {}
    # Wall durations include scheduling. IPC is nested in Mach and reported separately.
    for kind, code, t, thread, finish, result, lock_type, _ in PACE.iter_unpack(raw):
        if kind not in (4, 5, 6, 7) or thread != tid:
            continue
        if finish < t:
            raise ValueError("reversed call interval")
        elapsed = min(finish, end) - max(t, start)
        if kind == 7:
            # Nested in BSD. Split only complete successful waits at entry to
            # a unique matching wake syscall, not at its (possibly later) return.
            if result or not (start <= t < finish <= end):
                continue
            wake = wakes.get(code)
            if wake:
                at, caller, until, count, op, _ = wake
                if (caller and caller != tid and op == lock_type and count == 1
                        and t <= at <= finish and until >= at):
                    if (caller, code) in wake_windows:
                        raise ValueError("duplicate matched lock wait")
                    wake_windows[caller, code] = (t, at)
                    for name, delta in (("to_wake_call", at-t), ("from_wake_call", finish-at)):
                        values[name] = values.get(name, 0) + delta
            continue
        if elapsed > 0:
            name = {4: "mach", 5: "bsd", 6: "ipc"}[kind] + "_" + str(code)
            values[name] = values.get(name, 0) + elapsed
            values[name+"_max"] = max(values.get(name+"_max", 0), elapsed)
    # A call on the waking thread may predate the wait. Its overlap is not
    # additional time, nor proof that the GPU was executing throughout it.
    if wake_windows:
        values.update(waker_times(history, wake_windows, raw, posts))
        for kind, selector, t, thread, finish, *_ in PACE.iter_unpack(raw):
            if kind != 9:
                continue
            for (caller, _), (begin, at) in wake_windows.items():
                if caller != thread:
                    continue
                if finish < t:
                    raise ValueError("reversed host method interval")
                overlap = min(finish, at) - max(t, begin)
                if overlap > 0:
                    name = f"waker_host_{selector:#x}"
                    values[name] = values.get(name, 0) + overlap
    return values


def records(raw):
    """Index apply (1), presented (2), and not latched (3) by link sequence."""
    if len(raw) % RECORD.size:
        raise ValueError("partial transaction record")
    applied, outcomes = {}, {}
    for seq, kind, *data in RECORD.iter_unpack(raw):
        if kind not in (1, 2, 3):
            raise ValueError("unknown record kind")
        target = applied if kind == 1 else outcomes
        if seq in target:
            raise ValueError(f"duplicate record for {seq}")
        target[seq] = (kind, *data)
    return applied, outcomes


def interval(trace, display, start, duration, timings=None, pace=None, slow_pairs=None):
    """Require complete overlapping coverage. No substitution of nearby frames."""
    applied, outcomes = trace
    period, frames = display
    end = start + duration
    if duration <= 0 or frames[0][0] > start or frames[-1][0] < end:
        raise ValueError("interval outside display capture")
    shown = {seq: data for seq, data in outcomes.items()
             if data[0] == 2 and start <= data[4] < end}
    panel = [(g, r) for g, r in frames if start <= g < end]
    if not shown or [shown[k][4] for k in sorted(shown)] != [g for g, _ in panel]:
        raise ValueError("unpaired or reordered presentation")
    counts = Counter(frames=len(shown))
    latency_ready = dict(panel)
    prev = None
    for seq in range(min(shown), max(shown)+1):
        if seq not in applied or seq not in outcomes:
            raise ValueError(f"missing sequence {seq}")
        if outcomes[seq][0] == 3:
            counts["no_latch"] += 1
            continue
        if seq not in shown:
            raise ValueError("out-of-order callback time")
        _, _, signal, latch, glass, _, _ = shown[seq]
        _, _, before, after, _, _, _ = applied[seq]
        if not (0 < latch <= glass and 0 < before <= after):
            raise ValueError("invalid transaction timing")
        if timings is not None and signal > 0:
            timings.append((after-before, signal-before, glass-before, glass-latch))
        if prev is not None:
            last, last_latch, previous = prev
            group = "slow" if (glass-last)*2 > 3*period else "normal"
            counts[group] += 1
            if group == "slow" and slow_pairs is not None:
                slow_pairs.append((previous, seq))
            if pace is not None:
                counts.update(pace_counts(pace, previous, seq, period, group))
            # A comparison to the preceding latch cadence, not a hardware deadline.
            reference = last_latch + period
            if before > reference:
                counts[group+"_submit_after"] += 1
            if signal > 0:
                counts[group+"_measured"] += 1
                if latency_ready[glass] is not None:
                    if signal > latency_ready[glass] + 1_000_000:
                        counts[group+"_ready_early_by_ms"] += 1
                if signal > last + period:
                    counts[group+"_signal_past_refresh"] += 1
                if signal > reference:
                    counts[group+"_signal_after"] += 1
                if signal > latch:
                    counts[group+"_unsignalled_at_latch"] += 1
        prev = glass, latch, seq
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("latency", type=Path)
    parser.add_argument("starts", type=Path, nargs="+", help="one MONOTONIC ns value per file")
    parser.add_argument("--seconds", type=int, default=13)
    parser.add_argument("--pace", type=Path, help="kernel timing records from this same capture")
    parser.add_argument("--stamps", type=Path, help="WindowServer timing records for --seq")
    parser.add_argument("--wake-history", type=Path, help="per-wake timing snapshots from the same run")
    parser.add_argument("--completions", type=Path, help="single-client gpu-host completion events")
    parser.add_argument("--cb-window", type=int, help="sum N consecutive CBs ending at each match")
    parser.add_argument("--control", action="store_true", help="select normal intervals with --seq")
    parser.add_argument("--seq", type=int, action="append", help="inspect a consecutive long interval ending here")
    parser.add_argument("--preceding", action="store_true", help="also inspect the preceding producer interval")
    args = parser.parse_args()
    if args.cb_window is not None and (not args.completions or args.cb_window < 1):
        parser.error("--cb-window requires --completions and a positive count")
    if args.control and not args.seq:
        parser.error("--control requires --seq")
    if args.preceding and not args.seq:
        parser.error("--preceding requires --seq")
    if args.completions and not args.wake_history:
        parser.error("--completions requires --wake-history")
    if args.wake_history and not args.stamps:
        parser.error("--wake-history requires --stamps")
    if (args.stamps or args.seq) and not (args.stamps and args.seq and args.pace):
        parser.error("--stamps, --seq and --pace are required together for producer timing")
    trace = records(args.records.read_bytes())
    pace = pace_by_sequence(args.pace.read_bytes(), trace[0]) if args.pace else None
    display = presentations(args.latency.read_text().splitlines())
    total = Counter()
    timings = []
    slow_pairs = []
    windows = []
    duration = args.seconds * 10**9
    end = 0
    for path in args.starts:
        start = int(path.read_text())
        if start < end:
            parser.error("intervals must be ordered and disjoint")
        total.update(interval(trace, display, start, duration, timings, pace, slow_pairs))
        end = start + duration
        windows.append((start, end))
    for label, n in sorted(total.items()):
        print(label, n)
    if pace is not None:
        print("slow_pairs", " ".join(f"{i}-{j}" for i, j in slow_pairs))
    if args.seq:
        raw = args.stamps.read_bytes()
        history = args.wake_history.read_bytes() if args.wake_history else b""
        completions = Completions(args.completions.read_bytes(), raw) if args.completions else None
        for seq in args.seq:
            if args.control:
                prev, curr = (trace[1].get(i) for i in (seq-1, seq))
                if (not prev or not curr or prev[0] != 2 or curr[0] != 2
                        or not any(lo <= prev[4] < curr[4] < hi for lo, hi in windows)
                        or (seq-1, seq) in slow_pairs):
                    parser.error(f"{seq} does not end a consecutive normal interval in these windows")
            elif (seq-1, seq) not in slow_pairs:
                parser.error(f"{seq} does not end a consecutive long interval in these windows")
            for frame in ([seq-1, seq] if args.preceding else [seq]):
                posts = []
                values = producer_times(raw, pace, frame, history, posts)
                if completions:
                    for post in posts:
                        match = completions.latest(*post)
                        if match and args.cb_window:
                            window = completions.window(match["queue"], match["cb"], args.cb_window)
                            match.update(window or {"cb_window": "unmatched"})
                        detail = " ".join(f"{k}={v}" for k, v in match.items()) if match else "unmatched"
                        print(f"seq={frame} last_poster={post[0]} completion {detail}")
                print(f"seq={frame} ms", " ".join(f"{k}={v/1e6:.3f}" for k, v in sorted(values.items())))
    print("frames_with_signal", len(timings))
    # The acquire fence may already have signalled at submission. Keep signed offsets.
    labels = ("apply", "signal_from_submit", "glass_from_submit", "glass_from_latch")
    for label, values in zip(labels, zip(*timings)):
        p95 = sorted(values)[ceil(.95 * len(values))-1]
        print(f"{label}_ms median={median(values)/1e6:.2f} p95={p95/1e6:.2f}")


if __name__ == "__main__":
    main()
