#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Split scheduled-to-GPU time using opt-in Vulkan submission stamps (ns).

The diagnostic runtime appends one ' vk_submit' record to each measured
pass line. Do not substitute the last call of a retry or a multipart batch.
Only classify single-segment work. A presenting buffer can be scheduled
*after* the driver returns, so report it in a separate population.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from completion_passes import read_parts
from guest_submission import Calibration, guest_times, stages
from pass_times import HEADER
from target_bursts import ownership


@dataclass(frozen=True)
class Prefix:
    """Runtime work in front of a Metal CB. Last two fields use GPU tick deltas in ns."""
    uploads: int
    copies: int
    overs: int
    backs: int
    occupancy_bytes: int
    entries: int
    staging_bytes: int
    homes: int
    fills: int
    held: int
    modified: int
    images: int
    handovers: int
    first: int
    lead: int
    duration: int

    def breakdown(self, submit, gpu):
        # Only one runtime command, positively identified at the head of the call,
        # and a measured pair from that same submission. Never infer it from count alone.
        if (not submit.eligible() or submit.members != 1 or submit.commands != 2
                or self.uploads + self.copies + self.handovers != 1
                or self.duration <= 0 or self.first != (2 if self.copies else 1)):
            return None
        return dict(before_prefix=gpu-submit.leave-self.lead, prefix=self.duration,
                    tail=self.lead-self.duration, total=gpu-submit.leave)


@dataclass(frozen=True)
class Submit:
    batch: int
    asked: int
    locked: int
    enter: int
    leave: int
    calls: int
    waits: int
    parts: int
    members: int
    commands: int
    present: int
    segments: int
    prefix: Prefix | None = None

    def eligible(self):
        return self.calls == self.parts == self.segments == 1 and self.commands > 0

    def breakdown(self, scheduled, gpu):
        """Preserve signed intervals. GPU and CPU execution may overlap."""
        if not self.eligible():
            raise ValueError("ambiguous batch")
        return dict(to_batch=self.batch-scheduled, prepare=self.asked-self.batch,
                    queue_lock=self.locked-self.asked, locked_setup=self.enter-self.locked,
                    driver=self.leave-self.enter, after_call=gpu-self.leave,
                    scheduled_to_gpu=gpu-scheduled)


def capture(lines):
    """Read by exact (recording, GPU start, retire) identity, never line order."""
    stamps = {}

    def strip():
        for line in lines:
            base, sep, extra = line.partition(" vk_submit ")
            if sep:
                header = HEADER.search(base)
                # The frame hint can be logged between the timing payload
                # and its newline. Still require all twelve original fields.
                payload = extra.partition("gpu-host: the frame hint:")[0]
                body, has_prefix, raw = payload.partition(" own_vk ")
                fields = body.split()
                if not header or len(fields) != 12 or not all(s.isdecimal() for s in fields):
                    raise ValueError("invalid vk_submit record")
                prefix = None
                if has_prefix:
                    words = raw.split()
                    if (len(words) != 16 or any(not w.isdecimal() for w in words[:14])
                            or not all(w.removeprefix("-").isdecimal() for w in words[14:])
                            or int(words[13]) > 2):
                        raise ValueError("invalid own_vk record")
                    prefix = Prefix(*map(int, words))
                s = Submit(*map(int, fields), prefix=prefix)
                if not (0 < s.batch <= s.asked <= s.locked <= s.enter <= s.leave
                        and s.present in (0, 1) and s.calls and s.members and s.parts):
                    raise ValueError("invalid submit times or counts")
                if "?" not in header.group(1, 2):
                    key = tuple(map(int, header.group(4, 1, 7)))
                    if key in stamps:
                        raise ValueError("duplicate submit identity")
                    stamps[key] = s
            yield base

    parts = read_parts(strip(), with_cpu=True)
    if not stamps:
        raise ValueError("no vk_submit metadata")
    attached = {}
    for i, part in enumerate(parts):
        if part.cpu_times:
            key = part.cpu_times[0], part.start, part.retiring
            if key in stamps:
                attached[i] = stamps[key]
    return parts, attached


def summaries(rows):
    if not rows:
        return
    for name in rows[0]:
        values = sorted(row[name] for row in rows)
        yield name, (min(values), median(values), values[len(values)*95//100], max(values))


def marked(parts, owners, size):
    """First part of the second and third CB after a size marker in the first."""
    first = {}
    marks = set()
    for i, key in owners.items():
        first[key] = min(i, first.get(key, i))
        if any(dim == size for dim, _ in parts[i].passes):
            marks.add(key)
    for q, cb in sorted(marks):
        yield q, cb, [first.get((q, cb+step)) for step in range(3)]


def first_parts(owners, valid, timing):
    """Never substitute a later measured part for a missing first one."""
    first = {}
    for i, key in owners.items():
        first[key] = min(i, first.get(key, i))
    for key, _, values in timing:
        i = first[key]
        if i in valid:
            yield i, valid[i], values


def by_creation(parts, owners, valid, timing):
    """One observation per CB, using only its actual first matched part."""
    for i, s, values in first_parts(owners, valid, timing):
        part = parts[i]
        row = s.breakdown(part.cpu_times[2], part.start)
        row["gpu_gap"] = values["gap"]
        yield (values["begin_after_previous"] >= 0, s.present, s.waits > 0, s.members > 1), row


def prefix_groups(parts, owners, valid, timing):
    """Separate handovers, uploads and copy-ins. Ignore waits and ambiguous pairs."""
    groups = {}
    for i, s, values in first_parts(owners, valid, timing):
        p = s.prefix
        if not p or s.waits:
            continue
        row = p.breakdown(s, parts[i].start)
        if row is not None:
            kind = "upload" if p.uploads else "copy-in" if p.copies else "handover"
            tag = values["begin_after_previous"] >= 0, s.present, kind
            groups.setdefault(tag, []).append(row)
    return groups


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("timings", type=Path)
    ap.add_argument("events", type=Path)
    ap.add_argument("start", type=Path)
    ap.add_argument("--seconds", type=int, required=True)
    ap.add_argument("--target", nargs=2, type=int, default=(1856, 896))
    ap.add_argument("--stamps", type=Path, help="same-run SwapEnd clock samples for guest creation times")
    args = ap.parse_args()
    if args.seconds <= 0 or min(args.target) <= 0:
        ap.error("positive duration and extent required")
    start = int(args.start.read_text())
    end = start + args.seconds * 10**9
    with args.timings.open() as stream:
        parts, stamps = capture(stream)
    if not parts or parts[0].start > start or parts[-1].start < end:
        ap.error("timings do not bracket measurement")
    raw = args.events.read_bytes()
    mapping = ownership(raw, parts, start, end)
    owners, _ = mapping
    indices = [i for i in sorted(owners) if start <= parts[i].start < end]
    valid = {i: stamps[i] for i in indices if i in stamps and stamps[i].eligible()}
    if not valid:
        ap.error("no matched single-call samples")
    print("matched", len(indices), "eligible", len(valid), "without_metadata",
          sum(i not in stamps for i in indices))
    print("present, waits, members, commands", Counter(
        (s.present, s.waits, s.members, s.commands) for s in valid.values()).most_common(10))

    def row(i):
        return valid[i].breakdown(parts[i].cpu_times[2], parts[i].start)

    for present in (0, 1):
        entries = [row(i) for i, s in valid.items() if s.present == present]
        print("present", present, "n", len(entries), "min/median/p95/max ms")
        for name, vals in summaries(entries):
            print(name, *(f"{v/1e6:.4f}" for v in vals))
    if args.stamps:
        clock = Calibration(args.stamps.read_bytes())
        timing = list(stages(parts, mapping, guest_times(raw), clock, tuple(args.target)))
        groups = {}
        for tag, sample in by_creation(parts, owners, valid, timing):
            groups.setdefault(tag, []).append(sample)
        if not groups:
            ap.error("no consecutive buffers with calibrated guest times")
        for tag, entries in sorted(groups.items()):
            print("created_after_end, present, waited, grouped", tag, "n", len(entries))
            for name, vals in summaries(entries):
                print(name, *(f"{v/1e6:.4f}" for v in vals))
        for tag, entries in sorted(prefix_groups(parts, owners, valid, timing).items()):
            print("created_after_end, present, prefix", tag, "n", len(entries))
            for name, vals in summaries(entries):
                print(name, *(f"{v/1e6:.4f}" for v in vals))
    for q, cb, group in marked(parts, owners, tuple(args.target)):
        print("marker", q, cb)
        for step, i in enumerate(group):
            if i not in valid:
                print(step, "unmatched or excluded")
                continue
            s = valid[i]
            print(step, "present", s.present, "waits", s.waits, "members", s.members,
                  *(f"{k}={v/1e6:.4f}" for k, v in row(i).items()))


if __name__ == "__main__":
    main()
