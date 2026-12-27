#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode S12 per-render records. No nearest-time or texture-size joins."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import sys

from buffer_detail import PAGE, RECORD, decode
from buffer_timeline import present_edges


def capture(path):
    """A stopped local file, or the existing per-sample before/after/detail export."""
    if path.is_dir():
        start, end = (PAGE.unpack((path / name).read_bytes())
                      for name in ("before.bin", "after.bin"))
        data = (path / "detail.bin").read_bytes()
        first = start[128]
        if start[0] or start[127] != 1:
            raise ValueError("not a stopped area capture")
    else:
        with path.open("rb") as f:
            end = PAGE.unpack(f.read(PAGE.size))
            first = 0
            if end[128] > 524160:
                raise ValueError("capture capacity exceeded")
            data = f.read(end[128] * RECORD.size)
    if end[0] or end[127] != 1:
        raise ValueError("area gate not enabled or capture still running")
    return decode(data, first, end[128] - first)


def group(events):
    out = defaultdict(list)
    for e in events:
        out[e.v[0]].append(e)
    return out


def pair(x):
    return x >> 32, x & 0xffffffff


def rect(xy, wh):
    return pair(xy) + pair(wh)


def edges(box):
    x, y, w, h = box
    return x, y, x+w, y+h


def area(box):
    return box[2]*box[3]


def scissor_state(events, nops, ndraw):
    """Return raw states, the rectangle chosen for each draw and their bounding box.

    Array state can be replaced before the next draw. An actual draw while
    the state is unknown disqualifies the whole pass, even after replacement.
    """
    active, invalid = "default", None
    sets, draws, boxes = [], [], []
    steps = defaultdict(list)
    for e in events:
        steps[e.v[1]].append(e)
    for pos, rows in sorted(steps.items()):
        e = rows[0]
        if pos >= nops or len({r.kind for r in rows}) != 1:
            raise ValueError("invalid op position")
        if e.kind == 51:
            n = e.v[3]
            if not 1 <= n <= 16 or len(rows) != n or any(
                    r.v[2:5] != (e.v[2], n, i) for i, r in enumerate(rows)):
                raise ValueError("partial scissor array")
            values = [r.v[5:9] for r in rows]
            sets.append((pos, e.v[2], values))
            active = values[0] if n == 1 else "array"
        elif len(rows) != 1:
            raise ValueError("duplicate op")
        elif e.kind == 52:
            draws.append((pos, e.v[2], active))
            if e.v[3] or isinstance(active, str):
                invalid = invalid or (pos, "unbounded-draw" if e.v[3] else active)
            else:
                a, b, c, d = (min(v, 0xffffffff) for v in edges(active))
                if c > a and d > b:
                    boxes.append((a, b, c, d))
        else:
            invalid = invalid or (pos, {1: "non-render", 2: "malformed",
                                        3: "late-store-resolve"}[e.v[3]])
    if len(draws) != ndraw:
        raise ValueError("missing draw")
    union = None
    if boxes:
        x, y, r, b = zip(*boxes)
        union = (min(x), min(y), max(r)-min(x), max(b)-min(y))
    return sets, draws, union, invalid


def classify(draws, union, invalid, hint, mapped, prepared, requested, aligned, full):
    """First full-extent stage. This says nothing about a shader's actual coverage."""
    if mapped != hint:
        return "descriptor-mismatch"
    if invalid and hint:
        return "invalid-hint"
    # An earlier full union stays full even if a later setter invalidates
    # the hint. Attribute the first widening, not the last operation.
    left, top, right, bottom = full[2], full[3], 0, 0
    for pos, _, raw in draws:
        if invalid and pos >= invalid[0]:
            break
        if not isinstance(raw, tuple):
            continue
        x, y, r, b = (min(v, 0xffffffff) for v in edges(raw))
        if x >= r or y >= b:
            continue
        if (x, y) == (0, 0) and r >= full[2] and b >= full[3]:
            return "explicit-full"
        left, top = min(left, x), min(top, y)
        right, bottom = max(right, r), max(bottom, b)
        if (left, top) == (0, 0) and right >= full[2] and bottom >= full[3]:
            return "union-full"
    if invalid:
        return "default-full" if invalid[1] == "default" else "decoder-fallback"
    if not union:
        return "no-bounded-draw"
    if not hint or hint != union:
        return "decoder-fallback"
    if prepared == full:
        return "runtime-fallback"
    if requested == full:
        return "store-fallback"
    return "alignment-full" if aligned == full else "partial"


def full_consumers(sets, draws, invalid, reach):
    """Pair each full scissor with draws that used it, never an overwritten setter.

    This is a wire-level upper bound. In particular an indexed draw can cover
    anything from zero pixels to the entire scissor.
    """
    active = None
    i = 0
    result = []
    for pos, code, box in draws:
        if invalid and pos >= invalid[0]:
            break
        while i < len(sets) and sets[i][0] < pos:
            active = sets[i]
            i += 1
        if (active and active[2] == [box] and isinstance(box, tuple)
                and box[:2] == (0, 0) and box[2] >= reach[2] and box[3] >= reach[3]):
            result.append((active[0], pos, code))
    return result


def inside_wait(start, stop, wait, lo, hi):
    """True only when the whole physical part is inside the wait at both clock bounds."""
    if wait is None or lo > hi or not 0 < start < stop or wait.time < wait.v[1]:
        return None
    if wait.v[1] + hi <= start and stop <= wait.time + lo:
        return True
    if start < wait.v[1] + lo or stop > wait.time + hi:
        return False
    return None


def unique(events, key):
    result = {}
    for e in events:
        ident = key(e)
        if ident in result:
            raise ValueError(f"duplicate identity {ident}")
        result[ident] = e
    return result


def one(index, key):
    hits = index.get(key, ())
    if len(hits) != 1:
        raise ValueError(f"missing or duplicate event for ticket {key}")
    return hits[0]


def detail(wire, tab, linkage):
    tag, chunk, ordinal, target, load, store, colors, n, xy, wh, count, complete = wire.v
    if not complete or tab[56].get(tag):
        raise ValueError("incomplete encoder or trace limit reached")
    in_rt, retired = one(tab[54], tag), one(tab[55], tag)
    if not retired.v[10] or retired.v[9]:
        raise ValueError("failed or truncated GPU capture")
    _, cb, part = linkage.v[:3]
    begin, end = one(tab[20], part), one(tab[21], part)
    if not (begin.v[1] == cb == end.v[1] and end.v[4:6] == retired.v[7:9]):
        raise ValueError("wrong physical submit")
    raw = [e for k in (51, 52, 58) for e in tab[k].get(tag, ())]
    sets, draws, union, invalid = scissor_state(raw, count, n)
    hint = rect(xy, wh) if wh else None
    mapped = rect(*in_rt.v[1:3]) if in_rt.v[10] else None
    reach = (0, 0, *pair(in_rt.v[3]))
    prepared = rect(*in_rt.v[4:6])
    starts = tab[59].get(tag, [])
    areas = [(rect(*e.v[1:3]), rect(*e.v[3:5]), pair(e.v[5]), e.v[6]) for e in starts]
    loads = tab[57].get(tag, [])
    pre = [rect(*e.v[2:4]) for e in loads]
    if (len(pre) != retired.v[3] or sum(map(area, pre)) != retired.v[4] or
            any(e.v[1] != i for i, e in enumerate(loads, 1)) or
            (pre and pre[-1] != rect(*retired.v[1:3]))):
        raise ValueError("inconsistent preload count, area or rectangle")
    if pre and (not areas or pre[0] != areas[0][1]):
        raise ValueError("preload disagrees with Vulkan begin")
    if any(not area(box) or edges(box)[2] > reach[2] or edges(box)[3] > reach[3]
           for box in pre + [s[1] for s in areas]):
        raise ValueError("render area outside target reach")
    requested, aligned, grain, _ = areas[0] if areas else (None, None, None, None)
    reason = (classify(draws, union, invalid, hint, mapped, prepared, requested, aligned, reach)
              if areas else "not-begun")
    return dict(tag=tag, chunk=chunk, ordinal=ordinal, target=target, load=load, store=store,
                colors=colors, part=part, cb=cb, sets=sets, draws=draws, bounded_union=union,
                full_consumers=full_consumers(sets, draws, invalid, reach),
                fallback=invalid, hint=hint, mapped=mapped, reach=reach, prepared=prepared,
                metal_area=pair(in_rt.v[6]), resolving=in_rt.v[7], samples=in_rt.v[8],
                requested=requested, aligned=aligned, granularity=grain, begins=areas,
                preloads=pre, pixels=retired.v[4], interrupts=retired.v[5],
                part_gpu_start=retired.v[7], part_gpu_end=retired.v[8],
                full_preload=any(r == reach for r in pre),
                gpu_ns=None if retired.v[6] == (1 << 64)-1 else retired.v[6], reason=reason)


def render_rows(g, frames=None, errors=None):
    """Require a complete, uniquely ordered command before assigning pass indices."""
    headers = unique(g[49], lambda e: e.v[0])
    unique(g[49], lambda e: e.v[1:3])
    posts = unique(g[4], lambda e: e.v[0])
    tab = {k: group(g[k]) for k in (*range(50, 60), 20, 21)}
    targets = defaultdict(set)
    for e in g[19]:
        targets[e.v[0], e.v[1]].add(e.v[2])
    batches = defaultdict(list)
    for e in g[53]:
        batches[e.v[1]].append(e)
    for cb, header in sorted(headers.items(), key=lambda item: item[1].v[1:3]):
        _, q, seq, expected, malformed = header.v[:5]
        if not expected and not batches[cb] and not malformed:
            continue
        try:
            if (not cb or malformed or len(batches[cb]) != expected or
                    (cb in posts and posts[cb].v[1:3] != (q, seq))):
                raise ValueError("incomplete command or post mismatch")
            passes = []
            for link in batches[cb]:
                tag = link.v[0]
                wire = one(tab[50], tag)
                one(tab[53], tag)
                passes.append(detail(wire, tab, link))
            passes.sort(key=lambda row: (row["chunk"], row["ordinal"]))
            next_ordinal = defaultdict(int)
            for row in passes:
                if row["ordinal"] != next_ordinal[row["chunk"]]:
                    raise ValueError("missing or duplicate local ordinal")
                next_ordinal[row["chunk"]] += 1
        except ValueError as exc:
            if errors is None:
                raise
            errors.append((q, seq, str(exc)))
            continue
        frame = dict((frames or {}).get((q, seq), {}))
        wait_bounds = frame.pop("wait_bounds", (None, 0, 0))
        for i, row in enumerate(passes):
            surface_ids = targets[cb, row["target"]]
            surface = next(iter(surface_ids)) if len(surface_ids) == 1 else None
            shown = frame.get("shown_surface")
            yield dict(queue=q, seq=seq, index=i, surface=surface,
                       is_display=bool(shown == surface) if shown and surface else None,
                       part_inside_wait=inside_wait(row["part_gpu_start"], row["part_gpu_end"],
                                                    *wait_bounds),
                       **frame, **row)


def frame_index(g, batches):
    """Use guest composition intervals and a confirmed, unfiltered present writer."""
    shown = unique(g[36], lambda e: e.v[0])
    presentations = present_edges(g)
    frames = {}
    for b in batches:
        q, first, count = b["queue"], b["first"], b["count"]
        end = first+count-1
        key = presentations.get((q, end), {}).get("present_key")
        for seq in range(first, end+1):
            if (q, seq) in frames:
                raise ValueError("overlapping cycles")
            frames[q, seq] = dict(frame_first=first, command=seq-first+1, present_key=key,
                                  shown_surface=shown[key].v[1] if key in shown else None)
    return frames


def writer_rows(records, frame, queue, reference, command=1):
    """End-align confirmed display writes, without labeling an arbitrary prefix.

    Require the same queue, same presented surface and an identical suffix of
    attachment layouts. Never use a pass number from an unrelated replay.
    """
    def pick(first):
        batch = [r for r in records if r["queue"] == queue and r.get("frame_first") == first
                 and r.get("command") == command]
        if not batch or not all(r.get("present_key") and r.get("shown_surface") for r in batch):
            raise ValueError("unconfirmed present")
        if any(r["colors"] != 1 for r in batch):
            raise ValueError("ambiguous attachment set")
        return batch
    a, b = pick(frame), pick(reference)
    if a[0]["shown_surface"] != b[0]["shown_surface"] or len(a) <= len(b):
        raise ValueError("different surfaces or no additional prefix")
    def layout(r):
        return (r["reach"], r["is_display"], r["colors"], r["load"], r["store"],
                r["samples"], r["resolving"])
    if list(map(layout, a[-len(b):])) != list(map(layout, b)):
        raise ValueError("different suffix")
    return [r for r in a[:-len(b)] if r["is_display"] and r["load"] == r["store"] == 1]


def frame_groups(path, g):
    from buffer_timeline import bound_clock, cycles
    from command_stages import fixed_rate
    from stall_windows import MS, replay, scheduler, threads, trace_data
    uid = int((path/"uid").read_text())
    start, stop, _ = replay((path/"local.input").read_text().splitlines())
    actors = threads(path/"threads", uid)
    _, freq, edges, off = trace_data(path/"run.pf", uid, 0, 1)
    lo, hi = bound_clock(g, edges, off)
    marks, *_ = scheduler(edges, off, actors, start, stop, 8*MS)
    # Independent of the memory-shadow experiment. The latter can have
    # incomplete uses at a sampling boundary even for a complete render.
    timing = defaultdict(list, {k: v for k, v in g.items() if k not in (22, 23, 24, 25)})
    batches = list(cycles(timing, (lo+hi)//2, actors[0], marks))
    frames = frame_index(g, batches)
    posts = unique(g[4], lambda e: e.v[1:3])
    waits = unique(g[7], lambda e: e.v[0])
    parts = defaultdict(list)
    for e in g[21]:
        parts[e.v[1]].append(e.v[4:6])
    for b in batches:
        q, first = b["queue"], b["first"]
        cb1, cb2 = (posts[q, s].v[0] for s in (first, first+1))
        wait = waits.get(cb2) if b["count"] == 3 else None
        spans = parts[cb1] + parts[cb2]
        rate = None
        if parts[cb1] and parts[cb2] and all(0 < a < z for a, z in spans):
            rate = fixed_rate(freq, min(a for a, z in spans), max(z for a, z in spans))
        for seq in range(first, first + b["count"]):
            frames[q, seq].update(first_two_hz=rate, cycle_ms=b["cycle"], wait_ms=b.get("wait"),
                                  wait_bounds=(wait, lo, hi))
    return frames


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--prefix", type=lambda x: int(x, 0), nargs=3,
                        metavar=("QUEUE", "FIRST_SEQ", "REFERENCE_SEQ"))
    args = parser.parse_args()
    g = capture(args.source)
    frames = frame_groups(args.source, g) if (args.source/"run.pf").is_file() else {}
    dropped = []
    output = list(render_rows(g, frames, dropped))
    for q, n, why in dropped:
        print("excluded", q, n, why, file=sys.stderr)
    if args.prefix:
        queue, frame, reference = args.prefix
        output = writer_rows(output, frame, queue, reference)
    if not output:
        sys.exit("no complete area records")
    writer = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for r in output for k in r)))
    writer.writeheader()
    for r in output:
        writer.writerow({k: json.dumps(v, separators=(",", ":")) if isinstance(v, (list, tuple))
                         else v for k, v in r.items()})
