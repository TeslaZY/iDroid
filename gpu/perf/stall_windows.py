#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare full GPU work gaps with presentation intervals and scheduler wake-ups.

Input is a local 120 moves/s panel replay, SurfaceFlinger --latency samples and
a Perfetto protobuf trace. Optional scheduler tracing also needs a threads file
(ps -A -T -o UID,PID,TID,COMM), sched_switch and sched_waking with compact_sched
disabled. Never infer a command-buffer number or a fence from scheduler events.
"""

import argparse
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from statistics import median

from present import presentations

MS = 1_000_000
SECOND = 1000 * MS


def replay(lines):
    if len(lines) <= 1 or (len(lines) - 1) % 120:
        raise ValueError("expected whole seconds of 120 moves/s")
    start = int(lines[0])
    times = []
    last = start
    for step, line in enumerate(lines[1:], 1):
        seq, before, after = map(int, line.split())
        if seq != step or not last <= before <= after:
            raise ValueError("out-of-order input")
        times.append(before)
        last = after
    return start, start + len(times) * SECOND // 120, times


def active_periods(periods):
    """Partial occupancy cannot locate a particular interval of idle time."""
    result = []
    for x, y, busy in sorted(periods):
        if y <= x or busy != y - x or (result and result[-1][1] > x):
            raise ValueError("ambiguous GPU work period")
        if result and result[-1][1] == x:
            result[-1] = result[-1][0], y
        else:
            result.append((x, y))
    return result


def gaps(runs, start, end):
    if not runs or runs[0][0] > start or runs[-1][1] < end:
        raise ValueError("GPU work does not cover replay")
    # Exclude the capture edges. Do not split at VSYNC or actual present.
    return [(x, y) for (_, x), (y, _) in zip(runs, runs[1:]) if start <= x < y <= end]


def overlap(runs, x, y):
    return sum(min(b, y) - max(a, x) for a, b in runs if a < y and b > x)


def trace_data(path, uid, gpu, clock_gpu):
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

    delta, freq, periods, events = [], [], [], []
    for packet in Trace.FromString(path.read_bytes()).packet:
        stamps = {c.clock_id: c.timestamp for c in packet.clock_snapshot.clocks}
        if 6 in stamps and 3 in stamps:
            delta.append(stamps[6] - stamps[3])
        f = packet.ftrace_events
        if f.lost_events or (f.event and f.ftrace_clock) or f.HasField("compact_sched"):
            raise ValueError("lost events, unsupported clock or compact scheduler trace")
        if packet.previous_packet_dropped and not packet.first_packet_on_sequence:
            raise ValueError("trace sequence interrupted")
        for e in f.event:
            if e.HasField("gpu_work_period"):
                w = e.gpu_work_period
                if (w.gpu_id, w.uid) == (gpu, uid):
                    periods.append((w.start_time_ns, w.end_time_ns, w.total_active_duration_ns))
            elif e.HasField("gpu_frequency") and e.gpu_frequency.gpu_id == clock_gpu:
                freq.append((e.timestamp, e.gpu_frequency.state))
            elif e.HasField("sched_switch"):
                s = e.sched_switch
                events.append((e.timestamp, False, s.prev_pid, s.next_pid, f.cpu, s.prev_state, s.next_comm))
            elif e.HasField("sched_waking"):
                events.append((e.timestamp, True, e.pid, e.sched_waking.pid, f.cpu, 0, ""))
    if not delta or max(delta) - min(delta) > 1000:
        raise ValueError("missing or unstable BOOTTIME to MONOTONIC offset")
    # The GPU work payload is already MONOTONIC. Only ftrace timestamps need conversion.
    offset = round(median(delta))
    return active_periods(periods), sorted((t-offset, hz) for t, hz in freq), events, offset


def threads(path, uid):
    table = {}
    for line in path.read_text().splitlines():
        owner, pid, tid, name = line.split(None, 3)
        if owner == "UID":
            continue
        if int(owner) == uid:
            table[int(tid)] = int(pid), name.strip("[]")

    def unique(name):
        tid, = [tid for tid, (_, comm) in table.items() if comm == name]
        return tid

    swap = unique("display-swap")
    ws = table[swap][0]
    if table[ws][1] != "WindowServer":
        raise ValueError("expected WindowServer with a display worker")
    submit = unique("m2v-submit")
    host = table[submit][0]
    roles = {}
    for tid, (pid, name) in table.items():
        if pid == ws and name == "WindowServer":
            roles[tid] = "ws"
        if pid == host:
            roles[tid] = "client" if name.startswith("gpu-client-") else name
    return ws, swap, submit, roles


def scheduler(events, offset, actors, start, end, min_wait):
    """Count only uninterrupted wake chains within one continuous sleep.

    An edge A -> B is kept only if B was off CPU when A woke it. Do not
    propagate A's own chain across a switch out, even after preemption.
    """
    ws, swap, submit, roles = actors
    running, stopped, incoming = {}, {}, {}
    ready = []
    cpu = {ws: [], submit: []}
    marks, waits, lanes = [], [], []
    has_wakes = False
    target = ("ws", "ws", "client", "gpu-service", "m2v-complete")
    for stamp, waking, src, dst, core, state, name in sorted(events):
        t = stamp - offset
        if waking:
            has_wakes = True
            if dst not in stopped or dst in incoming:
                continue
            since, prev = stopped[dst]
            if not (prev & 3) or t <= since:
                continue
            caller = running.get(src)
            if not caller or caller[1] != core:
                incoming[dst] = ()
                continue
            if src == ws and dst == swap and start <= t < end:
                marks.append(t)
            # Lanes may be created and retired between snapshots of the thread list.
            role = "lane" if caller[3].startswith("rvg-lane-") else roles.get(src)
            chain = ((t, role),) + caller[2][:len(target)-1]
            incoming[dst] = chain
            if (dst == ws and start <= since and t < end and t-since >= min_wait
                    and tuple(role for _, role in chain) == target and chain[-1][0] >= since):
                waits.append((since, t, chain[-1][0]))
            continue

        prev = running.pop(src, None)
        if src in cpu and prev:
            if prev[1] != core or prev[0] > t:
                raise ValueError("inconsistent CPU accounting")
            cpu[src].append((prev[0], t))
        if src:
            stopped[src] = t, state
        if dst:
            if dst in cpu and dst in running:
                raise ValueError("thread already running")
            sleep = stopped.pop(dst, None)
            chain = incoming.pop(dst, ())
            if dst == ws and sleep:
                if chain:
                    ready.append((chain[0][0], t))
                elif not (sleep[1] & 3):
                    ready.append((sleep[0], t))
            if dst == submit and sleep and chain and chain[0][1] == "lane":
                lanes.append((sleep[0], chain[0][0], t))
            running[dst] = t, core, chain, name
    if not has_wakes:
        raise ValueError("missing sched_waking")
    for slices in cpu.values():
        if not slices or slices[0][0] > start or slices[-1][1] < end:
            raise ValueError("scheduler does not cover replay")
    return marks, waits, cpu[ws], cpu[submit], lanes, ready


def first_lane_wakes(air, lanes):
    """Require one blocked interval spanning the start of each GPU gap."""
    return [(wake-x, scheduled-wake, y-scheduled)
            for x, y in air for since, wake, scheduled in lanes
            if since <= x < wake <= scheduled < y]


def split_intervals(marks, waits):
    """Use only adjacent swap wake-ups enclosing a single complete wait."""
    for a, b in zip(marks, marks[1:]):
        inside = [(x, y) for x, y, _ in waits if a < y and x < b]
        if len(inside) == 1:
            x, y = inside[0]
            if a <= x < y <= b:
                yield (a, x), (x, y), (y, b)


def report_scheduler(air, runs, longest, marks, waits, ws, submit, lanes, ready):
    print("WS -> display-swap wake-ups", len(marks))
    intervals = list(zip(marks, marks[1:]))
    if intervals:
        print("all adjacent swap wakes mean interval / WS CPU (ms)",
              round((marks[-1]-marks[0])/len(intervals)/MS, 3),
              round(overlap(ws, marks[0], marks[-1])/len(intervals)/MS, 3))
    print("wake-ups per long GPU gap", dict(Counter(sum(x <= t < y for t in marks) for x, y in air)))
    if air:
        first = first_lane_wakes(air, lanes)
        print("total long gaps (ms)", round(sum(y-x for x, y in air)/MS, 3))
        print("mean WS / submit CPU per long gap (ms)",
              *(round(sum(overlap(thread, x, y) for x, y in air) / len(air) / MS, 3)
                for thread in (ws, submit)))
        if first:
            print("median gap to lane wake / dispatch / remaining (ms)",
                  *(round(median(col)/MS, 3) for col in zip(*first)),
                  "matched", len(first))
            if len(first) == len(air):
                print("mean pre-wake duration / WS CPU / observed runnable (ms)",
                      round(sum(d for d, _, _ in first)/len(first)/MS, 3),
                      *(round(sum(overlap(slices, x, x+d) for (x, _), (d, _, _) in zip(air, first))
                              /len(first)/MS, 3) for slices in (ws, ready)))
    print("long sleeps ending in completion chain", len(waits))
    print("longest display interval WS CPU / completion sleeps (ms)",
          round(overlap(ws, *longest)/MS, 3),
          round(overlap([(x, y) for x, y, _ in waits], *longest)/MS, 3))
    if waits:
        total = sum(y-x for x, y, _ in waits)
        active = sum(overlap(runs, x, y) for x, y, _ in waits)
        print("median sleep / final wake chain (ms)",
              round(median(y-x for x, y, _ in waits)/MS, 3),
              round(median(y-t for _, y, t in waits)/MS, 3),
              "UID active %", round(active*100/total, 2))
        print("completion wakes inside long gaps", sum(any(x <= t < y for x, y in air) for _, t, _ in waits))
        print("total sleep / overlap with long gaps (ms)", round(total/MS, 3),
              round(sum(overlap(air, x, y) for x, y, _ in waits)/MS, 3))
        cycles = list(split_intervals(marks, waits))
        print("swap wake intervals enclosing exactly one long sleep",
              len(cycles), "of", max(0, len(marks)-1))
        for name, phase in zip(("before", "waiting", "after"), zip(*cycles)):
            spans = [y-x for x, y in phase]
            print(name, "mean wall / WS CPU / UID active / long gaps (ms)",
                  round(sum(spans)/len(spans)/MS, 3),
                  *(round(sum(overlap(s, x, y) for x, y in phase)/len(phase)/MS, 3)
                    for s in (ws, runs, air)))
        if cycles:
            print("above 60 FPS budget: pre-wait WS CPU / whole WS CPU / sleep",
                  sum(overlap(ws, a, x)*60 > SECOND for (a, x), _, _ in cycles),
                  sum(overlap(ws, a, b)*60 > SECOND for (a, _), _, (_, b) in cycles),
                  sum((y-x)*60 > SECOND for _, (x, y), _ in cycles))
        starts = [a for a, _ in runs]
        after = []
        for _, t, _ in waits:
            i = bisect_left(starts, t)
            if i and i < len(runs) and runs[i-1][1] <= t:
                after.append((t, starts[i]))
        if after:
            print("wakes during GPU gaps", len(after), "median to activity (ms)",
                  round(median(y-x for x, y in after)/MS, 3), "with swap wake",
                  sum(any(x <= t < y for t in marks) for x, y in after))


def report(folder, args):
    start, end, moves = replay((folder/"local.input").read_text().splitlines())
    _, pairs = presentations((folder/"run.sf").read_text().splitlines(), allow_period_changes=True)
    shown = [t for t, _ in pairs]
    if not shown or shown[0] > start or shown[-1] < end:
        raise ValueError("display timestamps do not cover replay")
    times = [t for t in shown if start <= t < end]
    if len(times) < 2:
        raise ValueError("too few actual presentations")
    runs, freq, events, offset = trace_data(folder/"run.pf", args.uid, args.gpu, args.freq_gpu)
    idle = gaps(runs, start, end)
    air = [(x, y) for x, y in idle if y-x >= args.gap_ms*MS]
    print(folder.name, "presentations", len(times), "FPS", round(len(times)*SECOND/(end-start), 3))
    a, b = max(zip(times, times[1:]), key=lambda span: span[1]-span[0])
    ready = dict(pairs)[b]
    print("longest display start / end / duration / UID active / long gaps / ready to present (ms)",
          *(round(t/MS, 3) for t in (a-start, b-start, b-a, overlap(runs, a, b), overlap(air, a, b))),
          round((b-ready)/MS, 3) if ready is not None else "unknown")
    print("long GPU gaps", len(air))
    if args.turn_ms is not None:
        near = sum(abs((x-start-args.turn_ms*MS+SECOND//2) % SECOND-SECOND//2) <= 60*MS
                   for x, _ in air)
        print("starts within 60 ms of a turn", near)
    if idle:
        x, y = max(idle, key=lambda span: span[1]-span[0])
        print("longest GPU gap start / end / duration (ms)",
              *(round(t/MS, 3) for t in (x-start, y-start, y-x)),
              "moves", sum(x <= t < y for t in moves))
        print("overlap of the two longest intervals (ms)", round(overlap([(x, y)], a, b)/MS, 3))
        drop = next((t for (_, old), (t, new) in zip(freq, freq[1:]) if x <= t < y and old > new), None)
        print("first observed downclock in longest gap (ms)", round((drop-x)/MS, 3) if drop else "unobserved")
    if events:
        actors = threads(folder/"threads", args.uid)
        report_scheduler(air, runs, (a, b), *scheduler(events, offset, actors, start, end, args.wait_ms*MS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--gpu", type=int, default=0, help="work-period GPU ID")
    parser.add_argument("--freq-gpu", type=int, required=True, help="frequency GPU ID")
    parser.add_argument("--turn-ms", type=int, choices=(0, 500), help="turn phase of a two-second replay")
    parser.add_argument("--gap-ms", type=int, default=20)
    parser.add_argument("--wait-ms", type=int, default=8)
    args = parser.parse_args()
    if min(args.gap_ms, args.wait_ms) < 1:
        parser.error("positive thresholds required")
    for folder in args.captures:
        try:
            report(folder, args)
        except (ValueError, OSError, IndexError) as exc:
            parser.error(f"{folder}: {exc}")


if __name__ == "__main__":
    main()
