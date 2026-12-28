#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Join a bounded drag trace by recorded identities. No nearest-time matches."""
import argparse
from collections import defaultdict, namedtuple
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
 HOOK_POST, HOOK_JOIN, HOOK_DRAIN, HOOK_OVERFLOW) = range(1, 26)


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
        if (row.serial != seq or not row.ts or not 1 <= row.kind <= HOOK_OVERFLOW or
                not row.actor >> 32 or row.actor >> 32 not in pids):
            raise ValueError('unpublished or invalid event')
        events[seq] = row
    return events


def scheduler(path, uid):
    from stall_windows import trace_data
    _, _, edges, offset = trace_data(path, uid, 0, 1)
    return sorted((t-offset, src, dst) for t, w, src, dst, *_ in edges if w)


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
        if e.kind in (INPUT, PORT, CALL):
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
        chains.append(dict(input=link.a, notification_input=notice['notification_input'],
                           receive=link.b, request=link.c, reply=link.d, swap=frame.b,
                           layer=r.c, generation=r.d))
    swaps = {e.serial: dict(queued_ns=e.a, swap=e.b, surface=e.c, call=e.d or None)
             for e in events.values() if e.kind == SWAP}
    calls = {}
    for e in events.values():
        if e.kind == CALL:
            end = one(e.serial, CALL_END)
            calls[e.serial] = dict(actor=e.actor, opcode=e.a, start=e.ts, end=end.ts if end else None)
    return dict(inputs=inputs, packets=packets, planes=planes, witnessed_chains=chains,
                swaps=swaps, direct_calls=calls,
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
