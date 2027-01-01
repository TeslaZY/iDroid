#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read stopped S12 detail traces. Never assign the same page to two bindings."""

import argparse
import csv
import struct
from collections import Counter, defaultdict, namedtuple
from pathlib import Path

from upload_profile import CHUNK, PAGE, checked_delta

RECORD = struct.Struct("<16Q")
Event = namedtuple("Event", "kind time tid v")
Binding = namedtuple("Binding", "ticket block size before after source obj offset length extra stage flags")
SOURCES = {0: "other", 1: "range-read", 2: "range-write", 3: "buffer-read",
           4: "buffer-write", 5: "buffer-slot", 10: "texture-span", 11: "two-plane",
           12: "empty-span", 13: "no-parent", 14: "expired-parent", 20: "heap", 21: "escaped"}


def read(folder):
    begin, end = ((folder / (x + ".bin")).read_bytes() for x in ("before", "after"))
    counters = checked_delta(begin, end)
    return decode((folder / "detail.bin").read_bytes(), PAGE.unpack(begin)[128],
                  counters[128]), counters


def decode(buf, start, count):
    if not count or start + count > 524160 or len(buf) != RECORD.size * count:
        raise ValueError("empty, overrun or truncated detail trace")
    groups = defaultdict(list)
    for i, (seq, kind, t, tid, *v) in enumerate(RECORD.iter_unpack(buf), start + 1):
        if seq != i or not kind or not t:
            raise ValueError("unpublished or out-of-order ticket")
        groups[kind].append(Event(kind, t, tid, tuple(v)))
    return groups


def by_ticket(events):
    result = {}
    for e in events:
        ticket = e.v[0]
        if not ticket or ticket in result:
            raise ValueError("missing or duplicate use ticket")
        result[ticket] = e.v
    return result


def allocation(rows, size, scanned):
    """Claim only newly reached pages. A part can be shorter than the binding union."""
    if size % CHUNK or scanned % CHUNK or scanned > size:
        raise ValueError("invalid scan")
    prev = 0
    for b in rows:
        if b.size != size or not prev == b.before <= b.after <= size // CHUNK:
            return []
        prev = b.after
    if prev * CHUNK != scanned:
        return []
    return [(b, (b.after-b.before)*CHUNK) for b in rows if b.after > b.before]


def expansion(b):
    """How a *new* registration reaches every page, not a claim about shader reads."""
    if not b.before < b.after or b.after * CHUNK != b.size:
        return ""
    if b.source in (10, 11, 12, 5) and b.flags & 3:
        # For these sites a nonempty, bounded add_span/add_ranges cannot set All
        # except through MAX_RANGES. An earlier All would already cover the copy.
        return "range-overflow"
    if b.source in (13, 14, 20, 21):
        return "unbounded"
    if b.source in (10, 11, 12, 5):
        if b.before:
            return "bounded-union"
        if b.offset == 0 and b.length >= b.size:
            return "bounded-full"
        return "page-rounding"
    return "other"


def binding_details(b):
    """A slot is meaningful only if the corresponding site recorded one."""
    row = dict(site=SOURCES[b.source], resource=b.obj, offset=b.offset, length=b.length,
               before_pages=b.before, after_pages=b.after, full_reason=expansion(b),
               flags=b.flags, stage="", slot="", slot_offset="", access="", width="",
               height="", fmt="", may_write="")
    if b.source == 5:
        stage = {1: "vertex", 2: "fragment", 3: "object", 4: "mesh"}
        row.update(stage=stage.get(b.stage >> 32, "unknown"), slot=b.stage & 0xffffffff,
                   slot_offset=b.extra)
    elif 10 <= b.source <= 14:
        how = {1: "draw", 2: "dispatch", 3: "render", 4: "blit-read", 5: "blit-write"}
        row.update(width=(b.extra >> 20) & 0xfffff, height=b.extra & 0xfffff, fmt=b.extra >> 40,
                   access=how.get(b.stage >> 52, "other"), may_write=(b.stage >> 48) & 1)
        if b.stage & (1 << 47):
            row.update(stage={0: "vertex", 1: "fragment"}.get((b.stage >> 32) & 0x7fff, "unknown"),
                       slot=b.stage & 0xffffffff)
    return row


def bindings(g, counters):
    requests = defaultdict(list)
    for e in g[23]:
        b = Binding(*e.v)
        requests[b.ticket].append(b)
    shapes, classes = by_ticket(g[24]), by_ticket(g[25])
    scans, totals, causes, textures, layouts = set(), Counter(), Counter(), Counter(), Counter()
    for event in g[22]:
        cb, key, block, size, start, changed, scan, writable, named, requested = event.v[:10]
        if key in scans or not key or changed > scan or start > event.time:
            raise ValueError("invalid use")
        scans.add(key)
        totals.update(scanned=scan, changed=changed, requested=requested*CHUNK)
        if not scan:
            continue
        if key not in shapes or key not in classes:
            raise ValueError("missing scan shape")
        _, sid, length, delta, dirty, words, full, first, last, runs, given, spans = shapes[key]
        _, cid, q1, q2, q3, q4, ordinary, written, elapsed, up, up_written = classes[key][:11]
        if not (block == sid == cid and length == scan == ordinary + up
                and delta == changed == written + up_written and full <= words
                and q1 + q2 + q3 + q4 == dirty <= scan // CHUNK and runs <= words
                and 8*full + words-full <= delta <= 8*full + 7*(words-full)
                and delta <= spans <= dirty*CHUNK
                and (not delta or 0 <= first < last <= size)):
            raise ValueError("inconsistent changes or classification")
        if up:
            totals.update(upload=up, mixed=ordinary)
            continue
        totals.update(ordinary=ordinary, stored=written, loop_ns=elapsed, dirty=dirty,
                      q1=q1, q2=q2, q3=q3, q4=q4, words=words, full=full,
                      given=given, runs=runs, spans=spans, touches=1, same=int(not delta),
                      whole=int(scan == size), whole_bytes=scan if scan == size else 0)
        rows = requests[key]
        if any(b.block != block for b in rows):
            raise ValueError("block identity changed")
        assigned = allocation(rows, size, scan)
        if not assigned:
            causes["unattributed"] += scan
        for b, n in assigned:
            source = SOURCES[b.source]
            causes[source] += n
            reason = expansion(b)
            if reason:
                totals["last_pages_" + reason] += n // CHUNK
            layouts[source, size, b.length, b.stage, b.extra if b.source == 5 else 0] += n
            if 10 <= b.source <= 14:
                shape = (b.extra >> 40, (b.extra >> 20) & 0xfffff, b.extra & 0xfffff)
                slot = (b.stage >> 32 & 0x7fff, b.stage & 0xffffffff) if b.stage & (1 << 47) else None
                textures[source, shape, slot, size, b.length] += n
            if b.before and b.after * CHUNK == size:
                totals["expanded"] += n
                totals["expanded_by_" + source] += n
    if sum(causes.values()) != totals["ordinary"]:
        raise ValueError("page attribution mismatch")
    if (totals["changed"], totals["scanned"], totals["ordinary"] + totals["mixed"],
        totals["stored"] + sum(v[7] for v in classes.values() if v[9])) != (
            counters[16], counters[17], counters[32], counters[33]):
        raise ValueError("scan totals disagree with counters")
    return totals, causes, textures, layouts


def use_rows(g):
    """One row per ordinary copy-in. A change belongs to the union, not its last slot.

    The platform's Cmd is a physical submission ticket. Only guest command ids
    emitted by WindowServer can be paired with that process's shadow records.
    Unknown parents and mixed uses stay visible, never infer a match from size.
    """
    def index(events):
        table = {}
        for e in events:
            key = e.v[0]
            if not key or key in table:
                raise ValueError("ambiguous command")
            table[key] = e
        return table

    raw = defaultdict(list)
    for e in g[23]:
        raw[e.v[0]].append(Binding(*e.v))
    parts, posts = index(g[20]), index(g[4])
    shapes, classes = by_ticket(g[24]), by_ticket(g[25])
    references = defaultdict(set)
    residents = {e.v[:3] for e in g[17]}
    for e in g[16]:
        cb, shadow, length, obj, parent, w, h, fmt = e.v[:8]
        if obj:
            references[cb, obj].add((shadow, length, parent, w, h, fmt))
    merged = defaultdict(list)
    for e in g[15]:
        cb, _, shadow, direction, length = e.v[:5]
        if cb and direction == 1:
            merged[cb, shadow, length].append(e)
    for event in g[22]:
        part, key, block, size, start, changed, scan, writable, named, requested = event.v[:10]
        if not scan or classes[key][9]:
            continue
        command = parts.get(part)
        cb = command.v[1] if command else 0
        post = posts.get(cb)
        queue, seq = post.v[1:3] if post else ("", "")
        _, _, _, _, dirty, words, full, first, end, runs, given, spans = shapes[key]
        assigned = allocation(raw[key], size, scan)
        # Only the registration reaching the last page is described. Covering
        # the whole block doesn't mean the last binding needs every byte.
        last = assigned[-1][0] if assigned else None
        values = binding_details(last) if last else dict.fromkeys(
            binding_details(Binding(*(0,)*12)), "")
        matches = set()
        if post and last and last.obj:
            for shadow, length, parent, w, h, fmt in references[cb, last.obj]:
                if 10 <= last.source <= 14:
                    if (w, h, fmt) != (values["width"], values["height"], values["fmt"]):
                        continue
                elif w or h or fmt:
                    continue
                matches.add((shadow, length, parent))
        shadow = length = parent = resident = ""
        if len(matches) == 1:
            candidate, n, ref = next(iter(matches))
            ident = (cb, candidate, n)
            if len(merged[ident]) == 1:
                shadow, length, parent = candidate, n, ref
                resident = int(ident in residents)
        yield dict(queue=queue, seq=seq, cb=cb, part=part, ticket=key, block=block,
                   size=size, scan=scan, requested=requested*CHUNK, named=named,
                   writable=writable, ns=event.time-start, loop_ns=classes[key][8],
                   changed=changed, first=first if changed else "", end=end if changed else "",
                   dirty_pages=dirty, words=words, full_words=full, word_runs=runs,
                   given=given, page_spans=spans, added=assigned[-1][1] if assigned else "",
                   shadow=shadow, shadow_size=length, parent=parent, resident=resident, **values)


def report(folder):
    events, counters = read(folder)
    totals, causes, textures, layouts = bindings(events, counters)
    print(folder.name, dict(totals))
    print("new bytes", causes.most_common())
    print("textures", textures.most_common(8))
    print("buffers", layouts.most_common(8))
    with (folder / "ordinary-uses.csv").open("w", newline="") as out:
        writer = None
        for row in use_rows(events):
            if writer is None:
                writer = csv.DictWriter(out, row)
                writer.writeheader()
            writer.writerow(row)
    for direction in (1, 2):
        rows = [e for e in events[15] if e.v[3] == direction]
        print("guest", direction, len(rows), "scanned", sum(e.v[4] for e in rows),
              "changed", sum(e.v[6] for e in rows), "same", sum(e.v[6] == 0 for e in rows),
              "ms", round(sum(e.time-e.v[1] for e in rows)/1e6, 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    for path in parser.parse_args().folders:
        report(path)
