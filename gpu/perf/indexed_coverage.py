#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""S12 first indexed draw. Sample counts include overdraw. Each bound is per draw."""
import argparse
import csv
from pathlib import Path
import sys

from pass_rects import (area, capture, edges, frame_groups, group, pair, rect, render_rows,
                        unique)


def summarize(header, results):
    """Validate the entire disjoint partition before interpreting even a zero."""
    tag, counts, _, xy, wh, flags, mode, n, roi_xy, roi_wh = header.v[:10]
    whole = rect(xy, wh)
    left, top, right, bottom = edges(whole)
    if not (mode in (1, 2, 3, 4) and 1 <= n <= 259 and len(results) == n):
        raise ValueError("missing queries or bad mode")
    if (n == 1) != (mode == 1) or (n > 1 and flags):
        raise ValueError("unexpected spatial measurement")
    boxes, hits, total = [], [], 0
    for i, event in enumerate(results):
        owner, seq, origin, size, count, valid = event.v[:6]
        if (owner, seq, valid) != (tag, i, 1):
            raise ValueError("mismatched or unavailable query")
        x, y, r, b = edges(rect(origin, size))
        if not (left <= x < r <= right and top <= y < b <= bottom):
            raise ValueError("query outside the recorded scissor")
        if any(x < c and a < r and y < d and f < b for a, f, c, d in boxes):
            raise ValueError("overlapping queries")
        boxes.append((x, y, r, b))
        if count:
            hits.append(boxes[-1])
        total += count
    if sum((r-x)*(b-y) for x, y, r, b in boxes) != area(whole):
        raise ValueError("gap in partition")
    out = dict(mode=mode, flags=flags, indices=pair(counts)[0], instances=pair(counts)[1],
               scissor=whole, region=rect(roi_xy, roi_wh), samples=total, bins=n,
               occupied=len(hits), outer=None, exact_x=False, exact_y=False)
    if hits:
        xs, ys, rs, bs = zip(*hits)
        out["outer"] = (min(xs), min(ys), max(rs), max(bs))
        # Occupied cells touching each extreme give independent inside witnesses.
        # Bounding boxes are half-open and never formed from two different draws.
        out["exact_x"] = min(rs) == min(xs)+1 and max(xs) == max(rs)-1
        out["exact_y"] = min(bs) == min(ys)+1 and max(ys) == max(bs)-1
    return out


def aligned_envelope(measurement, later, reach, grain):
    """Offline only. Include every later clip and keep the runtime's tile padding.

    A past sample result cannot justify a future render-area hint. Report nothing if
    we did not establish both axes on this very draw.
    """
    if not (measurement["exact_x"] and measurement["exact_y"]) or measurement["flags"]:
        return None
    x, y, right, bottom = measurement["outer"]
    if not (0 <= x < right <= reach[2] and 0 <= y < bottom <= reach[3]):
        return None
    for clip in later:
        if not isinstance(clip, tuple):
            return None
        a, b, r, d = edges(clip)
        if not (0 <= a < r <= reach[2] and 0 <= b < d <= reach[3]):
            return None
        x, y, right, bottom = min(x, a), min(y, b), max(right, r), max(bottom, d)
    gx, gy = max(64, grain[0]), max(32, grain[1])
    x, y = x // gx * gx, y // gy * gy
    right = min(reach[2], (right + gx - 1) // gx * gx)
    bottom = min(reach[3], (bottom + gy - 1) // gy * gy)
    return x, y, right - x, bottom - y


def measured(g, rows):
    starts = unique(g[60], lambda e: e.v[0])
    bins = group(g[61])
    for row in rows:
        tag = row["tag"]
        if not (row.get("is_display") and row.get("present_key") and tag in starts):
            continue
        d = row["draws"]
        if (len(d) != 3 or row["interrupts"] or row["fallback"]
                or row["full_consumers"] != [(3, 11, 4103)]
                or [(op, code) for op, code, _ in d] != [(11, 4103), (18, 4103), (25, 4103)]
                or row["preloads"] != [row["reach"]] or row["samples"] != 1
                or row["colors"] != 1 or row["resolving"] or row["load"] != 1 or row["store"] != 1):
            continue
        try:
            capture_row = summarize(starts[tag], bins[tag])
        except ValueError as exc:
            print("excluded", tag, exc, file=sys.stderr)
            continue
        candidate = aligned_envelope(capture_row, (d[1][2], d[2][2]), row["reach"], row["granularity"])
        yield dict(queue=row["queue"], first=row["frame_first"], command=row["command"],
                   seq=row["seq"], index=row["index"], tag=tag, surface=row["surface"],
                   part_inside_wait=row["part_inside_wait"], preload_pixels=row["pixels"],
                   offline_area=candidate, offline_pixels=area(candidate) if candidate else None,
                   later_a=d[1][2], later_b=d[2][2], **capture_row)


def analyze(path):
    g = capture(path)
    rejected = []
    rows = render_rows(g, frame_groups(path, g), rejected)
    result = list(measured(g, rows))
    if rejected:
        print("excluded commands", rejected, file=sys.stderr)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    rows = analyze(parser.parse_args().capture)
    if not rows:
        sys.exit("no confirmed indexed measurements")
    writer = csv.DictWriter(sys.stdout, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
