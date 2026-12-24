# SPDX-License-Identifier: GPL-3.0-or-later
"""Correlate a WindowServer signal publisher with a single completion ring event.

Use only one client and one capture. A match describes chronology, not ownership
of a semaphore permit or a dependency between the signal and a Metal callback.
"""

from collections import defaultdict
from struct import Struct

ROW = Struct("<8Q")


class Completions:
    def __init__(self, events, stamps):
        if not events or len(events) % ROW.size or len(stamps) % ROW.size:
            raise ValueError("missing or partial timing record")
        rows = ROW.iter_unpack(events)
        # The producer may advance between reading the prefix size and
        # copying the file. Only the complete rows actually copied are usable.
        if next(rows)[0] < len(events) // ROW.size - 1:
            raise ValueError("unpublished host rows")
        self.batches = defaultdict(list)
        self.completed = {}
        self.notifications = {}
        self.replies = defaultdict(list)
        self.calls = defaultdict(list)
        self.waiters = defaultdict(list)
        client = None
        for row in rows:
            kind, t, q, owner, seq, a, b, cursor = row
            if client is None:
                client = owner
            if owner != client:
                raise ValueError("mixed completion clients")
            if kind in (1, 2, 3):
                self.batches[q, cursor].append(row)
                if kind == 3:
                    self.completed[q, seq] = None if (q, seq) in self.completed else row
            elif kind == 4:
                if seq in self.notifications:
                    raise ValueError("duplicate wake counter")
                self.notifications[seq] = (t, q, a)
            elif kind == 5:
                # Here q is the input scalar count, a the old wake counter.
                self.replies[q, a, seq].append((b, t))
        for kind, count, begin, tid, end, old, new, _ in ROW.iter_unpack(stamps):
            if kind == 20:
                if end < begin:
                    raise ValueError("reversed completion wait")
                key = count, old, new
                self.calls[tid].append((end, begin, key))
                self.waiters[key].append((begin, end))

    def window(self, queue, seq, count):
        """Exact consecutive CBs on this queue. These need not belong to one frame."""
        if count < 1:
            raise ValueError("empty CB window")
        first = last = total = 0
        for number in range(seq-count+1, seq+1):
            row = self.completed.get((queue, number))
            if not row:
                return None
            _, observed, _, _, _, begin, end, _ = row
            if not (0 < begin < end <= observed and begin >= last):
                return None
            first = first or begin
            total += end - begin
            last = end
        return dict(cb_count=count, sum_ns=total, span_ns=last-first)

    def latest(self, poster, start, when):
        """Do not fall back to an earlier completion if the last wait is ambiguous."""
        calls = [c for c in self.calls.get(poster, ()) if start < c[0] <= when]
        if not calls:
            return None
        end, begin, key = max(calls)
        if sum(c[0] == end for c in calls) != 1:
            return None
        _, old, new = key
        if new != old + 1 or new not in self.notifications:
            return None
        notify, queue, cursor = self.notifications[new]
        replies = [(a, b) for a, b in self.replies.get(key, ())
                   if begin <= a <= notify <= b <= end]
        if len(replies) != 1:
            return None
        a, b = replies[0]
        if sum(lo <= a and b <= hi for lo, hi in self.waiters[key]) != 1:
            return None
        batch = self.batches.get((queue, cursor), ())
        if len(batch) != 1 or batch[0][0] != 3:
            return None
        _, observed, _, _, seq, gpu_start, gpu_end, _ = batch[0]
        if not self.completed[queue, seq] or not 0 < gpu_start < gpu_end <= observed <= notify:
            return None
        return dict(queue=queue, cb=seq, counter=new, gpu_ns=gpu_end-gpu_start,
                    observed_after_end_ns=observed-gpu_end, wake_to_return_ns=end-notify,
                    return_to_post_ns=when-end)
