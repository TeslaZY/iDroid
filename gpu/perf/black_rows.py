#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check linear BGRA row pitches against partial blackouts of a bright test page.

Feed tightly packed gray8 frames, cropped to the content origin, on stdin.
Requires an exact 2:1 box reduction on each axis. Frame indices start at zero.
Use a stationary window, no occlusion, and no intentionally black background.
A match describes geometry only. It does not identify the memory or its writer.
"""

import argparse
import sys

import numpy as np


def edges(page, y):
    """Find horizontal drops near a dark band independently of the tested pitch."""
    if y < 5 or y + 1 >= len(page):
        return
    # One black source row halves brightness. Estimate the original luminance
    # from five rows up, rejecting steps that do not have flat sides.
    ref = np.maximum(page[y - 5].astype(float), 45)
    for row in range(y - 3, y + 2):
        levels = np.clip(np.rint(2 * page[row].astype(float) / ref), 0, 2)
        for x in np.flatnonzero(levels[:-1] - levels[1:] == 1) + 1:
            if x < 8 or x + 8 > len(levels):
                continue
            if np.ptp(levels[x - 8:x]) or np.ptp(levels[x:x + 8]):
                continue
            # For a dark suffix the lower source row turns black first.
            yield int(2 * x), 2 * row + int(levels[x])


def samples(frames):
    """Use the first frame of each run of partial blackouts, even if it has no edge."""
    previous = False
    for n, page in enumerate(frames):
        dark = page[:, 20:-20] < 30
        bands = np.flatnonzero(dark.mean(axis=1) > .8)
        partial = bool(len(bands) and .01 < dark.mean() < .96)
        if partial and not previous:
            yield n, tuple(edges(page, int(bands[0])))
        previous = partial


def matches(points, pitch, alignment):
    return any((y * pitch + 4 * x) % alignment == 0 for x, y in points)


def frames(stream, width, height):
    size = width * height
    while data := stream.read(size):
        if len(data) != size:
            raise ValueError("truncated gray8 frame")
        yield np.frombuffer(data, np.uint8).reshape(height, width)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("width", type=int)
    p.add_argument("height", type=int)
    p.add_argument("pitch", nargs="+", type=int, help="candidate bytes per source row")
    p.add_argument("--alignment", type=int, default=4096)
    args = p.parse_args()
    if args.width <= 40 or args.height < 7 or min(args.pitch) < args.width * 8 or args.alignment < 1:
        p.error("invalid geometry, pitch or alignment")
    rows = list(samples(frames(sys.stdin.buffer, args.width, args.height)))
    for n, points in rows:
        print(n, *('%d,%d' % point for point in points))
    for pitch in args.pitch:
        hits = sum(matches(points, pitch, args.alignment) for _, points in rows)
        print(f"pitch={pitch} alignment={args.alignment} runs={hits}/{len(rows)}")


if __name__ == "__main__":
    main()
