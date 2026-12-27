#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recount the M367FC S7R capture and optionally compare another H/X/X/H run."""

import argparse
import hashlib
import math
import re
from pathlib import Path
from statistics import mean

from present import frames

ROOT = Path(__file__).resolve().parents[2]
GOLD = ROOT / "work/baselines/xring-o3-1704-hidpi-s7r"
APK_SHA256 = "b34c58d9d4f5e07c9ae22d4eb041e93dabbea74c8c499ca5b59abefccffad18f"
SECOND = 1_000_000_000
HZ, SECONDS = 120, 12
ORDER = ("h1", "x2", "x3", "h2")


def input_start(lines):
    if len(lines) != SECONDS * HZ + 1:
        raise ValueError("expected 1,440 moves")
    start = previous = int(lines[0])
    for i, row in enumerate(lines[1:], 1):
        seq, before, after = map(int, row.split())
        target = start + i * SECOND // HZ
        if seq != i or not previous <= before <= after or not target <= before < target + SECOND // HZ:
            raise ValueError(f"invalid or late move {i}")
        previous = after
    return start


def window(lines, start, *, dynamic=False):
    # Never replace the period headers. frames() also checks adjacent SF windows.
    period, shown = frames(lines, allow_period_changes=dynamic)
    if dynamic:
        periods = {int(line) for line in lines if len(line.split()) == 1}
        if not any(abs(p - SECOND / HZ) <= 2 for p in periods):
            raise ValueError("no 120 Hz sample")
        if any(min(abs(p - SECOND / rate) for rate in (60, HZ)) > 2 for p in periods):
            raise ValueError("unexpected display period")
    elif period is None or abs(period - SECOND / HZ) > 2:
        raise ValueError("not a 120 Hz capture")
    stop = start + SECONDS * SECOND
    if shown[0] > start or shown[-1] < stop:
        raise ValueError("SF timestamps do not cover the drag")
    times = [t for t in shown if start <= t < stop]
    if len(times) < 2:
        raise ValueError("too few presentations inside the drag")
    bins = [0] * SECONDS
    for t in times:
        bins[(t - start) // SECOND] += 1
    return bins, [b - a for a, b in zip(times, times[1:])]


def temperatures(text):
    status = re.findall(r"Thermal Status:\s*(\d+)", text)
    samples = text.split("Current temperatures from HAL:")[1:]
    if status != ["0"] * 5 or len(samples) != 5:
        raise ValueError("thermal status changed or samples missing")
    result = []
    for sample in samples:
        current = sample.split("Thermal Status:", 1)[0]
        match = re.search(r"mValue=([\d.]+),[^}\n]*mName=gpu-ss-max,", current)
        if not match:
            raise ValueError("missing live GPU temperature")
        result.append(float(match[1]))
    return result


def load(folder, *, dynamic=False):
    segments = {}
    last_end = 0
    for key in ORDER:
        part = folder / ("B-" + key)
        try:
            start = input_start((part / "local.input").read_text().splitlines())
            if start <= last_end:
                raise ValueError("wrong segment order or overlapping times")
            last_end = start + SECONDS * SECOND
            xy = list(map(float, (part / "start.xy").read_text().split()))
            ref = list(map(float, (GOLD / part.name / "start.xy").read_text().split()))
            # start.xy describes the window anchor, not the fixed h1 grab point.
            if len(xy) != 4 or len(ref) != 4 or not all(
                abs(x - r) * span <= 6 for x, r, span in zip(xy, ref, (1152, 768) * 2)
            ):
                raise ValueError("Safari anchor outside reference tolerance")
            if re.search(r"device.lost|gpu fault", (part / "gpu.txt").read_text(), re.I):
                raise ValueError("GPU fault recorded")
            temps = temperatures((part / "temp").read_text())
            lines = [line for line in (part / "run.sf").read_text().splitlines() if line.strip()]
            headers = [i for i, line in enumerate(lines) if len(line.split()) == 1]
            if len(headers) != 34 or any(b <= a + 1 for a, b in zip(headers, headers[1:] + [len(lines)])):
                raise ValueError("expected 34 nonempty SF snapshots")
            bins, gaps = window(lines, start, dynamic=dynamic)
            segments[key] = (bins, gaps, temps)
        except ValueError as error:
            raise ValueError(f"{part}: {error}") from error
    return segments


def summarize(parts):
    bins = [b for seconds, _, _ in parts for b in seconds]
    # Segment boundaries include idle time and must not contribute an interval.
    gaps = sorted(g for _, intervals, _ in parts for g in intervals)
    temps = [v for _, _, samples in parts for v in samples]
    return dict(frames=sum(bins), fps=mean(bins), low=min(bins),
                below60=sum(b < 60 for b in bins), intervals=len(gaps),
                over20=sum(g > 20_000_000 for g in gaps),
                p95=gaps[math.ceil(len(gaps) * .95) - 1] / 1e6,
                p99=gaps[math.ceil(len(gaps) * .99) - 1] / 1e6,
                worst=gaps[-1] / 1e6, peak=max(temps))


def report(title, run, reference=None):
    print(title)
    for name, keys in (("horizontal", ("h1", "h2")), ("cross", ("x2", "x3")), ("all", ORDER)):
        s = summarize([run[k] for k in keys])
        print(f"  {name:10} " + (
            "{frames} frames, {fps:.2f} FPS, min {low}, <60 {below60}s, "
            ">20ms {over20}/{intervals}, P95/P99/max {p95:.2f}/{p99:.2f}/{worst:.2f} ms, "
            "GPU max {peak:.2f} C").format(**s))
        if reference is not None:
            base = summarize([reference[k] for k in keys])
            print(f"    change {s['fps'] - base['fps']:+.2f} FPS, "
                  f"{s['over20'] - base['over20']:+d} intervals >20ms, "
                  f"{s['below60'] - base['below60']:+d}s below 60")


def routes(root):
    """Read one Reader/direct/direct/Reader experiment with per-boot route evidence."""
    runs = {}
    version = None
    last_end = 0
    for name in ("R1", "D1", "D2", "R2"):
        folder = root / "raw" / name
        current = (folder / "version").read_text().splitlines()[:2]
        if (len(current) != 2 or not re.fullmatch("[0-9a-f]{64}", current[0])
                or not re.fullmatch("[0-9a-f]{40}", current[1])):
            raise ValueError(f"{name}: missing APK identity")
        if version is not None and current != version:
            raise ValueError(f"{name}: APK changed")
        version = current
        log = (root / (name + ".log")).read_text()
        route = "AImageReader" if name.startswith("R") else "direct AHB"
        seen = re.findall(r"the display: delivered seq=.*? via (AImageReader|direct AHB)", log)
        if set(seen) != {route}:
            raise ValueError(f"{name}: expected {route}")
        runs[name] = load(folder, dynamic=True)
        for key in ORDER:
            start = int((folder / ("B-" + key) / "local.input").read_text().splitlines()[0])
            if start <= last_end:
                raise ValueError(f"{name}: drag times overlap or run order changed")
            last_end = start + SECONDS * SECOND
    return runs


def report_routes(root):
    runs = routes(root)
    for name, run in runs.items():
        report(name, run)
    for prefix in ("R", "D"):
        # Pool individual frame intervals, never percentiles or across-run gaps.
        for axis in ("h", "x", ""):
            parts = [run[k] for n, run in runs.items() if n.startswith(prefix)
                     for k in ORDER if k.startswith(axis)]
            s = summarize(parts)
            print(f"{prefix} {axis or 'all'}: {s['frames']} frames, {s['fps']:.2f} FPS, "
                  f"P95 {s['p95']:.2f} ms, >20ms {s['over20']}/{s['intervals']}, "
                  f"below 60 {s['below60']}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("candidate", nargs="?", type=Path, help="directory with B-h1/B-x2/B-x3/B-h2")
    group.add_argument("--routes", type=Path, help="dynamic 60/120 Hz study with raw/{R1,D1,D2,R2} and logs")
    args = parser.parse_args()
    try:
        if hashlib.sha256((GOLD / "S7R.apk").read_bytes()).hexdigest() != APK_SHA256:
            raise ValueError("S7R package changed")
        ref = load(GOLD)
        counts = [sum(ref[k][0]) for k in ORDER]
        if counts != [874, 812, 813, 945] or summarize(list(ref.values()))["over20"] != 100:
            raise ValueError("S7R recount changed, check the archive and parser")
        report("S7R", ref)
        if args.candidate:
            report(str(args.candidate), load(args.candidate), ref)
        elif args.routes:
            report_routes(args.routes)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
