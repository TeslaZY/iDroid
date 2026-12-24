#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Locate long display intervals on a timestamped 60 or 120 Hz O3 window drag.

The pointer timestamps bound a socket send. They do not identify the event
that produced a displayed buffer. All timestamps use CLOCK_MONOTONIC ns.
"""
import argparse
from bisect import bisect_right
from dataclasses import dataclass
from itertools import groupby
from math import ceil, cos, isfinite, pi, sin
from pathlib import Path

from present import frames

SECOND = 10**9
HZ = 60
CENTERS = (-32, 10, 57, 57, 10, -32)
SEGMENT = 22
SECONDS = SEGMENT * len(CENTERS)


def position(step, hz=HZ):
    """Offset from the initial pointer x in 1024-wide panel coordinates."""
    section, tick = divmod(step - 1, SEGMENT * hz)
    t = (tick + 1) / hz
    center = CENTERS[section]
    if t <= 1:
        return center * (1 - cos(pi*t)) / 2
    if t > SEGMENT - 1:
        return center * (1 + cos(pi*(t-SEGMENT+1))) / 2
    return center + 28*sin(2*pi*(t-1))


@dataclass(frozen=True)
class Send:
    intended: int
    before: int
    after: int
    x: float


def drag(lines, hz=HZ):
    """First row is the origin, then index, before, after and horizontal offset."""
    if hz not in (60, 120):
        raise ValueError("expected 60 or 120 input samples per second")
    rows = iter(lines)
    origin = int(next(rows, "0"))
    if origin <= 0:
        raise ValueError("missing drag origin")
    sends = []
    last = origin
    for step, line in enumerate(rows, 1):
        idx, before, after, dx = line.split()
        if int(idx) != step or step > SECONDS*hz:
            raise ValueError("unexpected drag index")
        send = Send(origin + step*SECOND//hz, int(before), int(after), float(dx))
        if send.before < max(last, send.intended) or send.after < send.before:
            raise ValueError("out-of-order input timestamps")
        if not isfinite(send.x) or abs(send.x-position(step, hz)) > 1e-5:
            raise ValueError("unexpected drag trajectory")
        sends.append(send)
        last = send.after
    if len(sends) != SECONDS*hz:
        raise ValueError("incomplete drag")
    return origin, sends


def gaps(origin, sends, period, shown):
    """Report the last completed send at each gap start, including boundary ties."""
    end = origin + SECONDS*SECOND
    if not shown or shown[0] > origin or shown[-1] < end:
        raise ValueError("display capture does not bracket drag")
    sent = [s.after for s in sends]
    for a, b in zip(shown, shown[1:]):
        if a < origin or b >= end or 2*(b-a) <= 3*period:
            continue
        count = bisect_right(sent, a)
        yield a, b, count, sends[count-1] if count else None


def summary(origin, sends, period, shown, seconds=SECONDS):
    """Use the full drag window, even when the display misses a boundary."""
    end = origin + seconds*SECOND
    if not shown or shown[0] > origin or shown[-1] < end:
        raise ValueError("display capture does not bracket drag")
    times = [t for t in shown if origin <= t < end]
    delays = sorted(b-a for a, b in zip(times, times[1:]))
    if not delays:
        raise ValueError("fewer than two presentations during drag")
    return dict(display_hz=SECOND/period, sends=len(sends),
                send_late_periods=sum(s.after-s.intended >= period for s in sends),
                presentations=len(times), fps=len(times)/seconds,
                over_1_5_periods=sum(2*d > 3*period for d in delays),
                p95_ms=delays[ceil(.95*len(delays))-1]/1e6,
                p99_ms=delays[ceil(.99*len(delays))-1]/1e6,
                max_ms=delays[-1]/1e6)


def stable_window(lines, start, stop):
    """Require a single continuous refresh run entirely bracketing the requested interval.

    A snapshot includes past presentations, potentially from before a mode change.
    Keep the first and last snapshot as guard bands at each interior transition.
    """
    windows = []
    for line in lines:
        fields = line.split()
        if not fields:
            continue
        if len(fields) == 1:
            windows.append((int(fields[0]), [line]))
        elif windows:
            windows[-1][1].append(line)
        else:
            raise ValueError("missing period before panel records")
    runs = [list(group) for _, group in groupby(windows, lambda w: w[0])]
    matches = []
    for index, run in enumerate(runs):
        if len(run) <= int(index > 0) + int(index + 1 < len(runs)):
            continue
        block = [line for _, snapshot in run for line in snapshot]
        period, times = frames(block)
        low = frames(run[0][1])[1][-1] if index else times[0]
        high = frames(run[-1][1])[1][0] if index + 1 < len(runs) else times[-1]
        if low <= start < stop <= high:
            matches.append((period, times))
    if len(matches) != 1:
        raise ValueError("no unique stable refresh run brackets window")
    return matches[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path)
    ap.add_argument("panel", type=Path)
    ap.add_argument("--first-lead", type=int, default=0,
                    help="first_lead from mode D stderr, otherwise use the first send")
    ap.add_argument("--input-hz", type=int, choices=(60, 120), default=HZ,
                    help="pointer send rate, independent of display refresh")
    ap.add_argument("--summary", action="store_true",
                    help="show display cadence instead of individual long intervals")
    ap.add_argument("--window", nargs=2, type=int, metavar=("START", "STOP"),
                    help="summarize a stable subinterval of a mixed-rate capture, in seconds")
    args = ap.parse_args()
    origin, sends = drag(args.input.read_text().splitlines(), args.input_hz)
    if args.first_lead and not origin-7*SECOND < args.first_lead < origin:
        ap.error("expected a lead timestamp within the seven seconds before origin")
    first = args.first_lead or sends[0].after
    lines = args.panel.read_text().splitlines()
    seconds = SECONDS
    if args.window:
        start, stop = args.window
        if not args.summary or not 0 <= start < stop <= SECONDS:
            ap.error("--window requires --summary and 0 <= START < STOP <= 132")
        seconds = stop-start
        sends = sends[start*args.input_hz:stop*args.input_hz]
        origin += start*SECOND
        period, shown = stable_window(lines, origin, origin+seconds*SECOND)
    else:
        period, shown = frames(lines)
    delays = sorted(s.after-s.intended for s in sends)
    print("origin_ns", origin, "send_late_ns_p99_max", delays[len(delays)*99//100], delays[-1],
          "max_socket_ns", max(s.after-s.before for s in sends))
    if args.summary:
        values = summary(origin, sends, period, shown, seconds)
        print(*(f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}"
                for k, v in values.items()))
        return
    print("t_s since_first_move_s monotonic_mod_30_s gap_ms step dx since_send_ms")
    for a, b, step, last in gaps(origin, sends, period, shown):
        print(f"{(a-origin)/SECOND:.6f} {(a-first)/SECOND:.6f}",
              f"{a%(30*SECOND)/SECOND:.6f} {(b-a)/1e6:.3f}", step,
              f"{last.x:.3f} {(a-last.after)/1e6:.3f}" if last else "- -")


if __name__ == "__main__":
    main()
