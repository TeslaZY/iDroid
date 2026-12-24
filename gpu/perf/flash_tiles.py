#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Find single-frame dark tiles in an Android screen recording, without exporting images.

A high score is a reason to inspect the original frames. Moving edges, subtitles and
scene cuts can also trigger the detector. Persistent dark regions will not be reported.
"""

import argparse
from collections import deque
from pathlib import Path
import subprocess

import numpy as np


def tiles(gray):
    """Score fixed 16x4 blocks. Ignore incomplete edge blocks."""
    rows, cols = gray.shape
    h, w = rows // 4, cols // 16
    if not h or not w:
        raise ValueError("region must contain at least one 16x4 tile")
    dark = gray[:4*h, :16*w] < 16
    return dark.reshape(h, 4, w, 16).sum(axis=(1, 3)) >= 60


def events(frames, minimum=3):
    """Yield the one-based frame number, tile count and enclosing box, endpoints exclusive."""
    if minimum < 1:
        raise ValueError("tile threshold must be positive")
    older = previous = None
    for n, frame in enumerate(frames, start=1):
        current = tiles(frame)
        if previous is not None and current.shape != previous.shape:
            raise ValueError("video tile grid changed")
        if older is not None:
            changed = previous & ~older & ~current
            count = int(changed.sum())
            if count >= minimum:
                y, x = np.nonzero(changed)
                yield n-1, count, (16*int(x.min()), 4*int(y.min()),
                                   16*(int(x.max())+1), 4*(int(y.max())+1))
        older, previous = previous, current


def compare_region(gray, patch, search):
    """Find same-scale copies inside a disjoint rectangle. This cannot identify a GPU writer."""
    x, y, w, h = patch
    left, top, width, height = search
    for i, j, a, b in (patch, search):
        if min(i, j) < 0 or min(a, b) <= 0 or i+a > gray.shape[1] or j+b > gray.shape[0]:
            raise ValueError("rectangle outside frame")
    if w > width or h > height:
        raise ValueError("patch larger than search area")
    if x < left+width and left < x+w and y < top+height and top < y+h:
        raise ValueError("patch overlaps search area")
    needle = gray[y:y+h, x:x+w].astype(np.int16)
    if needle.min() == needle.max():
        raise ValueError("constant patch has no distinctive features")
    source = gray[top:top+height, left:left+width]
    # Limit temporary arrays even with a wide search. Clip residuals so overlaid text
    # contributes to the error without dominating the entire background.
    windows = np.lib.stride_tricks.sliding_window_view(source, (h, w))
    batch = max(1, 2**20 // (w*h))
    result = {}
    for mode, target in (("upright", needle), ("flip_y", needle[::-1])):
        best = None
        for dy, row in enumerate(windows):
            for start in range(0, len(row), batch):
                errors = np.abs(row[start:start+batch] - target)
                scores = np.minimum(errors, 40).mean(axis=(1, 2))
                dx = int(scores.argmin())
                if best is None or scores[dx] < best[0]:
                    best = (float(scores[dx]), left+start+dx, top+dy,
                            float((errors[dx] <= 12).mean()))
        result[mode] = best
    return result


def stripe_region(gray, region):
    x, y, w, h, threshold, minimum = region
    if min(x, y) < 0 or min(w, h) <= 0 or x+w > gray.shape[1] or y+h > gray.shape[0]:
        raise ValueError("stripe region outside frame")
    if not 1 <= threshold <= 255 or not 1 <= minimum <= max(w, h):
        raise ValueError("invalid stripe threshold or pixel count")
    return gray[y:y+h, x:x+w]


def line_positions(dark, region):
    """Absolute row and column indices meeting the pixel count."""
    x, y, w, h, _, minimum = region
    rows = y + np.flatnonzero(dark.sum(axis=1) >= minimum) if w >= minimum else ()
    cols = x + np.flatnonzero(dark.sum(axis=0) >= minimum) if h >= minimum else ()
    return set(rows), set(cols)


def stripe_positions(gray, region):
    return line_positions(stripe_region(gray, region) < region[4], region)


def stripe_present(gray, region):
    return any(stripe_positions(gray, region))


class Stripe:
    """Track lines common to all hits, excluding frames with no line."""

    def __init__(self, region, drop=None, lag=1):
        if lag < 1 or (lag != 1 and drop is None):
            raise ValueError("a positive stripe lag requires a drop threshold")
        self.region = region
        self.hits = []
        self.fixed = None
        self.drop = drop
        self.lag = lag
        self.history = deque(maxlen=2*lag)

    def add(self, frame):
        if self.drop is None:
            positions = stripe_positions(frame, self.region)
        else:
            # Only the middle frame has both neighbours. Retain the small
            # regions, not the full frames, and avoid unsigned subtraction.
            current = stripe_region(frame, self.region)
            if len(self.history) < 2*self.lag:
                self.history.append(current.copy())
                return
            older, middle = self.history[0], self.history[self.lag]
            self.history.append(current.copy())
            delta = np.minimum(older, current).astype(np.int16) - middle
            positions = line_positions((middle < self.region[4]) & (delta >= self.drop),
                                       self.region)
        self.hits.append(any(positions))
        if self.hits[-1]:
            if self.fixed is None:
                self.fixed = positions
            else:
                for fixed, current in zip(self.fixed, positions):
                    fixed.intersection_update(current)

    def summary(self):
        changes = sum(a != b for a, b in zip(self.hits, self.hits[1:]))
        text = f"stripe={tuple(self.region)} frames={sum(self.hits)} transitions={changes}"
        if self.drop is not None:
            text += f" drop={self.drop} evaluated={len(self.hits)} lag={self.lag}"
        if self.fixed is not None:
            for axis, positions in zip(("row", "column"), self.fixed):
                if positions:
                    text += (f" fixed_{axis}_count={len(positions)}"
                             f" {axis}_min={min(positions)} {axis}_max={max(positions)}")
        return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--min-tiles", type=int, default=3)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compare", type=int, nargs=9,
                        metavar=("FRAME", "X", "Y", "W", "H", "LEFT", "TOP", "WIDTH", "HEIGHT"),
                        help="compare a patch of a one-based frame with a separate search area")
    mode.add_argument("--stripe", type=int, nargs=6, action="append",
                      metavar=("X", "Y", "W", "H", "LEVEL", "MIN"),
                      help="also count frames with at least MIN pixels below LEVEL in any "
                           "one row or column of this region, repeat for more regions")
    parser.add_argument("--stripe-drop", type=int, metavar="D",
                        help="only count stripe pixels at least D levels darker than both "
                             "reference frames (1–255)")
    parser.add_argument("--stripe-lag", type=int, default=1, metavar="N",
                        help="compare with frames N before and after, excluding N at each end")
    args = parser.parse_args()
    if args.stripe_drop is not None and (not args.stripe or not 1 <= args.stripe_drop <= 255):
        parser.error("--stripe-drop requires --stripe and a value from 1 to 255")
    if args.stripe_lag < 1 or (args.stripe_lag != 1 and args.stripe_drop is None):
        parser.error("--stripe-lag must be positive and requires --stripe-drop")
    if args.compare and args.compare[0] < 1:
        parser.error("frame numbers start at one")
    if args.min_tiles < 1:
        parser.error("--min-tiles must be positive")
    # PGM carries each frame's actual dimensions. Passthrough keeps the frame number
    # aligned to separately decoded video even if the frame rate varies.
    select = f"select=eq(n\\,{args.compare[0]-1})," if args.compare else ""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(args.video),
           "-map", "0:v:0", "-vf", select + "format=gray,setpts=N/FRAME_RATE/TB", "-fps_mode", "passthrough"]
    if args.compare:
        cmd.extend(["-frames:v", "1"])
    cmd.extend(["-c:v", "pgm", "-f", "image2pipe", "-"])
    count = 0
    stripes = [Stripe(region, args.stripe_drop, args.stripe_lag) for region in args.stripe or []]

    def decode(stream):
        nonlocal count
        size = None
        while magic := stream.readline():
            if magic != b"P5\n":
                raise ValueError("expected binary PGM")
            width, height = map(int, stream.readline().split())
            if stream.readline() != b"255\n" or width < 16 or height < 4:
                raise ValueError("expected 8-bit grayscale video, at least 16x4")
            if size is not None and size != (width, height):
                raise ValueError("video dimensions changed")
            size = width, height
            raw = stream.read(width * height)
            if len(raw) != width * height:
                raise ValueError("incomplete frame")
            count += 1
            gray = np.frombuffer(raw, dtype=np.uint8).reshape(height, width)
            for stripe in stripes:
                stripe.add(gray)
            yield gray

    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as process:
        try:
            if args.compare:
                selected = list(decode(process.stdout))
            else:
                hits = list(events(decode(process.stdout), args.min_tiles))
        finally:
            process.stdout.close()
        if process.wait() != 0:
            raise SystemExit("video decode failed")
    if args.compare:
        if len(selected) != 1:
            parser.error("selected frame not found")
        try:
            matches = compare_region(selected[0], args.compare[1:5], args.compare[5:])
        except ValueError as error:
            parser.error(str(error))
        for mode, (score, x, y, fraction) in matches.items():
            print(f"{mode} x={x} y={y} clipped_mae={score:.3f} within_12={fraction:.2%}")
        return
    if count < 3:
        raise SystemExit("at least three frames are required")
    if args.stripe_drop is not None and count <= 2*args.stripe_lag:
        raise SystemExit("not enough frames for the selected stripe lag")
    print(f"{count} frames, {len(hits)} candidates at {args.min_tiles} tiles")
    for stripe in stripes:
        print(stripe.summary())
    if len(stripes) > 1:
        simultaneous = sum(all(hits) for hits in zip(*(s.hits for s in stripes)))
        print(f"all_stripes frames={simultaneous}")
    for number, score, box in hits:
        print(f"frame={number} tiles={score} bounds={box}")


if __name__ == "__main__":
    main()
