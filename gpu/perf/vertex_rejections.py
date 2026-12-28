#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join vertex proof outcomes to actual pass tickets, without guessing old failures."""
import argparse
import csv
import sys
from pathlib import Path

from pass_rects import capture, frame_groups, group, render_rows


GATES = {1: "mesh", 2: "argument-table", 4: "vertex-write", 8: "shader-write",
         16: "tessellation", 64: "no-vertex", 128: "viewport-index",
         256: "discard", 512: "backend"}
EVAL = {1: "viewport", 2: "index-count", 3: "arithmetic", 4: "projection"}
DATA = {1: "index-unavailable", 2: "vertex-unavailable", 3: "parameter-unavailable",
        4: "offset-overflow", 5: "invalid-float"}


def gates(mask, old):
    names = dict(GATES)
    names[32] = "fixed-binding" if old else "shader-pulled"
    return "+".join([name for bit, name in sorted(names.items()) if bit & mask]
                    + ([hex(mask & ~1023)] if mask & ~1023 else [])) or "none"


def decode(event):
    tag, draw, slots, success, failed, count, stage, cause, at, state, kind, version = event.v
    if event.kind != 62 or success not in (0, 1) or failed not in (0, 1):
        raise ValueError("invalid proof record")
    common = dict(tag=tag, draw=draw, indices=count, slots=slots, success=success)
    if version == 0:
        # Prior firmware has no stage, instruction, or pipeline identity.
        reason = ("accepted" if success else "input-failed" if failed
                  else "after-read-unknown" if slots else "no-read-unknown")
        return dict(**common, stage="legacy", reason=reason, old_gates=None,
                    location=None, pipeline=None, index_type=None)
    if version & 0xffffffff != 1 or not state or kind not in (0, 1):
        raise ValueError("unknown schema or missing pipeline")
    if bool(success) != (stage == 0) or stage > 4:
        raise ValueError("inconsistent proof outcome")
    if stage == 0:
        reason = "accepted"
    elif stage == 1:
        reason = gates(cause, False)
    elif stage == 2:
        reason = {0: "module-limits", 0x10001: "push-offset", 0x10002: "output"}.get(
            cause, f"spirv-op-{cause}")
    else:
        reason = (EVAL if stage == 3 else DATA).get(cause, f"unknown-{cause}")
    return dict(**common, stage=("ok", "pipeline", "translation", "evaluation", "data")[stage],
                reason=reason, old_gates=gates(version >> 32, True), location=at,
                pipeline=state, index_type=kind)


def records(events, rows):
    decisions = group(events[62])
    for row in rows:
        if not (row.get("is_display") and row.get("present_key")):
            continue
        seen = set()
        for event in decisions.get(row["tag"], ()):
            result = decode(event)
            draw = result["draw"]
            if draw in seen or not 1 <= draw <= len(row["draws"]):
                raise ValueError("duplicate or unknown draw")
            seen.add(draw)
            _, code, box = row["draws"][draw-1]
            if code != 4103 or box != row["reach"]:
                raise ValueError("not the expected full-scissor indexed draw")
            yield dict(queue=row["queue"], first=row["frame_first"], command=row["command"],
                       seq=row["seq"], index=row["index"], surface=row["surface"],
                       pixels=row["pixels"], full_preload=row["full_preload"], **result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    events = capture(args.capture)
    errors = []
    rows = render_rows(events, frame_groups(args.capture, events), errors)
    output = list(records(events, rows))
    if errors:
        print("Excluded commands", errors, file=sys.stderr)
    if not output:
        sys.exit("No complete display draws with a proof record")
    writer = csv.DictWriter(sys.stdout, list(output[0]))
    writer.writeheader()
    writer.writerows(output)
