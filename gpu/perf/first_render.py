#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare queue-local first render markers with display gaps. No frame ownership implied."""
import argparse
from pathlib import Path

from completion_passes import read_parts
from display_flow import records
from guest_submission import Calibration, guest_times, stages
from present import presentations
from target_bursts import frame_gaps, ownership
from vulkan_submit import capture


def leading(parts, mapping, timings, size, start, stop, gap_times, period):
    """Use the first matched part only. Do not shift later CBs across holes or queues."""
    owners, observed = mapping
    first = {}
    for i in sorted(owners):
        first.setdefault(owners[i], i)
    for (q, seq), i in first.items():
        part = parts[i]
        if not part.passes or part.passes[0][0] != size or not start <= part.start < stop:
            continue
        seen = observed.get((q, seq))
        until_record = part.cpu_times[0]-seen if part.cpu_times and seen else None
        nearby = [t for t in gap_times if 0 <= t-part.start <= 3*period]
        following = [timings.get((q, seq+delta)) for delta in range(3)]
        yield (q, seq), part.start, until_record, nearby, following


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ('timings', 'events', 'panel', 'glass', 'start'):
        ap.add_argument(field, type=Path)
    ap.add_argument('--target', type=int, nargs=2, required=True)
    ap.add_argument('--seconds', type=int, required=True)
    ap.add_argument('--stamps', type=Path, help="optional calibrated guest timing capture")
    ap.add_argument('--vk-submit', action='store_true', help="validate and strip Vulkan metadata")
    args = ap.parse_args()
    size = tuple(args.target)
    if args.seconds <= 0 or min(size) <= 0:
        ap.error("positive duration and dimensions required")
    start = int(args.start.read_text())
    stop = start + args.seconds * 10**9
    def plain_lines(stream):
        for line in stream:
            if " vk_submit " in line:
                ap.error("Vulkan timing suffix detected, use --vk-submit")
            yield line

    with args.timings.open() as f:
        parts = capture(f)[0] if args.vk_submit else read_parts(plain_lines(f), with_cpu=True)
    if not parts or parts[0].start > start or parts[-1].start < stop:
        ap.error("render timestamps do not bracket measurement")
    display = presentations(args.glass.read_text().splitlines())
    panel = records(args.panel.read_bytes())
    _, gaps, at = frame_gaps(panel, display, start, stop)
    raw = args.events.read_bytes()
    mapping = ownership(raw, parts, start, stop)
    timings = {}
    if args.stamps:
        clock = Calibration(args.stamps.read_bytes())
        timings = {k: v for k, _, v in stages(parts, mapping, guest_times(raw), clock, size)}

    def ms(n):
        return '?' if n is None else f'{n/1e6:.4f}'

    hits, count = set(), 0
    print('queue cb start_ms observation_to_record_ms gaps_ms begin_minus_previous_end_ms[0,1,2]'
          ' stamp_to_record_ms')
    for (q, seq), t, lag, nearby, group in leading(
            parts, mapping, timings, size, start, stop, at.values(), display[0]):
        hits.update(nearby)
        count += 1
        print(q, seq, ms(t-start), ms(lag), ','.join(ms(x-t) for x in nearby) or '-',
              *(ms(row['begin_after_previous'] if row else None) for row in group),
              ms((group[0] or {}).get('stamp_to_record')))
    print(f'markers={count} near_distinct_gaps={len(hits)}/{len(gaps)}')


if __name__ == '__main__':
    main()
