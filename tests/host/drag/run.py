#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the local Mac witness with the checkout's IODataQueue writer. No device needed."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'gpu'/'perf'))
import drag_links as trace
from legacy_drag import tails


def empty_capture(folder, mode):
    path = folder/f'test-{mode}.bin'
    with path.open('xb') as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(b'IDRGTRC1')
        f.truncate(trace.SIZE)
    return path


def sample(folder, mode):
    path = empty_capture(folder, mode)
    proc = subprocess.run([str(folder/'host-check'), str(path), str(mode)],
                          stdout=subprocess.PIPE, text=True, check=True, timeout=12)
    data = trace.read(path)
    graph = trace.join(data)
    if mode == 5:
        advances = graph['queue_advances']
        oracle = [int(v) for v in proc.stdout.splitlines()]
        assert [v or 0 for a in advances for v in a['inputs']] == oracle
        assert len({a['queue'] for a in advances}) == 6
        assert 0 in oracle and len(oracle) > 1000
        print('PASS: native head movements', len(oracle), 'observation groups', len(advances))
        return
    inputs = list(graph['inputs'])
    assert len(inputs) == 2
    assert all(len(v['writes']) == 1 for v in graph['inputs'].values())
    assert len(graph['packets']) == 5
    first, second = graph['witnessed_chains']
    pending, = graph['watcher'].values()
    assert pending['messages'] == [first['request'], second['request']] and pending['forwarded']
    assert first['request'] < second['request'] and first['reply'] > second['reply']
    assert first['input'] == second['input'] == inputs[0 if mode == 7 else 1]
    assert len(graph['client_batches']) == (2 if mode == 6 else 1)
    entries = [r for b in graph['client_batches'].values() for r in b['entries']]
    assert [r['read'] for r in entries] == [inputs[0], None if mode == 7 else inputs[1]]
    assert first['batch'] == second['batch'] == list(graph['client_batches'])[-1]
    assert first['notification_input'] == second['notification_input'] == inputs[0]
    assert first['receive'] == second['receive']
    assert first['layer'] == second['layer']
    advance, = graph['queue_advances']
    assert advance['inputs'] == inputs
    assert first['head_sample'] == second['head_sample'] == advance['observed']
    a, b = [s['hid_cursors'][0] for s in graph['swaps'].values()]
    opening, ending, _, _ = graph['checkpoints'].values()
    assert opening['phase'] == 'begin' and ending['phase'] == 'end'
    assert opening['cursors'][0]['removed'] == advance['hid']
    assert a['removed'] == b['removed'] == []
    assert a['last'] == b['last'] == advance['hid'][-1]
    assert first['generation'] == 1 and second['generation'] == (1 if mode in (0, 4, 6, 7) else 2)
    assert second['moved'] == (mode == 1)
    assert second['child_changed'] == (mode == 2)
    assert second['dirty'] == (mode == 3)
    assert second['displays'] == int(mode == 3)
    assert second['pixels_changed'] == (mode in (1, 2))
    assert [p['seed'] for p in graph['planes']] == [17, 17]
    assert graph['packets'][data[first['receive']].a]['blocked_path_ns'] > 0
    # Without producer evidence the same observable sequence admits different model states.
    partial = {k:v for k,v in data.items() if v.kind not in (trace.CONSUMED, trace.REVISION, trace.MODEL_STATE,
                                                              trace.BATCH_BEGIN, trace.CLIENT_POP)}
    inferred = trace.join(partial)
    assert not inferred['witnessed_chains'] and not inferred['client_batches']
    assert inferred['queue_advances'] == [advance]
    print('mode', mode, 'second observation', second)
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
                trace.CALL_END: (0,), trace.QUEUE_WRITE: (0, 1),
                trace.QUEUE_HEAD: (0, 3), trace.SWAP_LINK: (0, 1),
                trace.SWAP_BEGIN: (1,), trace.SWAP_END: (1,)}.get(event.kind, ())
        args = [event.a, event.b, event.c, event.d]
        for index in refs:
            if args[index]:
                args[index] = labels[args[index]]
        seq.append((event.kind, *args))
    return signature


def compare_readers(folder, paths):
    total = [0, 0, 0, 0, 0]
    for i, path in enumerate(paths):
        records = list(tails(path))
        data = ''.join(f'{button} {offset}\n' for button, offset in records)
        samples = []
        for mode in (8, 9):
            capture = empty_capture(folder, f'{mode}-{i}')
            result = subprocess.run([str(folder/'host-check'), str(capture), str(mode)],
                                    input=data, text=True, stdout=subprocess.PIPE, check=True, timeout=12)
            samples.append(list(map(int, result.stdout.split())))
        a, b = samples
        assert a[:2] == b[:2] and a[3] == b[3]
        assert a[0] == a[2] == len(records)-1 and b[2] == (a[0]+7)//8
        total = [x+y for x,y in zip(total, [a[0],a[1],a[2],b[2],a[3]])]
        print(path.name, a[0], a[1], a[2], b[2], a[3])
    print('S8 verified entries / pressed / immediate / groups of eight / wraps', *total)


def cursor_cases(out, source):
    start = source.index('uint64_t observe_drag_queues(')
    end = source.index('\n}', start)+2
    (out/'observe.inc').write_text(source[start:end]+'\n')
    start = source.index('const bool mac = identity::mac();', source.index('// SwapEnd(swap state)'))
    end = source.index('\n          }', source.index('swap_end(std::move(swap))', start))+12
    (out/'swap.inc').write_text(source[start:end]+'\n')
    for flags in ([], ['-DIDROID_DRAG_TRACE']):
        subprocess.run(['xcrun', 'clang++', '-std=c++20', '-Wall', '-Wextra', '-Werror',
                        '-Wno-unused-parameter', *flags, '-I', str(ROOT/'kernel'), '-I', str(out),
                        str(Path(__file__).with_name('cursor.cpp')), '-o', str(out/'cursor')], check=True)
        args = [str(out/'cursor')]
        if flags:
            path = empty_capture(out, 'cursor')
            args.append(str(path))
        subprocess.run(args, check=True, timeout=10)
        if flags:
            items = list(trace.join(trace.read(path))['checkpoints'].values())
            assert len(items) == 24 and sum(q['cursor_only'] for q in items) == 6
            assert all(q['phase'] == 'end' and len(q['cursors']) == 1 for q in items)
    print('PASS: SwapEnd in two layouts, cursor masks, waits and signals with trace off/on')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy', nargs='+', type=Path)
    args = parser.parse_args()
    body = (ROOT/'kernel/iokit.cpp').read_text()
    start = body.index('bool data_queue_put(')
    end = body.index('\n}', start)+2
    with TemporaryDirectory() as d:
        out = Path(d)
        cursor_cases(out, body)
        (out/'queue.inc').write_text(body[start:end]+'\n')
        subprocess.run(['xcrun', 'clang++', '-std=c++20', '-fobjc-arc', '-DIDROID_DRAG_TRACE',
                        '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                        '-I', str(ROOT/'kernel'), '-I', d, '-framework', 'Foundation',
                        '-framework', 'QuartzCore', '-framework', 'CoreGraphics', '-framework', 'IOKit',
                        str(Path(__file__).with_name('native.mm')), '-o', str(out/'host-check')],
                       check=True)
        same = sample(out, 0)
        for mode in (1, 2, 3, 4, 6, 7):
            assert sample(out, mode) == same
        sample(out, 5)
        if args.legacy:
            compare_readers(out, args.legacy)
        print('PASS: matching event identities, different revisions, no inferred producer links')


if __name__ == '__main__':
    main()
