#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the local Mac witness with the checkout's IODataQueue writer. No device needed."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'gpu'/'perf'))
import drag_links as trace


def sample(folder, repeat):
    path = folder/('repeat.bin' if repeat else 'move.bin')
    with path.open('xb') as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(b'IDRGTRC1')
        f.truncate(trace.SIZE)
    env = dict(os.environ)
    env.pop('MOVE_AGAIN', None)
    if not repeat:
        env['MOVE_AGAIN'] = '1'
    subprocess.run([str(folder/'host-check'), str(path)], env=env, check=True, timeout=12)
    data = trace.read(path)
    graph = trace.join(data)
    inputs = list(graph['inputs'])
    assert len(inputs) == 2
    assert all(len(v['writes']) == 1 for v in graph['inputs'].values())
    assert len(graph['packets']) == 5
    first, second = graph['witnessed_chains']
    pending, = graph['watcher'].values()
    assert pending['messages'] == [first['request'], second['request']] and pending['forwarded']
    assert first['request'] < second['request'] and first['reply'] > second['reply']
    assert first['input'] == second['input'] == inputs[1]
    assert first['notification_input'] == second['notification_input'] == inputs[0]
    assert first['receive'] == second['receive']
    assert first['layer'] == second['layer']
    assert first['generation'] == 1 and second['generation'] == (1 if repeat else 2)
    assert [p['seed'] for p in graph['planes']] == [17, 17]
    assert graph['packets'][data[first['receive']].a]['blocked_path_ns'] > 0
    # Without producer evidence the same observable sequence admits both explanations.
    partial = {k:v for k,v in data.items() if v.kind not in (trace.CONSUMED, trace.REVISION)}
    assert not trace.join(partial)['witnessed_chains']
    print('same-position' if repeat else 'moved-again', graph['witnessed_chains'])
    # Independent threads may publish the wait end before or after input 2.
    # Compare the observed per-thread order and references, not global timing.
    labels = {}
    signature = {}
    for event in partial.values():
        thread = 'main' if event.actor == data[inputs[0]].actor else 'receiver'
        seq = signature.setdefault(thread, [])
        labels[event.serial] = (thread, len(seq))
        refs = {trace.EMIT: (0,), trace.HID: (0,), trace.NOTIFY: (0,),
                trace.WAIT: (0,), trace.RESUME: (0,), trace.SPIN: (0,),
                trace.SEND: (0, 2), trace.TAKE: (0, 1), trace.SIGNAL: (0, 1),
                trace.DONE: (0,), trace.HOOK_POST: (0, 1), trace.HOOK_JOIN: (0, 1, 2),
                trace.HOOK_DRAIN: (0, 1), trace.SWAP: (3,), trace.PLANE: (0,),
                trace.CALL_END: (0,)}.get(event.kind, ())
        args = [event.a, event.b, event.c, event.d]
        for index in refs:
            if args[index]:
                args[index] = labels[args[index]]
        seq.append((event.kind, *args))
    return signature


def main():
    body = (ROOT/'kernel/iokit.cpp').read_text()
    start = body.index('bool data_queue_put(')
    end = body.index('\n}', start)+2
    with TemporaryDirectory() as d:
        out = Path(d)
        (out/'queue.inc').write_text(body[start:end]+'\n')
        subprocess.run(['xcrun', 'clang++', '-std=c++20', '-fobjc-arc', '-DIDROID_DRAG_TRACE',
                        '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                        '-I', str(ROOT/'kernel'), '-I', d, '-framework', 'Foundation',
                        '-framework', 'QuartzCore', '-framework', 'CoreGraphics',
                        str(Path(__file__).with_name('native.mm')), '-o', str(out/'host-check')],
                       check=True)
        same = sample(out, True)
        changed = sample(out, False)
        assert same == changed
        print('PASS: matching event identities, different revisions, no inferred producer links')


if __name__ == '__main__':
    main()
