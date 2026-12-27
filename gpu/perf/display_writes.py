#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recover display dependencies, without inferring scissors from texture sizes."""
import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

from compositor_path import compare, page_edges


def writes(plan, shared_target_count):
    items, meta, page = plan
    end = len(items)-shared_target_count
    if not 0 < end < len(items):
        raise ValueError("expected an additional prefix")
    readers = defaultdict(list)
    for producer, consumer in page_edges(items, page):
        readers[producer].append(consumer)
    slots = [i for i, item in enumerate(items) if item.target == page]
    for i, following in zip(slots, slots[1:]):
        if i >= end:
            break
        p = items[i]
        if (p.load, p.store) != (1, 1):
            raise ValueError("not LOAD + STORE")

        def describe(t):
            surface, width, height, fmt = meta[t]
            return f"{t:#x}/{width}x{height}/f{fmt}/io{surface}"

        yield dict(index=i, page=hex(page), next_write=following,
                   next_load=items[following].load,
                   inputs=" ".join(describe(t) for _, t in p.inputs),
                   possible_readers=" ".join(f"{j}:{describe(items[j].target)}" for j in readers[i]),
                   scissor="unrecorded", render_area="unrecorded", preload_area="unrecorded")


def extra(cycles, seq, reference):
    def find(n):
        row, = [pair for pair in cycles if pair[0]["seq"] == n]
        return row

    a, (slow, _) = find(seq)
    b, (fast, _) = find(reference)
    if not a["rate"] or any(a[k] != b[k] for k in ("queue", "rate", "page")):
        raise ValueError("different queue, rate or display page")
    # Match target order, extent and format only. Inputs/load actions can differ.
    def targets(plan):
        items, meta, page = plan
        return [(p.target == page, meta[p.target][1:]) for p in items]

    size = len(fast[0])
    if targets(slow)[-size:] != targets(fast):
        raise ValueError("cannot align target suffix")
    rows = list(writes(slow, size))
    if len(rows) != a["page_loads1"]-b["page_loads1"]:
        raise ValueError("load count does not reconcile")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--seq", type=int, required=True)
    parser.add_argument("--reference", type=int, required=True)
    args = parser.parse_args()
    selected = extra(list(compare(args.folder, args.uid)), args.seq, args.reference)
    if not selected:
        raise SystemExit("no additional display writes")
    writer = csv.DictWriter(sys.stdout, selected[0])
    writer.writeheader()
    writer.writerows(selected)
