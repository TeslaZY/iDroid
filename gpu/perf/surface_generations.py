#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bound CPU generation advances between complete gpu-host surface dumps.

Only compare unchanged block sets with an unchanged creation counter.
The first periodic display line may start before the left snapshot. Report
the following lines separately. Neither series measures SurfaceFlinger.
"""

import argparse
import csv
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys


HEADER = re.compile(r"surfaces: (\d+) blocks in place; (\d+) made, "
                    r"(?:\d+ idle hits, )?(\d+) locks, (\d+) downloads")
SURFACE = re.compile(r"surface (\d+): block (0x\w+), (\d+) KiB at (0x\w+), "
                     r"\d+ holders, generation (\d+)")
CLIENT = re.compile(r"client (\d+) \((\d+) WindowServer\): context (\d+), .*wakes (\d+)")
DISPLAY = re.compile(r"the display: (\d+) frames to the app in ([.\d]+) s ")


@dataclass
class Dump:
    line: int
    count: int
    made: int
    locks: int
    downloads: int
    generations: dict = field(default_factory=dict)
    clients: list = field(default_factory=list)
    periods: list = field(default_factory=list)
    valid: bool = True

    def complete(self):
        return (self.valid and self.count > 0 and self.count == len(self.generations)
                and len(self.clients) == 1)


def dumps(lines):
    current = None
    for i, line in enumerate(lines, 1):
        if not line.startswith("gpu-host: "):
            continue
        text = line[len("gpu-host: "):].strip()
        if text.startswith(("wire ", "listening on ", "the display: the app has no surface")):
            current = None
            yield None
            continue
        if text.startswith("surfaces: ") and "blocks in place;" in text:
            if current:
                yield current
            m = HEADER.match(text)
            current = Dump(i, *map(int, m.groups())) if m else None
            if not current:
                yield None
            continue
        if current is None:
            continue
        if m := SURFACE.match(text):
            key = m.groups()[:4]
            if key in current.generations:
                current.valid = False
            current.generations[key] = int(m[5])
        elif m := CLIENT.match(text):
            current.clients.append(tuple(map(int, m.groups())))
        elif m := DISPLAY.match(text):
            if float(m[2]) > 0:
                current.periods.append((int(m[1]), float(m[2])))
    if current:
        yield current


def compare(a, b):
    if not a or not b or not a.complete() or not b.complete():
        return None
    who, other = a.clients[0], b.clients[0]
    if (who[:3] != other[:3] or other[3] < who[3] or a.made != b.made
            or b.locks < a.locks or b.downloads < a.downloads
            or a.generations.keys() != b.generations.keys()):
        return None
    increments = [b.generations[k]-a.generations[k] for k in a.generations]
    if min(increments) < 0:
        return None
    periods = a.periods[1:]
    frames, seconds = sum(n for n, _ in periods), sum(s for _, s in periods)
    return dict(start_line=a.line, end_line=b.line, blocks=a.count,
                advances=sum(increments), changed_blocks=sum(n > 0 for n in increments),
                locks=b.locks-a.locks, downloads=b.downloads-a.downloads,
                wakes=other[3]-who[3], periods=len(periods), frames=frames,
                seconds=round(seconds, 3), host_fps=round(frames/seconds, 2) if seconds else "")


def windows(lines):
    prev = None
    for snap in dumps(lines):
        row = compare(prev, snap)
        if row:
            yield row
        prev = snap


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    with args.file.open(errors="replace") as stream:
        results = list(windows(stream))
    if not results:
        sys.exit("no comparable adjacent snapshots")
    writer = csv.DictWriter(sys.stdout, results[0])
    writer.writeheader()
    writer.writerows(results)
