#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check late takes in serialized macOS S7 records, without predicting an FPS gain.

The host notification gives a lower bound on how long the display thread
remained occupied. Its actual return and front_on_host are not in the ring.
Never use the following writer or the GPU start to select a candidate.
"""
import argparse
import csv
from pathlib import Path
from statistics import median

import swap_pressure as q


def budget(age, previous, current, hz):
    if hz <= 60 or not previous or not current or previous == current:
        return 0
    period = 1_000_000_000 // hz
    return max(0, min(age - period, period))


def analyze(directory, hz):
    with (directory / "swaps.csv").open(newline="") as src:
        records = list(csv.DictReader(src))
    ids = [int(r["swap"]) for r in records]
    rows = dict(zip(ids, records))
    stem = "late" if (directory / "late.ring").is_file() else ""
    tags, stream = q.read_ring((directory / (stem + ".ring" if stem else "ring")).read_bytes(), ids)
    notified, _, _ = q.read_host((directory / ((stem or "run") + ".gpu")).read_text(errors="replace"))
    # Reject incomplete, concurrent or unmodelled sequences before counting.
    paired = {n for _, _, n, *_ in q.replay(stream, tags)}
    origin, = {tags[q.QUEUE][i][1] - q.ns(rows[i]["queued_ms"]) for i in ids}
    eligible = []
    busy = 0
    for p, n in zip(ids, ids[1:]):
        old, new = tags[q.QUEUE][p], tags[q.QUEUE][n]
        take = tags[q.TAKE].get(p)
        if n in paired:
            continue
        q.require(take and take[0] < new[0], "unexpected predecessor")
        post = tags[q.POST][p]
        q.require(post[5:7] == old[4:6] and int(rows[p]["present_id"]) == post[4], "bad generation")
        ack, status = notified[post[4:7]]
        q.require(ack == origin + q.ns(rows[p]["reply_ms"]) and status == rows[p]["reply"],
                  "unmatched notification")
        if ack <= new[1]:
            continue
        busy += 1
        # TAKE is recorded at worker dequeue. Use the actual queued_ns, not
        # the slightly later logging timestamp, to match the C++ age check.
        limit = budget(take[1] - old[4], old[5], new[5], hz)
        if limit:
            gpu = rows[p]["writer_gpu_begin_ms"]
            lead = origin + q.ns(gpu) - new[1] if gpu else None
            eligible.append((p, n, limit, min(limit, ack - new[1]), lead, status))
    return len(ids), busy, eligible


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--hz", type=int, default=120)
    parser.add_argument("--onset-queue", type=int, help="check original S7 writer transitions with Perfetto")
    parser.add_argument("--gpu", type=int, default=1)
    args = parser.parse_args()
    header = "capture,swaps,busy_before_notify,late,not_started_50us,started_50us,pending,budget_us,overlap_us"
    print(header + (",onsets,matched_onsets" if args.onset_queue is not None else ""))
    for d in args.directories:
        count, busy, events = analyze(d, args.hz)
        lead = [e[4] for e in events if e[4] is not None]
        extra = []
        if args.onset_queue is not None:
            from queue_onset import check_ring
            _, transitions = check_ring(d, args.onset_queue, args.gpu, 50_000)
            candidates = {e[1] for e in events}
            extra = [len(transitions), sum(t["swap_id"] in candidates for t in transitions)]
        print(d.name, count, busy, len(events), sum(v > 50_000 for v in lead),
              sum(v < -50_000 for v in lead), sum(e[5] == "pending" for e in events),
              *(round(median(e[k] for e in events) / 1000, 1) if events else "" for k in (2, 3)), *extra, sep=",")


if __name__ == "__main__":
    main()

