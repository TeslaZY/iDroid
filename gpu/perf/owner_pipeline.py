#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Analyze the paired S12 host fixture only, independently from tablet traces."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from statistics import median

from pass_rects import capture, group, one


@dataclass(frozen=True)
class Trial:
    layout: int
    cb: int
    policy: int
    entered: int
    released: int
    returned: int
    completed: int
    pending: int
    ready: int
    waits: int
    blocked: int


def pairs(lines, warm=9):
    """Alternate AB and BA. Discard full cycles, never a single side or a slow pair."""
    data = []
    passed = False
    for line in lines:
        if "test result: ok. 1 passed; 0 failed" in line:
            passed = True
        if "FLOW " not in line:
            continue
        trial = Trial(*map(int, line.split("FLOW ", 1)[1].split()))
        if (min(trial.entered, trial.released, trial.blocked, trial.waits) < 0
                or trial.pending not in (0, 1) or trial.ready not in (0, 1)
                or trial.blocked > trial.returned - trial.entered
                or min(trial.completed, trial.returned) < max(trial.entered, trial.released)
                or trial.policy == 0 and trial.pending):
            raise ValueError("inconsistent task")
        data.append(trial)
    if not passed or len(data) % 2 or warm < 0 or len(data) <= warm * 2:
        raise ValueError("no completed paired comparison")
    if len(set(t.cb for t in data)) != len(data):
        raise ValueError("reused command id")
    result = []
    for i in range(0, len(data), 2):
        a, b = data[i:i + 2]
        index = i // 2
        if (a.layout != index or b.layout != index or
                (a.policy, b.policy) != ((2, 0) if index % 2 else (0, 2))):
            raise ValueError("missing or reordered trial")
        if index >= warm:
            result.append((b, a) if index % 2 else (a, b))
    return result


def wait_sites(lines, rows):
    """Only the timed turn condition inside the resume site. Not wall time or CPU use."""
    sites = {}
    for line in lines:
        if "SITE " not in line:
            continue
        cb, count, duration = map(int, line.split("SITE ", 1)[1].split())
        if cb in sites or min(count, duration) < 0:
            raise ValueError("bad site identity")
        sites[cb] = count, duration
    if not sites:
        return None  # old runs did not measure this separately
    owner_count = total_count = 0
    for pair in rows:
        for trial in pair:
            if trial.cb not in sites:
                raise ValueError("missing site")
            count, duration = sites[trial.cb]
            if (count > trial.waits or duration > trial.blocked or
                    (not trial.pending or not count) and (count or duration)):
                raise ValueError("inconsistent wait location")
            if trial.policy:
                owner_count += count
                total_count += trial.waits
    return owner_count, total_count


def evidence(events, tests):
    """Join the owner's last pass on the two physical parts used by the fixture."""
    table = {k: group(events[k]) for k in (20, 21, 50, 55, 57, 64)}
    commands = defaultdict(list)
    for e in events[53]:
        commands[e.v[1]].append(e)
    out = []
    for t in tests:
        parts = {}
        for e in commands[t.cb]:
            tag, _, part = e.v[:3]
            w = one(table[50], tag)
            chunk, ordinal = w.v[1:3]
            parts.setdefault(chunk, []).append((ordinal, tag, part))
        if set(parts) != {0, 1}:
            raise ValueError("not two chunks")
        submits = []
        for chunk in (0, 1):
            batch = sorted(parts[chunk])
            if [r[0] for r in batch] != list(range(len(batch))):
                raise ValueError("incomplete render ordering")
            part, = {r[2] for r in batch}
            post, done = (one(table[k], part) for k in (20, 21))
            if not post.v[1] == done.v[1] == t.cb:
                raise ValueError("physical submit mismatch")
            submits.append((post.time, part))
        if submits[0] != submits[1] and submits[0][0] >= submits[1][0]:
            raise ValueError("wrong submit order")
        _, tag, _ = max(parts[0])
        retired, load = (one(table[k], tag) for k in (55, 57))
        wh = load.v[3]
        pixels = (wh >> 32) * (wh & 0xffffffff)
        if (not retired.v[10] or retired.v[9] or retired.v[3] != 1 or
                not pixels or pixels != retired.v[4] or not 0 < retired.v[6] < (1 << 64) - 1):
            raise ValueError("invalid area or time")
        hint = bool(table[64].get(tag))
        if hint != (pixels < 3408 * 2272) or pixels > 3408 * 2272:
            raise ValueError("fixture hint and actual preload disagree")
        out.append((pixels, retired.v[6], submits[0] == submits[1]))
    return out


def p95(values):
    return sorted(values)[ceil(len(values) * .95) - 1]


def report(rows):
    s = []
    for col in zip(*rows):
        times = [t.completed for t in col]
        s.append(dict(pairs=len(times), median_ms=median(times)/1e6, p95_ms=p95(times)/1e6,
                      mean_ms=sum(times)/len(times)/1e6,
                      pending=sum(t.pending for t in col), slept=sum(t.waits > 0 for t in col),
                      wait_us=median(t.blocked for t in col)/1e3,
                      owner_us=median(t.returned - t.entered for t in col)/1e3))
    return s, dict(faster=sum(a.completed > b.completed for a, b in rows),
                   wait_added=sum(not a.waits and b.waits > 0 for a, b in rows),
                   wait_removed=sum(a.waits > 0 and not b.waits for a, b in rows),
                   improvement_us=median(a.completed - b.completed for a, b in rows)/1e3,
                   extra_wait_us=median(b.blocked - a.blocked for a, b in rows)/1e3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    base = parser.parse_args().folder
    for prior in (1, 12, 32):
        samples = [(base/f"run{n}_{prior}.log").read_text().splitlines() for n in range(4)]
        sets = [pairs(lines) for lines in samples]
        sites = [wait_sites(lines, rows) for lines, rows in zip(samples, sets)]
        if all(s is not None for s in sites):
            print("resume site vs all candidate waits", tuple(map(sum, zip(*sites))))
        elif any(s is not None for s in sites):
            raise ValueError("mixed instrumentation")
        if any(len(s) != 54 for s in sets):
            raise ValueError("short run")
        print(prior, report(sum(sets, [])))
        print("individual runs", [report(s)[1]["improvement_us"] for s in sets])
        if prior != 1:
            traced = base / f"proof{prior}"
            controls = pairs(traced.with_suffix(".log").read_text().splitlines())
            g = capture(traced.with_suffix(".bin"))
            for c in zip(*controls):
                values = evidence(g, c)
                print("trace", c[0].policy, len(c), sum(v[0] < 3408*2272 for v in values),
                      median(v[1] for v in values) / 1e6, "shared part", sum(x[2] for x in values))
