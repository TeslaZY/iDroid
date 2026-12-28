# SPDX-License-Identifier: GPL-3.0-or-later
import tempfile
import unittest
from pathlib import Path

import drag_links as d


class DragLinks(unittest.TestCase):
    def setUp(self):
        self.data = {}

    def put(self, kind, *values, actor=1):
        n = len(self.data)+1
        e = d.Event(n, 10*n, (30 << 32) | actor, kind, *(values + (0,)*(4-len(values))))
        self.data[n] = e
        return n

    def test_notification_is_not_consumption(self):
        a = self.put(d.INPUT, 1)
        self.put(d.EMIT, a)
        h = self.put(d.HID, a, 0, 16)
        trigger = self.put(d.NOTIFY, h)
        port = self.put(d.PORT)
        msg = self.put(d.SEND, port, 0, trigger)
        b = self.put(d.INPUT, 1)
        self.put(d.EMIT, b)
        self.put(d.HID, b, 16, 32)
        t = self.put(d.TAKE, msg, 0, 0)
        self.put(d.DONE, t)
        result = d.join(self.data)
        self.assertEqual(result['packets'][msg]['notification_input'], a)
        self.assertEqual(len(result['inputs'][b]['writes']), 1)
        self.assertEqual(result['witnessed_chains'], [])

    def test_wait_requires_unique_matching_signal_and_schedule(self):
        route = self.put(d.PORT)
        w = self.put(d.WAIT, route, actor=3)
        self.put(d.SPIN, w, 0, actor=3)
        packet = self.put(d.SEND, route, 1)
        signal = self.put(d.SIGNAL, packet, route)
        self.put(d.RESUME, w, actor=3)
        taken = self.put(d.TAKE, packet, w, 0, actor=3)
        self.put(d.DONE, taken, actor=3)
        def query(*rows):
            return d.join(self.data, rows)['packets'][packet].get('compatible_wake_ns')
        self.assertEqual(query((56, 1, 3)), 56)
        self.assertIsNone(query((56, 2, 3)))
        self.assertIsNone(query((46, 1, 3)))
        self.assertIsNone(query((56, 1, 3), (57, 1, 3)))
        duplicate = self.put(d.SIGNAL, packet, route)
        self.data[duplicate] = self.data[signal]._replace(serial=duplicate)
        self.assertIsNone(query((56, 1, 3)))

    def test_reply_port_reuse_requires_a_delivered_request(self):
        p = self.put(d.PORT)
        a, b = (self.put(d.SEND, p, 77) for _ in range(2))
        x = self.put(d.TAKE, a, 0, 1)
        self.put(d.FAILED, x)
        y = self.put(d.TAKE, b, 0, 1)
        self.put(d.DONE, y)
        r = self.put(d.SEND, p, 177, y)
        s = self.put(d.SEND, p, 177, x)
        packets = d.join(self.data)['packets']
        self.assertEqual(packets[r]['reply_to'], b)
        self.assertNotIn('reply_to', packets[s])
        self.put(d.SEND, p, 177, y)
        with self.assertRaises(ValueError):
            d.join(self.data)

    def test_coalesced_watch_and_reused_channel(self):
        p = self.put(d.PORT)
        a = self.put(d.SEND, p, 1)
        k = self.put(d.HOOK_POST, p, a)
        b = self.put(d.SEND, p, 1)
        self.put(d.HOOK_JOIN, p, b, k)
        self.put(d.HOOK_DRAIN, p, k, 1, actor=2)
        self.assertEqual(d.join(self.data)['watcher'][k]['messages'], [a, b])
        new = self.put(d.PORT)
        self.put(d.HOOK_DRAIN, new, k, 1, actor=2)
        with self.assertRaises(ValueError):
            d.join(self.data)

    def test_direct_call_and_seed_do_not_establish_a_layer_revision(self):
        c = self.put(d.CALL, 1)
        for swap_id in [10, 11]:
            s = self.put(d.SWAP, swap_id*100, swap_id, 3, c)
            self.put(d.PLANE, s, 0, 3, (1 << 32) | 7)
        result = d.join(self.data)
        self.assertEqual([v['seed'] for v in result['planes']], [7, 7])
        self.assertFalse(result['witnessed_chains'])

    def test_cross_process_and_non_once_replies_are_never_inferred(self):
        p = self.put(d.PORT)
        token = self.put(d.SEND, p, 84)
        t = self.put(d.TAKE, token, 0, 0)
        self.put(d.DONE, t)
        r = self.put(d.SEND, p, 184, t)
        with self.assertRaises(ValueError):
            d.join(self.data)
        self.data[t] = self.data[t]._replace(c=1)
        self.data[r] = self.data[r]._replace(actor=(31 << 32) | 7)
        with self.assertRaises(ValueError):
            d.join(self.data)

    def test_receive_with_no_sleep_is_not_a_scheduler_wake(self):
        p = self.put(d.PORT)
        w = self.put(d.WAIT, p, actor=2)
        packet = self.put(d.SEND, p, 104)
        self.put(d.SIGNAL, packet, p)
        self.put(d.SPIN, w, 1, actor=2)
        self.put(d.RESUME, w, actor=2)
        t = self.put(d.TAKE, packet, w, actor=2)
        self.put(d.DONE, t, actor=2)
        answer = d.join(self.data, [(45, 1, 2)])['packets'][packet]
        self.assertEqual(answer['blocked_path_ns'], 0)
        self.assertNotIn('compatible_wake_ns', answer)

    def test_live_loss_and_partial_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'test'
            for armed, lost, serial in [(1, 0, 1), (0, 1, 1), (0, 0, 0)]:
                with p.open('wb') as f:
                    f.write(d.WORD.pack(d.MAGIC, armed, 1, lost, 30, 0, 0, 0))
                    f.seek(d.HEADER)
                    f.write(d.WORD.pack(serial, 10, 30 << 32 | 1, d.PORT, 0, 0, 0, 0))
                    f.truncate(d.SIZE)
                with self.assertRaises(ValueError):
                    d.read(p)
