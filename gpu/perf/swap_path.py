#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join one guest boot's frame logs to actual panel presentations, keyed by swap."""

import argparse
import math
import re
import statistics
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack

from pass_times import HEADER, PASS, TARGET
from present import presentations

TAKE = re.compile(r"frame take: swap=(\d+) queued_ns=(\d+) waits=(\d+) signals=(\d+) composed=(\d+)\b")
CALLER = re.compile(r"frame caller: swap=(\d+) stage=(begin|end|return) tid=(\d+) ns=(\d+) cpu_ns=(\d+)\b")
HOST = re.compile(
    r"frame: op=(?:present|swap) surface=\d+ swap_ns=(\d+) wait=\d+:\d+ release=\d+:\d+ "
    r"seq=(\d+) state=(\w+) result=(\S+) ns=((?:\d+,){6}\d+) swap=(\d+)\b")
SENT = re.compile(r"frame sent: swap=(\d+) display=(\d+) sure=(\d+) awaited=(\d+) ns=(\d+) period=\d+\b")
FEEDBACK = re.compile(r"frame feedback: swap=(\d+) display=(\d+) timed=(\d+) glass=(\d+)\b")


def insert(table, key, value):
    # Even identical duplicate IDs could be from a second boot. Never pick one.
    table[key] = None if key in table else value


def gpu_spans(lines, target=None):
    """Calibrated buffer spans, never attribute the whole buffer to one render pass."""
    for line in lines:
        m = HEADER.search(line)
        if not m or m[3] != "false" or "?" in m.group(1, 2):
            continue
        start, duration, record, commit, scheduled, retire = map(int, m.group(1, 2, 4, 5, 6, 7))
        if not 0 < record <= commit <= scheduled <= start < start + duration <= retire:
            continue
        if target and not any((size := TARGET.match(label)) and size[1] == target
                              for label, _ in PASS.findall(line, m.end())):
            continue
        yield start, start + duration, scheduled


def overlap(windows, spans):
    """Union of sampled GPU spans inside each phase. No extrapolation from the sample rate."""
    windows = sorted(windows)
    ends = [b for a, b in windows]
    if any(a >= b or (i and a < ends[i-1]) for i, (a, b) in enumerate(windows)):
        raise ValueError("overlapping or empty phase windows")
    result = Counter(windows=len(windows), window_ns=sum(b-a for a, b in windows))
    # Each buffer may span several notices. Scheduled-before is a subset of all.
    cursors = {kind: [a for a, _ in windows] for kind in ("all", "prior")}
    for start, stop, scheduled in sorted(spans):
        for i in range(bisect_right(ends, start), len(windows)):
            a, b = windows[i]
            if a >= stop:
                break
            for kind, cursor in cursors.items():
                if kind == "prior" and scheduled >= a:
                    continue
                left, right = max(start, cursor[i]), min(stop, b)
                if right > left:
                    result[kind + "_windows"] += cursor[i] == a
                    result[kind + "_ns"] += right-left
                    cursor[i] = right
    return result


def caller_times(calls, swap, queued, last_swap):
    """Caller wall time includes preemption. Thread CPU clocks only compare on one tid."""
    start, end, done = (calls.get((swap, stage)) for stage in ("begin", "end", "return"))
    if not (start and end and done and 0 < start[1] <= end[1] <= queued <= done[1]):
        return {}
    row = dict(end_queued=queued-end[1], queued_return=done[1]-queued)

    def measure(name, a, b):
        row[name] = b[1]-a[1]
        if a[0] and a[0] == b[0] and 0 < a[2] <= b[2] and a[1] <= b[1]:
            row[name + "_cpu"] = b[2]-a[2]

    measure("begin_end", start, end)
    measure("end_return", end, done)
    previous = calls.get((last_swap, "return"))
    if previous and previous[1] > 0:
        measure("return_next_begin", previous, start)
    return row


def analyze(kernel, gpu, panel, begin, end, phases=None):
    _, shown = presentations(panel)
    if not shown[0][0] <= begin < end <= shown[-1][0]:
        raise ValueError("panel capture must bracket the measured interval")
    takes, hosts, sends, replies, glass_ids = {}, {}, {}, {}, {}
    sequences, displays, calls = Counter(), Counter(), {}
    for line in kernel:
        if m := TAKE.search(line):
            swap, *fields = map(int, m.groups())
            insert(takes, swap, fields)
        elif m := CALLER.search(line):
            insert(calls, (int(m[1]), m[2]), tuple(map(int, m.group(3, 4, 5))))
    for line in gpu:
        if m := HOST.search(line):
            queued, seq, state, result, stamps, swap = m.groups()
            sequences[int(seq)] += 1
            insert(hosts, int(swap), (int(queued), int(seq), state, result, list(map(int, stamps.split(",")))))
        elif m := SENT.search(line):
            swap, display, sure, awaited, sent = map(int, m.groups())
            displays[display] += 1
            insert(sends, swap, (display, sure, awaited, sent))
        elif m := FEEDBACK.search(line):
            swap, display, timed, glass = map(int, m.groups())
            insert(replies, swap, (display, timed, glass))
            if glass:
                insert(glass_ids, glass, swap)

    stats, samples = Counter(), []
    previous = None
    for index, (glass, ready) in enumerate(shown):
        if not begin <= glass < end:
            continue
        stats["panel"] += 1
        if glass not in glass_ids:
            stats["no_exact_feedback"] += 1
            continue
        swap = glass_ids[glass]
        if not swap or any(swap in t and t[swap] is None for t in (takes, hosts, sends, replies)):
            stats["ambiguous"] += 1
            continue
        if not all(swap in t for t in (takes, hosts, sends)):
            stats["incomplete"] += 1
            continue
        queued, waits, signals, composed = takes[swap]
        host_queued, seq, state, result, stamps = hosts[swap]
        display, sure, awaited, sent = sends[swap]
        feedback_display, timed, _ = replies[swap]
        if sequences[seq] != 1 or displays[display] != 1:
            stats["ambiguous"] += 1
            continue
        if not seq or not display or feedback_display != display or host_queued != queued:
            stats["id_mismatch"] += 1
            continue
        if (sure, awaited, timed, state, result) != (1, 1, 1, "drawn", "0"):
            stats["unconfirmed"] += 1
            continue
        start, _, _, post, notice, _, _ = stamps
        # Sending the acquired image and notifying the producer run concurrently.
        if not (0 < queued <= start and stamps == sorted(stamps) and post <= sent <= glass):
            stats["invalid_clock"] += 1
            continue
        stats["joined"] += 1
        if not (waits or signals or composed):
            stats["eventless_direct"] += 1
        samples.append(dict(queued_host=start-queued, host_post=post-start, post_notice=notice-post,
                            queued_sent=sent-queued, sent_glass=glass-sent, queued_glass=glass-queued))
        if ready is not None:
            samples[-1]["ready_glass"] = glass-ready
        if phases is not None and post < notice:
            phases["post_notice"].append((post, notice))
        # Signed gap between *displayed* pictures. This may include work on
        # unshown frames. A negative value means the producer overlapped the wait.
        last_swap = None
        if previous and previous[0] == index - 1:
            _, last_queued, last_notice, last_swap = previous
            samples[-1]["swap_interval"] = queued-last_queued
            samples[-1]["notice_next_swap"] = queued-last_notice
            stats["queued_before_previous_notice"] += queued < last_notice
            if phases is not None and last_notice < queued:
                phases["notice_next_swap"].append((last_notice, queued))
        if calls:
            caller = caller_times(calls, swap, queued, last_swap)
            samples[-1].update(caller)
            stats["caller_matched"] += bool(caller)
        previous = index, queued, notice, swap
    return stats, samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", help="common path before .input, .kernel, .gpu and .sf")
    parser.add_argument("--seconds", type=int, default=22)
    parser.add_argument("--passes", action="store_true", help="measure overlaps with sampled GPU spans")
    parser.add_argument("--target", help="restrict overlaps to buffers containing this extent, e.g. R3840x2160")
    args = parser.parse_args()
    phases = {"post_notice": [], "notice_next_swap": []} if args.passes or args.target else None
    try:
        with ExitStack() as stack:
            def read(ext):
                return stack.enter_context(open(args.prefix + "." + ext, errors="replace"))
            begin = int(read("input").readline())
            stats, rows = analyze(read("kernel"), read("gpu"), read("sf"), begin, begin + args.seconds * 10**9,
                                  phases)
            if phases:
                spans = list(gpu_spans(read("gpu"), args.target))
                if not spans:
                    parser.error("no matching calibrated GPU samples")
                for name, windows in phases.items():
                    print(name, dict(overlap(windows, spans)))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(dict(stats), f'{stats["panel"]/args.seconds:.3f} panel FPS')
    for name in sorted({k for row in rows for k in row}):
        values = sorted(row[name] / 1e6 for row in rows if name in row)
        p95 = values[math.ceil(.95 * len(values)) - 1]
        print(f"{name} n={len(values)} median={statistics.median(values):.3f} p95={p95:.3f} ms")


if __name__ == "__main__":
    main()
