#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read the paired S12 upload probe's stopped counters and six-second drag records."""

import argparse
import struct
from pathlib import Path

from present import frames


PAGE = struct.Struct("<2048Q")
CHUNK = 4096


def checked_delta(before, after):
    """Reject a partial interval, a reset, or bytes not covered by page attribution."""
    if len(before) != PAGE.size or len(after) != PAGE.size:
        raise ValueError("expected two 16 KiB counter files")
    start, stop = PAGE.unpack(before), PAGE.unpack(after)
    if start[0] or stop[0]:
        raise ValueError("capture was active at a boundary")
    d = [b - a for a, b in zip(start, stop)]
    if min(d) < 0:
        raise ValueError("counter went backwards")
    if not stop[12] or not d[3] or not d[17]:
        raise ValueError("missing WindowServer tags, guest commits or host reads")
    # The host marks application uploads, WindowServer uploads and mixed pages
    # separately. Reconcile with the independent totals at the commit and merge sites.
    for first, total in ((32, 16), (48, 18)):
        buckets = range(first, first + 16, 4)
        if any(d[i] % CHUNK or d[i + 1] > d[i] for i in buckets):
            raise ValueError("invalid byte count for a page class")
        if (sum(d[i] for i in buckets), sum(d[i + 1] for i in buckets)) != (d[total + 1], d[total]):
            raise ValueError("page classes disagree with original copy counters")
    return d


def drag_frames(path):
    samples = (path / "local.input").read_text().splitlines()
    if len(samples) != 721:
        raise ValueError("expected a start time and 720 input samples")
    start = int(samples[0])
    end = start + 6_000_000_000
    last = start
    for index, row in enumerate(samples[1:], 1):
        seq, down, up = map(int, row.split())
        if seq != index or not last <= down <= up:
            raise ValueError("input is missing or unordered")
        last = up
    _, shown = frames((path / "run.sf").read_text().splitlines(), allow_period_changes=True)
    if not shown or shown[0] > start or shown[-1] < end:
        raise ValueError("presentation history does not cover the drag")
    return sum(start <= ns < end for ns in shown)


def summarize(d, count):
    """Return distinct quantities. Guest shadow bytes can overlap host bytes."""
    if not count:
        raise ValueError("no frames presented")
    # Each group contains bytes scanned, bytes stored, and measured page-loop ns.
    def both(index):
        return d[index] + d[index + 16]

    def uploads(index):
        return both(index + 4) + both(index + 8)

    return dict(frames=count, guest_puts=d[2], guest_put_bytes=d[1], guest_shadow_bytes=d[4],
                scan=d[17] + d[19], stored=d[16] + d[18], mixed_scan=both(44),
                upload_scan=uploads(32), upload_stored=uploads(33),
                upload_ns=uploads(34), other_scan=both(32), other_stored=both(33),
                other_ns=both(34), mixed_ns=both(46))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    paths = parser.parse_args().captures
    if len({p.resolve() for p in paths}) != len(paths):
        parser.error("duplicate capture")
    total = [0] * 2048
    shown = 0
    for path in paths:
        d = checked_delta((path / "before.bin").read_bytes(), (path / "after.bin").read_bytes())
        n = drag_frames(path)
        print(path.name, summarize(d, n))
        total = [a + b for a, b in zip(total, d)]
        shown += n
    print("total", summarize(total, shown))


if __name__ == "__main__":
    main()
