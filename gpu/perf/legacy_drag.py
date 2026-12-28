#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the S8 input-to-HID portion only. A swap's preceding RX is not its cause."""
import argparse
from collections import defaultdict
import csv
from pathlib import Path
import struct
import sys


def ring_events(path, ids):
    # The earlier physical/ring ends before its capture window.
    ring = path/('late.ring' if path.name == 'physical' else 'ring')
    buf = ring.read_bytes()
    if len(buf) != 1 << 22:
        raise ValueError('not a complete S8 ring')
    n, = struct.unpack_from('<Q', buf, 8)
    low = max(1, n-(len(buf)//64-1)+1)
    by_input = {k: [] for k in ids}
    for slot, row in enumerate(struct.iter_unpack('<8Q', buf[64:])):
        ticket, _, kind, key, *_ = row
        if not ticket or kind not in (1, 2, 3, 5) or key not in by_input:
            continue
        if not low <= ticket <= n or (ticket-1) % (len(buf)//64-1) != slot:
            raise ValueError('unpublished or overwritten event')
        by_input[key].append(row)
    return by_input


def tails(path):
    """Return consecutive writer observations, never consumer head positions."""
    with (path/'input.csv').open() as f:
        ids = [int(r['id']) for r in csv.DictReader(f)]
    if len(ids) < 2 or any(b != a+1 for a,b in zip(ids,ids[1:])):
        raise ValueError('need a continuous input sequence')
    for rows in ring_events(path, ids).values():
        rows.sort()
        if [e[2] for e in rows] != [1, 2, 3, 5] or rows[0][6] not in (0, 1):
            raise ValueError('need one HID return per absolute drag input')
        yield rows[0][6], rows[3][4]


def check(path):
    with (path/'input.csv').open() as f:
        ids = [int(r['id']) for r in csv.DictReader(f) if r['pressed'] == '1']
    if len(ids) != len(set(ids)) or not ids:
        raise ValueError('need distinct pressed reports')
    by_input = ring_events(path, ids)
    complete = set()
    duplicates = 0
    for key, rows in by_input.items():
        rows.sort()
        codes = [t[2] for t in rows]
        if codes.count(2) > 1:
            duplicates += 1
        if codes == [1, 2, 3, 5] and rows[0][6] == 1:
            complete.add(key)
    if not complete:
        raise ValueError('no complete input in the capture window')
    swaps = defaultdict(set)
    with (path/'swaps.csv').open() as f:
        for row in csv.DictReader(f):
            rx = row['latest_rx_before_swap_only']
            if rx and int(rx) in complete:
                swaps[int(rx)].add(int(row['swap']))
    return dict(capture=path.name, pressed=len(ids), complete=len(complete),
                repeated_emit=duplicates, preceding_multiple=sum(len(v)>1 for v in swaps.values()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    results = [check(path) for path in parser.parse_args().paths]
    writer = csv.DictWriter(sys.stdout, list(results[0]))
    writer.writeheader()
    writer.writerows(results)
