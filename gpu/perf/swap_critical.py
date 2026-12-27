#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit the richer S7trace and S8clock archives separately. Never join them to S9 by time."""

import argparse
from bisect import bisect_left
from collections import Counter
from itertools import accumulate
from pathlib import Path
import re
from statistics import median
import struct

from s9_onset import MS, NS, PERIOD, active_runs, gaps, overlap
from submit_room import align, clock, read
from swap_pressure import covered

QUEUE = 1099511627779
UID = 10274


def unique(rows):
    index = {}
    for k, v in rows:
        if k in index:
            raise ValueError(f"ambiguous key {k}")
        index[k] = v
    return index


def archive(path):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    text = (path / "run.gpu").read_text()
    pf = path / "run.pf"
    offset, freq = clock(pf, 1)
    busy = active_runs(
        (w.start_time_ns, w.end_time_ns, w.total_active_duration_ns)
        for packet in Trace.FromString(pf.read_bytes()).packet
        for e in packet.ftrace_events.event if e.HasField("gpu_work_period")
        for w in [e.gpu_work_period] if w.gpu_id == 0 and w.uid == UID
    )
    frames = unique(
        (int(i), (int(s), *map(int, ts.split(",")), state))
        for s, i, state, ts in re.findall(
            r"gpu-host: frame: op=present surface=\d+ swap_ns=(\d+) wait=0:0 release=0:0 "
            r"seq=(\d+) state=(drawn|pending) result=0 ns=([\d,]+)", text
        )
    )
    writers = unique((int(i), int(seq)) for i, seq in re.findall(
        rf"PGATE push id=(\d+) t=\d+ depth=\d+ raw=\[\({QUEUE}, (\d+)\)\]", text
    ))
    if any(len(f) != 9 or not 0 < f[4] <= f[5] <= f[7] for f in frames.values()):
        raise ValueError("bad FrameTrace payload")
    return text, offset, freq, busy, frames, writers


def idle_parts(parts, idle):
    """Associate only the first recorded GPU work after the beginning of an idle interval."""
    starts = [p.start for p in parts]
    earliest = list(accumulate((p.commit for p in reversed(parts)), min))[::-1]
    last = list(accumulate((p.end for p in parts), max))
    for a, b in idle:
        i = bisect_left(starts, a)
        if i == 0 or i == len(parts) or last[i-1] > a:
            raise ValueError("unbounded gap or recorded work spanning the start")
        yield a, b, parts[i], earliest[i]


def supply(parts, groups, writers, busy, freq, text):
    recording = unique((int(t), int(r)) for t, r in re.findall(
        r"m2v-passes start=(\d+) ns=\d+ truncated=false recording=(\d+)", text
    ))
    first = {g[0].start for seq, g in groups.items() if seq in writers}
    idle = [(a, b) for a, b in gaps(busy, parts[0].start, freq[-1][0]) if b-a >= PERIOD/2]
    rows = list(idle_parts(parts, idle))
    for label, sample in [("all", rows), ("half-to-three-quarters", [
        r for r in rows if r[1]-r[0] < PERIOD*.75
    ])]:
        total = sum(b-a for a, b, _, _ in sample)
        before = sum(max(0, min(b, c)-a) for a, b, _, c in sample)
        record = sum(max(0, min(b, recording[p.start])-a) for a, b, p, _ in sample)
        print(label, "gaps", len(sample), "first_is_writer", sum(p.start in first for _, _, p, _ in sample),
              "commit_after_gap_start", sum(c > a for a, _, _, c in sample),
              "earliest_is_first", sum(c == p.commit for _, _, p, c in sample),
              "record_after_gap_start", sum(recording[p.start] > a for a, _, p, _ in sample),
              "total_ms", total/MS, "before_record_ms", record/MS, "before_commit_ms", before/MS,
              "median_commit_scheduled_ms", median(p.scheduled-p.commit for _, _, p, _ in sample)/MS,
              "first_gpu_stamp_inside", sum(p.start < b for _, b, p, _ in sample))


def earlier(groups, seq, start, stop):
    """A lower bound from older same-queue spans. Require contiguous history back to start."""
    if start >= stop:
        return None
    spans = []
    while seq-1 in groups:
        seq -= 1
        spans.extend((p.start, p.end) for p in groups[seq])
        if groups[seq][0].start <= start:
            return covered(spans, start, stop)
    return None


def wait_slices(post, notified, *events):
    """Clip overlapping stages and late callbacks to the time the caller actually waited."""
    if notified < post:
        raise ValueError("negative wait")
    cuts = list(accumulate([post, *(min(t, notified) for t in events), notified], max))
    return [y-x for x, y in zip(cuts, cuts[1:])]


def replies(parts, groups, text, offset, submitted, frames, writers):
    starts = unique((p.start, p) for p in parts)
    copies = unique((int(i), starts[int(t)]) for i, t in re.findall(
        r"PGATE copy id=(\d+) gpu=Some\(\((\d+), \d+\)\)", text
    ))

    def stamp(kind):
        return unique((int(i), int(t)-offset) for i, t in re.findall(
            rf"PGATE {kind} id=(\d+) t=(\d+)", text
        ))

    ready = unique((int(i), (int(t)-offset, int(seq))) for i, t, seq in re.findall(
        rf"PGATE check id=(\d+) t=(\d+) ready=true fill=None signal=None "
        rf"writers=\[\({QUEUE}, (\d+), false, true, false\)\]", text
    ))
    blocked = {}
    for i, t, seq in re.findall(
        rf"PGATE check id=(\d+) t=(\d+) ready=false fill=None signal=None "
        rf"writers=\[\({QUEUE}, (\d+), false, false, false\)\]", text
    ):
        key = int(i), int(seq)
        at = int(t)-offset
        blocked[key] = min(at, blocked.get(key, at))
    push, draw = stamp("push"), stamp("draw")
    print("frames", len(frames), "drawn with copy", sum(frames[i][-1] == "drawn" for i in copies),
          "notified before copy start", sum(frames[i][-1] == "drawn" and frames[i][5] < p.start
                                            for i, p in copies.items()))
    for state in ("drawn", "pending"):
        slow = [i for i, f in frames.items() if f[-1] == state and f[5]-f[4] > PERIOD*1.5]
        slices, history = [], []
        observed = wait = 0
        for i in slow:
            post, notified = frames[i][4:6]
            seq = writers[i]
            gate, writer = ready[i]
            callback = submitted[seq]
            if writer != seq or gate < callback:
                raise ValueError("unexpected writer or callback order")
            wait += notified - post
            # The item may sit behind an older present before the first failed check.
            first = blocked.get((i, seq), notified)
            observed += max(0, min(callback, notified) - max(post, first))
            if i in copies:
                p = copies[i]
                slices.append(wait_slices(post, notified, push[i], callback, gate,
                                          draw[i], p.commit, p.scheduled))
            if seq not in groups:
                continue
            start = max(post, groups[seq][-1].scheduled)
            stop = min(notified, callback)
            busy = earlier(groups, seq, start, stop)
            if busy is not None:
                history.append((stop-start, busy, i))
        print(state, "slow", len(slow), "blocked_writer", sum((i, writers[i]) in blocked for i in slow),
              "callback_after_wait", sum(submitted[writers[i]] >= frames[i][5] for i in slow),
              "copies", len(slices), "largest_stage_writer", sum(v.index(max(v)) == 1 for v in slices),
              "stage_totals_ms", [round(sum(v)/MS, 3) for v in zip(*slices)])
        print("  checked_writer_ms", observed/MS, "total_ms", wait/MS, "share", observed/wait)
        print("  contiguous", len(history), "interval_ms", sum(a for a, _, _ in history)/MS,
              "older_ms", sum(b for _, b, _ in history)/MS,
              ">=90%", sum(b >= a*.9 for a, b, _ in history))
        if history:
            _, busy, i = max(history, key=lambda r: frames[r[2]][5] - frames[r[2]][4])
            seq = writers[i]
            tail = groups[seq][-1]
            post, notified = frames[i][4:6]
            times = [tail.commit, tail.scheduled, submitted[seq], ready[i][0], draw[i], notified]
            if i in copies:
                times.append(copies[i].start)
            print("  longest matched", i, "writer", seq, "prior_ms", busy/MS,
                  "relative to post: commit scheduled submitted ready draw notified [copy_start]",
                  [round((v-post)/MS, 3) for v in times])


def input_path(path, seconds):
    text, offset, _, busy, frames, writers = archive(path)
    start = int((path / "local.input").read_text().splitlines()[0])
    end = start + seconds*NS
    idle = gaps(busy, start, end)
    taken = unique((int(seq), int(t)-offset) for seq, t in re.findall(
        rf"PGATE taken q={QUEUE} seq=(\d+) t=(\d+)", text
    ))
    events = sorted(r for r in struct.iter_unpack("<8Q", (path / "ring").read_bytes()[64:])
                    if r[0] and start <= r[1] < end + 100*MS)
    stamps = {k: unique((r[3], r) for r in events if r[2] == k) for k in (7, 17)}
    hid = sorted(r[1] for r in events if r[2] == 5)
    requests = sorted((r[1], sid) for sid, r in stamps[7].items() if r[1] < end)
    stats = Counter()
    lag, lead = [], []
    for (x, s), (y, n) in zip(requests, requests[1:]):
        if y-x <= 1.5*PERIOD:
            continue
        a, b = max(overlap(idle, x, y), key=lambda z: z[1]-z[0], default=(x, x))
        if b-a < PERIOD/2:
            continue
        stats["eligible"] += 1
        if s not in stamps[17] or n not in stamps[17]:
            continue
        prev, nxt = (stamps[17][sid][4] for sid in (s, n))
        if prev not in frames or writers.get(nxt) not in taken:
            continue
        if frames[prev][0] != stamps[7][s][4] or stamps[17][n][5] != stamps[7][n][4]:
            raise ValueError("swap identity mismatch")
        seen = taken[writers[nxt]]
        stats["matched"] += 1
        stats["take_after_idle_start"] += seen > a
        stats["previous_host_end_before_idle"] += frames[prev][7] < a
        stats["hid_before_take"] += bisect_left(hid, x) < bisect_left(hid, seen)
        lag.append(seen-a)
        lead.append(y-seen)
    print(path.name, dict(stats), "median_idle_to_take_ms", median(lag)/MS,
          "median_take_to_swap_ms", median(lead)/MS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="local work/next directory")
    root = parser.parse_args().root
    text, offset, freq, busy, frames, writers = archive(root / "s8/writer")
    parts, finished, submitted, direct = read(text, QUEUE, offset, "3408x2272")
    groups = align(parts, finished)
    supply(parts, groups, direct, busy, freq, text)
    replies(parts, groups, text, offset, submitted, frames, writers)
    input_path(root / "s8-gap/localCross", 12)
    input_path(root / "s8-gap/localStock", 22)


if __name__ == "__main__":
    main()
