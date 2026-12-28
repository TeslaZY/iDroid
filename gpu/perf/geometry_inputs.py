#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Explain S12 input decisions by render ticket and draw, never by nearby time."""
import argparse
import csv
from pathlib import Path
import sys

from pass_rects import capture, frame_groups, render_rows
from vertex_rejections import records


LEGACY = ("origin", "heap", "separate-copy", "unmade", "word-range", "no-copy", "block")
REASON = {
    0: "accepted", 1: "unmade", 2: "element-range", 3: "no-copy", 4: "block",
    5: "alignment-or-offset", 6: "storage", 7: "external", 8: "attachment-alias",
    # A read-only sync also initializes the base when shadow_reads is active.
    9: "current-writer", 10: "copy-kind", 11: "base-busy", 12: "base-present",
    15: "backend", 20: "later-chunk", 21: "earlier-draw", 22: "event",
    23: "no-owner-order", 24: "predecessor", 25: "prefix-not-synced",
    26: "unverified-backing", 27: "pending-write-or-alias",
}


def attach(events, draws):
    named = {}
    for r in draws:
        key = r["tag"], r["draw"]
        if key in named:
            raise ValueError("duplicate proof identity")
        named[key] = r
    for e in events:
        tag, draw, role, obj, byte, width, old, why, source, copy, offset, length = e.v
        row = named.get((tag, draw))
        if row is None:  # exports may include other processes and incomplete commands
            continue
        if e.kind != 65 or role > 31 or width not in (2, 4) or not obj:
            raise ValueError("invalid input record")
        if role == 0 and row["index_type"] is not None and width != 2 << row["index_type"]:
            raise ValueError("index width mismatch")
        if why == 0 and (byte + width > length or byte % width or not copy):
            raise ValueError("successful lookup without a valid copy range")
        flags = [name for i, name in enumerate(LEGACY) if old & (1 << i)]
        if old >> len(LEGACY):
            flags.append("unknown-bit")
        yield dict(**row, role="index" if role == 0 else f"slot-{role-1}",
                   object=obj, byte=byte, width=width, legacy="+".join(flags) or "none",
                   decision=REASON.get(why, f"unknown-{why}"), origin=source & 15,
                   heap=(source >> 4) & 1, storage=(source >> 8) & 15,
                   copy_kind=(source >> 16) & 15, copy=copy, block_offset=offset,
                   length=length)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    g = capture(args.capture)
    errors = []
    rows = render_rows(g, frame_groups(args.capture, g), errors)
    found = list(attach(g[65], records(g, rows)))
    if errors:
        print("Excluded commands", errors, file=sys.stderr)
    if not found:
        sys.exit("No matching input records. Source flags cannot be inferred.")
    writer = csv.DictWriter(sys.stdout, list(found[0]))
    writer.writeheader()
    writer.writerows(found)
