#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join a bounded drag trace by recorded identities. No nearest-time matches."""
import argparse
from collections import defaultdict, deque, namedtuple
import json
from pathlib import Path
from struct import Struct

SIZE = 16 << 20
HEADER = 4096
WORD = Struct('<8Q')
MAGIC = int.from_bytes(b'IDRGTRC1', 'little')
Event = namedtuple('Event', 'serial ts actor kind a b c d')
(INPUT, EMIT, HID, NOTIFY, PORT, SEND, TAKE, DONE, FAILED, WAIT, SPIN, RESUME,
 SWAP, PLANE, WRITE, CALL, CALL_END, SIGNAL, REJECT, CONSUMED, REVISION,
 HOOK_POST, HOOK_JOIN, HOOK_DRAIN, HOOK_OVERFLOW,
 QUEUE_OPEN, QUEUE_WRITE, QUEUE_HEAD, SWAP_BEGIN, SWAP_LINK, SWAP_END, MODEL_STATE, BATCH_BEGIN, CLIENT_POP) = range(1, 35)


def read(path):
    raw = path.read_bytes()
    if len(raw) != SIZE:
        raise ValueError('wrong trace size')
    magic, armed, count, lost, *pids = WORD.unpack_from(raw)
    if magic != MAGIC or armed or lost or not 0 < count <= (SIZE-HEADER)//WORD.size:
        raise ValueError('empty, live, incompatible or lossy trace')
    events = {}
    for seq in range(1, count+1):
        row = Event(*WORD.unpack_from(raw, HEADER+(seq-1)*WORD.size))
        if (row.serial != seq or not row.ts or not 1 <= row.kind <= CLIENT_POP or
                not row.actor >> 32 or row.actor >> 32 not in pids):
            raise ValueError('unpublished or invalid event')
        events[seq] = row
    return events


def scheduler(path, uid):
    from stall_windows import trace_data
    _, _, edges, offset = trace_data(path, uid, 0, 1)
    return sorted((t-offset, src, dst) for t, w, src, dst, *_ in edges if w)


class _Queue:
    """A complete mapping epoch starting at an observed empty queue."""

    def __init__(self, opened):
        self.capacity = opened.a
        if not 4 <= self.capacity <= 0xffffffff or opened.b > opened.a:
            raise ValueError('bad starting cursor')
        self.head = self.tail = opened.b
        self.pending = deque()
        self.since = opened.serial
        self.removed = []
        self.last = None

    def push(self, old, new, entry):
        # Mirror data_queue_put. The padding at the end of a wrapped entry
        # is not a separate queue entry and never has its own input ID.
        if old != self.tail or new > self.capacity or new == old:
            raise ValueError('tail gap or impossible extent')
        if new < old:
            if not (4 <= new < self.head <= old and old+new > self.capacity):
                raise ValueError('bad wrap')
        elif new-old < 4 or old < self.head <= new:
            raise ValueError('entry overlaps unread data')
        self.pending.append((new, entry))
        self.tail = new

    def sample(self, head, tail):
        if tail != self.tail or head > self.capacity:
            raise ValueError('cursor outside known queue')
        taken = []
        while self.head != head:
            if not self.pending:
                raise ValueError('head is not an entry boundary')
            self.head, entry = self.pending.popleft()
            taken.append(entry)
        if taken:
            self.last = taken[-1]
            self.removed.extend(taken)
        return taken


def queue_observations(events, swaps):
    """Movement of the shared head is not evidence of a gesture or a redraw."""
    queues, seen, checkpoints, advanced = {}, set(), {}, []
    for e in events.values():
        if e.kind == QUEUE_OPEN:
            queues[e.serial] = _Queue(e)
        elif e.kind in (SWAP_BEGIN, SWAP_END):
            caller = events.get(e.b)
            if e.b and (not caller or caller.actor != e.actor or caller.kind != CALL or
                        caller.serial >= e.serial):
                raise ValueError('wrong checkpoint caller')
            checkpoints[e.serial] = dict(phase='begin' if e.kind == SWAP_BEGIN else 'end',
                                         swap=e.a, actor=e.actor, call=e.b or None,
                                         cursor_only=bool(e.c), locked=bool(e.d), cursors=[])
        elif e.kind in (QUEUE_WRITE, QUEUE_HEAD):
            opened = events.get(e.a)
            if e.a not in queues or opened.actor >> 32 != e.actor >> 32:
                raise ValueError('missing queue mapping or wrong owner')
            q = queues[e.a]
            if e.kind == QUEUE_WRITE:
                if e.b:
                    h = events.get(e.b)
                    if (not h or h.kind != HID or not opened.serial < h.serial < e.serial or
                            h.actor != e.actor or (h.b, h.c) != (e.c, e.d) or e.b in seen):
                        raise ValueError('bad HID write reference')
                    seen.add(e.b)
                q.push(e.c, e.d, e.b or None)
            else:
                entries = q.sample(e.b, e.c)
                if entries:
                    advanced.append(dict(queue=e.a, observed=e.serial, hid=entries,
                                         inputs=[events[k].a if k else None for k in entries]))
                if e.d:
                    start = events.get(e.d)
                    if (e.d not in checkpoints or not start.d or start.actor != e.actor or
                            start.serial >= e.serial or start.serial <= q.since or
                            'linked' in checkpoints[e.d]):
                        raise ValueError('bad swap checkpoint')
                    checkpoints[e.d]['cursors'].append(dict(
                        queue=e.a, observed=e.serial, since=q.since, head=q.head, tail=q.tail,
                        removed=q.removed, pending=len(q.pending), last=q.last))
                    q.since = e.serial
                    q.removed = []
        elif e.kind == SWAP_LINK:
            start, frame = events.get(e.a), events.get(e.b)
            if (not start or not frame or start.kind != SWAP_END or frame.kind != SWAP or
                    not start.serial < frame.serial < e.serial or start.a != frame.b or
                    not start.actor == frame.actor == e.actor or start.b != frame.d or
                    'linked' in checkpoints[e.a] or 'hid_cursors' in swaps[e.b]):
                raise ValueError('unmatched swap checkpoint')
            observations = checkpoints[e.a]['cursors']
            checkpoints[e.a]['linked'] = frame.serial
            if any(p['observed'] >= frame.serial for p in observations):
                raise ValueError('late head sample')
            swaps[e.b]['hid_cursors'] = observations
    return advanced, checkpoints


def join(events, wakes=()):
    """A one-shot reply names its original TAKE. No reply-port FIFO assumptions."""
    children = defaultdict(list)
    hooks = {}
    signals_by_channel, wake_by_tid = defaultdict(list), defaultdict(list)
    for t, src, dst in wakes:
        wake_by_tid[dst].append((t, src))
    def need(e, k, ref):
        p = events.get(ref)
        if not p or p.kind not in k or p.serial >= e.serial:
            raise ValueError('missing, forward or wrong-kind reference')
        return p
    for e in events.values():
        if e.kind in (INPUT, PORT, CALL, QUEUE_OPEN, QUEUE_WRITE, QUEUE_HEAD, SWAP_BEGIN, SWAP_END, SWAP_LINK):
            continue
        if e.kind == SEND:
            need(e, (PORT,), e.a)
            if e.c:
                parent = need(e, (NOTIFY, CALL, TAKE), e.c)
                if parent.kind == TAKE and (not parent.c or parent.actor >> 32 != e.actor >> 32):
                    raise ValueError('reply without a recorded one-shot handoff in the same process')
                if parent.kind in (NOTIFY, CALL) and parent.actor != e.actor:
                    raise ValueError('unrelated notification or local call')
                children[e.c, SEND].append(e)
            continue
        if e.kind == WAIT:
            need(e, (PORT,), e.a)
            continue
        if e.kind in (SWAP, WRITE):
            if e.d and e.kind == SWAP and need(e, (CALL,), e.d).actor != e.actor:
                raise ValueError("wrong swap caller")
            if e.c and e.kind == WRITE and need(e, (CALL,), e.c).actor != e.actor:
                raise ValueError("wrong surface writer")
            continue
        if e.kind in (HOOK_POST, HOOK_JOIN, HOOK_DRAIN, HOOK_OVERFLOW):
            need(e, (PORT,), e.a)
            if e.kind != HOOK_DRAIN and e.b:
                need(e, (SEND,), e.b)
            if e.kind == HOOK_POST:
                hooks[e.serial] = dict(channel=e.a, messages=[e.b], drained=None)
            else:
                post = e.b if e.kind == HOOK_DRAIN else e.c
                if not post:
                    continue  # out of capture, outside PID filter or no free slot
                if need(e, (HOOK_POST,), post).a != e.a or hooks[post]['drained'] is not None:
                    raise ValueError('stale watcher indication')
                if e.kind == HOOK_JOIN:
                    hooks[post]['messages'].append(e.b)
                else:
                    hooks[post].update(drained=e.ts, watcher=e.actor, forwarded=bool(e.c))
            continue
        if e.kind == CONSUMED:
            for ref, kind in zip((e.a, e.b, e.c, e.d), (INPUT, TAKE, SEND, SEND)):
                need(e, (kind,), ref)
            continue
        if e.kind == BATCH_BEGIN:
            q = need(e, (QUEUE_OPEN,), e.a)
            take = need(e, (TAKE,), e.b)
            if take.actor != e.actor or q.actor >> 32 != e.actor >> 32:
                raise ValueError('batch belongs to a different receiver')
            continue
        if e.kind == CLIENT_POP:
            if need(e, (BATCH_BEGIN,), e.a).actor != e.actor:
                raise ValueError('unexpected client thread')
            if e.b:
                need(e, (INPUT,), e.b)
            continue
        if e.kind == MODEL_STATE:
            if need(e, (CONSUMED,), e.a).actor != e.actor or e.b & ~7 or e.d > 1:
                raise ValueError('unrelated model observation')
            children[e.a, e.kind].append(e)
            continue
        if e.kind == REVISION:
            need(e, (CONSUMED,), e.a)
            need(e, (SWAP,), e.b)
            continue
        parents = {EMIT: INPUT, HID: INPUT, REJECT: INPUT, NOTIFY: HID, TAKE: SEND,
                   DONE: TAKE, FAILED: TAKE, SPIN: WAIT, RESUME: WAIT, SIGNAL: SEND,
                   CALL_END: CALL, PLANE: SWAP}
        p = need(e, (parents[e.kind],), e.a)
        if e.kind == SIGNAL:
            need(e, (PORT,), e.b)
            signals_by_channel[e.b].append(e)
        if e.kind == TAKE and e.b and need(e, (WAIT,), e.b).actor != e.actor:
            raise ValueError('wait belongs to another thread')
        if e.kind in (DONE, FAILED, SPIN, RESUME, CALL_END, SIGNAL, NOTIFY, PLANE) and p.actor != e.actor:
            raise ValueError('producer mismatch')
        children[e.a, e.kind].append(e)

    def one(parent, kind):
        v = children[parent, kind]
        if len(v) > 1:
            raise ValueError('ambiguous edge')
        return v[0] if v else None

    def received(packet):
        take = one(packet.serial, TAKE)
        if not take:
            return {}
        ok, bad = one(take.serial, DONE), one(take.serial, FAILED)
        if ok and bad:
            raise ValueError('inconsistent copyout')
        out = dict(take=take.serial, receiver=take.actor, taken_ns=take.ts,
                   delivered=bool(ok), failed=bool(bad))
        if not take.b:
            return out
        w = events[take.b]
        spin, end = one(w.serial, SPIN), one(w.serial, RESUME)
        if not spin or not end:
            return out
        if not w.ts <= spin.ts <= end.ts <= take.ts:
            raise ValueError('receive outside wait order')
        out.update(wait=w.serial, wait_begin_ns=w.ts, spin_path_ns=spin.ts-w.ts,
                   blocked_path_ns=end.ts-spin.ts if not spin.b else 0)
        # A wake on this thread could still have a cause unrelated to IPC.
        # Require an exact queue signal and a sole compatible scheduler edge.
        signals = [s for s in signals_by_channel[w.a] if w.ts <= s.ts <= end.ts]
        seen = [(t, src) for t, src in wake_by_tid[w.actor & 0xffffffff] if spin.ts <= t <= end.ts]
        if (not spin.b and len(signals) == len(seen) == 1 and signals[0].a == packet.serial and
                seen[0][1] == (packet.actor & 0xffffffff) and signals[0].ts <= seen[0][0]):
            out['compatible_wake_ns'] = seen[0][0]
        return out

    packets, inputs, planes = {}, {}, []
    for e in events.values():
        if e.kind == INPUT:
            inputs[e.serial] = dict(source=e.a, arrived_ns=e.ts, emitted=bool(one(e.serial, EMIT)),
                                    rejected=len(children[e.serial, REJECT]),
                                    writes=[s.serial for s in children[e.serial, HID]])
        if e.kind == SEND:
            item = dict(channel=e.a, opcode=e.b, sender=e.actor, queued_ns=e.ts, **received(e))
            if e.c:
                origin = events[e.c]
                if origin.kind == NOTIFY:
                    item.update(hid=origin.a, notification_input=events[origin.a].a)
                elif origin.kind == CALL:
                    item['direct_call'] = origin.serial
                elif origin.kind == TAKE:
                    if one(origin.serial, SEND) and one(origin.serial, DONE):
                        item['reply_to'] = origin.a
            packets[e.serial] = item
        if e.kind == PLANE:
            swap = events[e.a]
            planes.append(dict(swap=swap.b, queued_ns=swap.a, slot=e.b, surface=e.c,
                               seed=e.d & 0xffffffff if e.d >> 32 else None, call=swap.d or None))
    swaps = {e.serial: dict(queued_ns=e.a, swap=e.b, surface=e.c, call=e.d or None)
             for e in events.values() if e.kind == SWAP}
    advanced, checkpoints = queue_observations(events, swaps)
    removed = {h: a for a in advanced for h in a['hid'] if h is not None}
    batches = {}
    read_inputs = defaultdict(list)
    by_queue = defaultdict(deque)
    queue_for_hid = {}
    for e in events.values():
        if e.kind == QUEUE_WRITE:
            by_queue[e.a].append(e)
            if e.b:
                queue_for_hid[e.b] = e.a
        elif e.kind == BATCH_BEGIN:
            delivered = one(e.b, DONE)
            notice = packets[events[e.b].a]
            if (not delivered or delivered.serial >= e.serial or
                    queue_for_hid.get(notice.get('hid')) != e.a):
                raise ValueError('batch without a matching delivered notification')
            batches[e.serial] = dict(queue=e.a, receive=e.b, entries=[])
        elif e.kind == CLIENT_POP:
            batch = batches[e.a]
            fifo = by_queue[batch['queue']]
            if not fifo:
                raise ValueError('client read without a queued entry')
            entry = fifo.popleft()
            if (entry.c, entry.d) != (e.c, e.d):
                raise ValueError('dequeue offsets do not match the next queued entry')
            if e.b:
                if not entry.b or events[entry.b].a != e.b:
                    raise ValueError('client reported a different input')
                read_inputs[e.b].append((e.serial, e.a))
            batch['entries'].append(dict(hid=entry.b or None, read=e.b or None))
    # No inference across the closed guest event loop. The kernel cannot
    # issue these two records on a producer's behalf.
    chains = []
    for r in events.values():
        if r.kind != REVISION:
            continue
        link, frame = events[r.a], events[r.b]
        notice = packets[events[link.b].a]
        req, rep = packets[link.c], packets[link.d]
        writes = inputs[link.a]['writes']
        if not (r.c and r.d and notice.get('hid') and
                link.a < link.c < link.d < frame.serial and
                any(w < link.c for w in writes) and
                events[link.b].serial < link.c and
                rep.get('take', frame.serial) < frame.serial and
                notice.get('delivered') and req.get('delivered') and rep.get('delivered')
                and rep.get('reply_to') == link.c and inputs[link.a]['emitted'] and
                inputs[link.a]['writes'] and not inputs[link.a]['rejected']):
            raise ValueError('incomplete producer witness')
        chain = dict(input=link.a, notification_input=notice['notification_input'],
                     receive=link.b, request=link.c, reply=link.d, swap=frame.b,
                     layer=r.c, generation=r.d)
        # An observer may see the head late or miss an observation entirely.
        # This can corroborate a witness, never supply a missing one.
        if len(writes) == 1 and writes[0] in removed:
            seen = removed[writes[0]]
            if seen['observed'] < link.c:
                chain.update(head_sample=seen['observed'], queue=seen['queue'])
        if batches:
            eligible = [k for serial, k in read_inputs[link.a]
                        if serial < link.c and batches[k]['receive'] == link.b]
            if len(eligible) != 1:
                raise ValueError('no unique read for the selected input')
            chain['batch'] = eligible[0]
        obs = one(link.serial, MODEL_STATE)
        if obs:
            if obs.serial >= r.serial or obs.actor != r.actor:
                raise ValueError('late model observation')
            chain.update(moved=bool(obs.b & 1), child_changed=bool(obs.b & 2),
                         dirty=bool(obs.b & 4), displays=obs.c, pixels_changed=bool(obs.d))
        chains.append(chain)
    calls = {}
    for e in events.values():
        if e.kind == CALL:
            end = one(e.serial, CALL_END)
            calls[e.serial] = dict(actor=e.actor, opcode=e.a, start=e.ts, end=end.ts if end else None)
    return dict(inputs=inputs, packets=packets, planes=planes, witnessed_chains=chains,
                swaps=swaps, direct_calls=calls, queue_advances=advanced, checkpoints=checkpoints, client_batches=batches,
                queue_owners={e.serial: e.actor >> 32 for e in events.values() if e.kind == QUEUE_OPEN},
                watcher=hooks, overflow=sum(e.kind == HOOK_OVERFLOW for e in events.values()),
                surface_writes=[(e.a,e.b,e.c) for e in events.values() if e.kind == WRITE])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('capture', type=Path)
    cli.add_argument('--perfetto', type=Path)
    cli.add_argument('--uid', type=int)
    args = cli.parse_args()
    if args.perfetto and args.uid is None:
        cli.error('--uid is required with --perfetto')
    wake = scheduler(args.perfetto, args.uid) if args.perfetto else []
    print(json.dumps(join(read(args.capture), wake), indent=2))
