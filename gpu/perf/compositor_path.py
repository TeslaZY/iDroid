#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""S11-CB: compare consecutive WindowServer submissions inside one swap interval.

Bindings are possible readers, not proof of a texture fetch. Never infer a
Vulkan pass from a Metal attachment or add the nested timing columns.
"""
import argparse
import csv
from collections import defaultdict, namedtuple
from pathlib import Path
import sys

from command_stages import clock_bounds, fixed_rate, read_events, resources, stages
from completion_edges import unique
from stall_windows import MS, replay, scheduler, threads, trace_data


Pass = namedtuple("Pass", "target load store inputs")
SIZE = (3408, 2272)


def inventory(tags):
    """Keep binding order and alias relations. Reject unhandled attachment layouts."""
    _, _, _, _, _, meta = resources(tags, SIZE)
    items = []
    for event in tags:
        v = event.v
        if event.kind == 47:
            if v[2] or v[5] or not v[1]:
                raise ValueError("resolve or multiple color targets")
            items.append(Pass(v[1], v[3], v[4], []))
        elif event.kind == 46 and v[1] in (1, 3):
            if not items:
                raise ValueError("input outside recorded targets")
            items[-1].inputs.append((v[1], v[2]))
    page, = {i.target for i in items if meta[i.target][0] and
             meta[i.target][1:] == (*SIZE, 80) and i.load == i.store == 1}
    return items, meta, page


def signature(items, meta, page):
    """Canonical local ids compare repeated bindings, not bytes or pipeline state."""
    ids = {page: 0}

    def obj(t):
        surface, w, h, fmt = meta[t]
        return (ids.setdefault(t, len(ids)), bool(surface), w, h, fmt)

    return [(obj(p.target), p.load, p.store,
             tuple((kind, obj(t)) for kind, t in p.inputs)) for p in items]


def differences(left, right):
    """Align the end of both command buffers. Return zero-based indices in left.

    Per-target comparisons do not prove the same aliasing across targets.
    Compare the full intervening sequence separately with canonical ids.
    """
    a, b = left[0], right[0]
    n = min(len(a), len(b))
    different = [len(a)-n+i for i, (x, y) in enumerate(zip(a[-n:], b[-n:]))
                 if signature([x], *left[1:]) != signature([y], *right[1:])]
    return different


def page_edges(items, page):
    """Index the latest earlier explicit writer, keeping loads distinct from sampling."""
    last = None
    edges = []
    for i, p in enumerate(items):
        if last is not None and any(t == page for _, t in p.inputs):
            edges.append((last, i))
        if p.target == page:
            last = i
    return edges


def between(first, second):
    """Link first-buffer outputs to their first explicit binds before an overwrite."""
    live = {item.target: i for i, item in enumerate(first[0]) if item.target != first[2]}
    links = []
    for j, item in enumerate(second[0]):
        if item.load != 1:
            live.pop(item.target, None)
        for _, texture in item.inputs:
            if texture in live:
                links.append((live.pop(texture), j))
        live.pop(item.target, None)
    return links


def span_table(events):
    pending, results = {}, defaultdict(list)
    for e in events:
        if e.kind != 44:
            continue
        op, obj, arg, close = e.v[:4]
        k = e.tid, op, obj, arg
        if not close:
            if k in pending:
                raise ValueError("nested timing scope")
            pending[k] = e.time
        elif k in pending:
            results[e.tid, op, obj].append((pending.pop(k), e.time))
    return results


def wake_path(edges, begin, end, main, roles):
    """Find the host client's last unbroken wake -> run -> wake-main path."""
    ready, active = {}, {}
    for t, wake, src, dst, core, state, name in edges:
        if t < begin:
            continue
        if t > end:
            break
        if wake:
            if dst == main and src in active and active[src][3] == core:
                since, running, service, _ = active[src]
                if service == "gpu-service":
                    return since, running, t, core, src
            if roles.get(dst) == "client":
                ready.setdefault(dst, (t, roles.get(src)))
        else:
            active.pop(src, None)
            if dst in ready:
                since, service = ready.pop(dst)
                active[dst] = since, t, service, core
    return None


def occupant(edges, since, running, core):
    """Only attribute the entire wait to one task if no context switch intervened."""
    last = None
    for t, wake, _, dst, cpu, _, name in edges:
        if t >= running:
            break
        if not wake and cpu == core:
            if t > since:
                return None
            last = dst, name
    return last


def compare(folder, uid):
    ev = read_events(folder / 'idroid-s11cb.bin')
    start, stop, _ = replay((folder / 'local.input').read_text().splitlines())
    runs, freq, events, off = trace_data(folder / 'run.pf', uid, 0, 1)
    actors = threads(folder / 'threads', uid)
    main = actors[0]
    low, high = clock_bounds(ev, events, off)
    stamp = (low+high)//2
    marks, _, cpu, _, _, ready = scheduler(events, off, actors, start, stop, 8*MS)
    cycles, _ = stages(ev, stamp, marks, main, cpu, ready, runs, SIZE, freq)
    edges = sorted((t-off, *other) for t, *other in events)
    posts = unique((e for e in ev if e.kind == 42), lambda e: e.v[:2])
    records = unique((e for e in ev if e.kind == 43 and e.v[1] in (1, 7, 8)),
                     lambda e: e.v[:2])
    scopes = span_table(ev)
    tags = defaultdict(list)
    for e in ev:
        if e.kind in (46, 47):
            tags[e.v[0]].append(e)
    for r in cycles:
        if r["posts"] != 3:
            continue
        q, n = r["queue"], r["seq"]
        pair = [posts[q, n+i] for i in range(2)]
        ids = [p.v[2] for p in pair]
        plans = [inventory(tags[obj]) for obj in ids]
        if plans[0][2] != plans[1][2]:
            raise ValueError("two different display pages")
        base = pair[0].time+stamp
        (enter, leave), = scopes[main, 1, ids[1]]
        done = [records[obj, 1] for obj in ids]
        (x1, y1), (x2, y2) = [e.v[6:8] for e in done]
        row = {k: r[k] for k in ('seq', 'cycle', 'lead', 'prep', 'wait', 'resume',
                                   'gpu1', 'gpu2', 'before', 'between', 'residual', 'delivery')}
        row.update(queue=q, page=plans[0][2], rate=fixed_rate(freq, x1, y2),
                   offscreen_links=" ".join(f"{x}>{y}" for x, y in between(*plans)),
                   clock_width_us=(high-low)/1000, wait_in=(enter+stamp-base)/MS,
                   wait_out=(leave+stamp-base)/MS, first_gap=(x1-base)/MS,
                   preposted=(x1-pair[1].time-high)/MS)
        for i, (post, obj, plan) in enumerate(zip(pair, ids, plans), 1):
            items, meta, page = plan
            used = page_edges(items, page)
            (a, b), = scopes[main, 3, obj]
            flag = records[obj, 7].time
            reached = [t for (tid, op, ident), spans in scopes.items()
                       if (op, ident) == (15, obj) for t, _ in spans]
            if len(reached) != 1 or not flag <= post.time <= a <= b:
                raise ValueError("ambiguous submission gate")
            def put(key, value):
                row[key+str(i)] = value
            put("post_ms", (post.time+stamp-base)/MS)
            put("post_bound", (post.time-flag)/MS)
            put("ack", (b-a)/MS)
            # Scope 15 starts at dispatch_group_leave(_submitted), not the GPU end.
            put("after_reached", max(0, b-max(a, reached[0]))/MS)
            put("reached", (reached[0]+stamp-base)/MS)
            put("submitted_record", (records[obj, 8].time+stamp-base)/MS
                if (obj, 8) in records else None)
            put("gpu_in", (done[i-1].v[6]-base)/MS)
            put("gpu_out", (done[i-1].v[7]-base)/MS)
            put("receipt", (done[i-1].time+stamp-base)/MS)
            put("bytes", post.v[3])
            put("targets", len(items))
            put("page_loads", sum(p.target == page and p.load == p.store == 1 for p in items))
            put("sample_passes", len(used))
            put("sources", len({j for j, _ in used}))
            put("explicit_edges", " ".join(f"{x}>{y}" for x, y in used))
            put("same_target", sum(any(t == p.target for _, t in p.inputs) for p in items))
            if i == 1 and len(items) >= 64:
                prefix = items[:-64]
                put("prefix_targets", len(prefix))
                put("prefix_offscreen_texels", sum(meta[p.target][1]*meta[p.target][2]
                                                   for p in prefix if p.target != page))
                put("prefix_page_passes", sum(p.target == page for p in prefix))
                put("prefix_page_readers", sum(j < len(prefix) for _, j in used))
            path = wake_path(edges, a+low, b+high, main, actors[3])
            if path:
                since, ran, wake, core, client = path
                task = occupant(edges, since, ran, core)
                put("client_cpu_wait", (ran-since)/MS)
                put("client_to_main", (wake-ran)/MS)
                put("cpu", core)
                put("client", client)
                put("occupant", task[1] if task else "")
                put("occupant_tid", task[0] if task else "")
        yield row, plans


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--uid", required=True, type=int)
    args = parser.parse_args()
    pairs = list(compare(args.folder, args.uid))
    for r, plans in pairs:
        ref, other = min((p for p in pairs if p[0]["page"] == r["page"] and
                          p[0]["queue"] == r["queue"] and p[0]["rate"] == r["rate"]),
                         key=lambda p: (p[0]["targets1"], -p[0]["seq"]))
        r["reference"] = ref["seq"] if r["rate"] else None
        if r["rate"]:
            for i in (0, 1):
                diff = differences(plans[i], other[i])
                r[f"diff{i+1}"] = " ".join(map(str, diff))
                r[f"extra{i+1}"] = len(plans[i][0])-len(other[i][0])
                if i == 0 and min(len(plans[i][0]), len(other[i][0])) >= 64:
                    r["same_inner_62"] = int(
                        signature(plans[i][0][-63:-1], *plans[i][1:]) ==
                        signature(other[i][0][-63:-1], *other[i][1:]))
    out = csv.DictWriter(sys.stdout, list(dict.fromkeys(k for r, _ in pairs for k in r)))
    out.writeheader()
    out.writerows(r for r, _ in pairs)
