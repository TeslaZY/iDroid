#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Account GPU time between successive display-sized untagged copy draws.

Supply one boot per file. Check that cb=0 is the display copy in this trace.
These are GPU boundaries, not a substitute for SurfaceFlinger presentation times.
Pass timings include drawing and stalls, and are not isolated copy costs.
"""

import argparse
import re
from collections import Counter
from pathlib import Path
from statistics import mean, median, quantiles

from canvas_delivery import coverage, timing
from composite_versions import decode
from pass_times import PASS


def classify(label, screen):
    match = re.match(r'R(\d+x\d+):', label)
    if not match:
        return 'other'
    size = match[1]
    seed = re.search(r'~P(\d+x\d+)(?=;|$)', label)
    if size == screen:
        if not seed:
            return 'screen_other'
        return 'screen_full' if seed[1] == screen else 'screen_partial'
    return 'offscreen_' + size


def adjacent_loads(body, screen, duration):
    """Observe consecutive full preloads. Never infer encoder fusion safety."""
    previous = None
    for token in body.split():
        row = decode(token, 9) if classify(token, screen) == 'screen_full' else None
        if not row or not row.loads or row.target[2] != 1 or row.elapsed > duration:
            previous = None
            continue
        if previous:
            image, version, owner = previous.target
            if (row.target == (image, version + 1, owner)
                    and previous.elapsed + row.elapsed <= duration):
                yield previous, row
        previous = row


def region_sources(label, screen, region):
    """Full first scissor followed by scissors inside region. No coverage inference."""
    if not label.startswith(f'R{screen}:') or f'~P{screen};' not in label:
        return ()
    draws = label.split(';')[1:]
    if len(draws) < 2 or not draws[0].startswith('0,0,' + screen.replace('x', ',') + ','):
        return ()
    left, top, right, bottom = region
    for draw in draws[1:]:
        rect = re.match(r'(\d+),(\d+),(\d+),(\d+),', draw)
        if not rect:
            return ()
        x, y, end_x, end_y = map(int, rect.groups())
        if not (left <= x < end_x <= right and top <= y < end_y <= bottom):
            return ()
    return tuple(re.findall(r',\d+:(\d+x\d+):', draws[0]))


def copy_waits(copies, buffers, first_end, screen):
    """Clip compositor work to each copy's scheduled-to-start interval.

    Keep the already-running part apart from commands that were scheduled
    but did not start until after the copy was scheduled. Scheduling is
    observed in the runtime and does not establish Vulkan submission order.
    """
    pos = 0
    target = re.compile(rf'(?:^| )R{screen}:[^ #]+/0#\d+:([1-9]\d*)\.\d+\.[123],BGRA8Unorm,')
    source = re.compile(rf',\d+:{screen}:([1-9]\d*)\.\d+\.[123](?=,|;|@)')
    for (scheduled, start, end), body in sorted(copies.items()):
        if scheduled < first_end:
            continue
        while pos < len(buffers) and buffers[pos][1] <= scheduled:
            pos += 1
        # A recorded revision may already refer to a future GPU write. Compare
        # allocation identity only and report whole command buffer overlap.
        images = source.findall(body)
        spans, queued, later, shared = [], [], [], []
        for i in range(pos, len(buffers)):
            a, b, commands, ready = buffers[i]
            if a >= start:
                break
            spans.append((a, b))
            if len(images) == 1 and images[0] in target.findall(commands):
                shared.append((a, b))
            if ready > scheduled:
                later.append((a, b))
            elif a > scheduled:
                queued.append((a, b))
        # Union separately. Categories need not be additive on concurrent queues.
        yield (start - scheduled, end - start, coverage(scheduled, start, spans),
               coverage(scheduled, start, queued), coverage(scheduled, start, later),
               coverage(scheduled, start, shared) if len(images) == 1 else None)


def intervals(lines, screen, compositor, waits=None):
    if compositor == 0:
        raise ValueError('the compositor must be distinct from the display copy')
    copies, buffers = {}, []
    for line in lines:
        row = timing(line)
        if not row:
            continue
        context, start, scheduled, ns, body = row
        if context == 0 and ' cb=0 ' in line:
            passes = PASS.findall(' ' + body)
            if (len(passes) == len(body.split()) == 1
                    and passes[0][0].startswith(f'R{screen}:{screen}+0+0/')
                    and ',RGBA8Unorm,' in passes[0][0] and passes[0][1] != '?'
                    and int(passes[0][1]) <= ns):
                key = scheduled, start, start + ns
                if copies.setdefault(key, body) != body:
                    copies[key] = ''  # conflicting metadata, keep timing only
        if context == compositor:
            buffers.append((start, start + ns, body, scheduled))
    edges = sorted({end for _, _, end in copies})
    buffers.sort()
    if waits is not None and edges:
        waits.extend(copy_waits(copies, buffers, edges[0], screen))
    pos = 0
    for begin, end in zip(edges, edges[1:]):
        while pos < len(buffers) and buffers[pos][1] <= begin:
            pos += 1
        spans, cost, counts = [], Counter(), Counter()
        invalid = False
        for i in range(pos, len(buffers)):
            a, b, body, _ = buffers[i]
            if a >= end:
                break
            if b <= begin:
                continue
            spans.append((a, b))
            # The trace does not give absolute per-pass boundaries. Never
            # assign a crossing command buffer to just one display interval.
            if a < begin or b > end:
                invalid = True
                continue
            passes = PASS.findall(' ' + body)
            if not passes or len(passes) != len(body.split()) or any(t == '?' for _, t in passes) or sum(
                    int(t) for _, t in passes) > b - a:
                invalid = True
                continue
            for label, t in passes:
                category = classify(label, screen)
                cost[category] += int(t)
                counts[category] += 1
        busy = coverage(begin, end, spans)
        if not spans or busy != sum(b - a for a, b in spans):
            invalid = True
        yield end - begin, busy, None if invalid else (counts, cost)


def report(lines, screen, compositor, region=None, *, adjacent=False):
    sources, elapsed = Counter(), 0
    pair_costs = []
    patterns = Counter()
    full = '0,0,' + screen.replace('x', ',') + ','

    def observe():
        nonlocal elapsed
        for line in lines:
            if region or adjacent:
                row = timing(line)
                if adjacent and row and row[0] == compositor:
                    for first, second in adjacent_loads(row[-1], screen, row[3]):
                        pair_costs.append(second.elapsed)
                        if any(draw.startswith(full) for draw in first.draws):
                            patterns['first_has_full_scissor'] += 1
                        if (len(second.draws) == 1 and second.draws[0].startswith(full)
                                and len(second.sources) == 1
                                and second.sources[0][0] != second.target[0]):
                            patterns['second_single_full_other_source'] += 1
                if region and row and row[0] == compositor:
                    for label, ns in PASS.findall(' ' + row[-1]):
                        if ns == '?' or int(ns) > row[3]:
                            continue
                        sizes = region_sources(label, screen, region)
                        if sizes:
                            sources['+'.join(sizes)] += 1
                            elapsed += int(ns)
            yield line

    waits = []
    rows = list(intervals(observe(), screen, compositor, waits))
    if not rows:
        raise ValueError('need at least two display copies')
    valid = [parts for _, _, parts in rows if parts]
    result = dict(intervals=len(rows), complete=len(valid),
                  period_ms=round(mean(t for t, _, _ in rows) / 1e6, 3),
                  compositor_ms=round(mean(t for _, t, _ in rows) / 1e6, 3))
    if waits:
        delays, durations, overlaps, queued, later, shared = zip(*waits)
        # Weight by time spent waiting. Overlapping waits belong to separate
        # copies, so this is not a GPU utilisation percentage.
        result['copy_waits'] = len(waits)
        result['copy_wait_median_ms'] = round(median(delays) / 1e6, 3)
        if len(delays) > 1:
            result['copy_wait_p95_ms'] = round(
                quantiles(delays, n=20, method='inclusive')[-1] / 1e6, 3)
        result['copy_gpu_median_ms'] = round(median(durations) / 1e6, 3)
        if sum(delays):
            result['wait_overlap_pct'] = round(100 * sum(overlaps) / sum(delays), 2)
            result['wait_queued_pct'] = round(100 * sum(queued) / sum(delays), 2)
            result['wait_later_pct'] = round(100 * sum(later) / sum(delays), 2)
        identified = [(d, s) for d, s in zip(delays, shared) if s is not None]
        total = sum(d for d, _ in identified)
        if total:
            result['identified_copies'] = len(identified)
            result['wait_same_image_cb_pct'] = round(
                100 * sum(s for _, s in identified) / total, 2)
    if valid:
        result['median_full_passes'] = median(n['screen_full'] for n, _ in valid)
        total = sum((cost for _, cost in valid), Counter())
        result['mean_pass_ms'] = {k: round(t / len(valid) / 1e6, 3)
                                  for k, t in total.most_common(6)}
    if adjacent:
        result['adjacent_full_loads'] = len(pair_costs)
        if pair_costs:
            result['second_pass_median_ms'] = round(median(pair_costs) / 1e6, 4)
            result['pair_patterns'] = dict(patterns)
    if region:
        # Whole capture, including incomplete edge intervals. Count separately.
        result['region_sources'] = dict(sources)
        result['region_total_ms'] = round(elapsed / 1e6, 3)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screen', required=True)
    parser.add_argument('--compositor', required=True, type=int)
    parser.add_argument('--adjacent', action='store_true',
                        help='count consecutive same-image full preloads within a command buffer')
    parser.add_argument('--region', nargs=4, type=int, metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'))
    parser.add_argument('logs', nargs='+', type=Path)
    args = parser.parse_args()
    for path in args.logs:
        with path.open(errors='replace') as stream:
            print(path.name, report(stream, args.screen, args.compositor, args.region,
                                    adjacent=args.adjacent))
