# SPDX-License-Identifier: GPL-3.0-or-later
"""A consumed queue prefix is not equivalent to a model update."""
import unittest
import drag_links as d


class QueueObservations(unittest.TestCase):
    def setUp(self):
        self.events = {}

    def put(self, kind, *fields, pid=3, tid=4):
        n = len(self.events)+1
        self.events[n] = d.Event(n, n*100, pid << 32 | tid, kind, *fields, *([0]*(4-len(fields))))
        return n

    def push(self, q, before, after):
        sample = self.put(d.INPUT, 1)
        self.put(d.EMIT, sample)
        tag = self.put(d.HID, sample, before, after)
        self.put(d.QUEUE_WRITE, q, tag, before, after)
        return sample, tag

    def test_partial_then_wrap_and_unlabelled_entry(self):
        q = self.put(d.QUEUE_OPEN, 48, 16)
        a, _ = self.push(q, 16, 28)
        self.put(d.QUEUE_WRITE, q, 0, 28, 40)
        self.put(d.QUEUE_HEAD, q, 28, 40, tid=9)
        b, _ = self.push(q, 40, 12)
        self.put(d.QUEUE_HEAD, q, 12, 12)
        answer = d.join(self.events)
        self.assertEqual([x['inputs'] for x in answer['queue_advances']], [[a], [None, b]])
        self.assertEqual(answer['queue_owners'][q], 3)
        self.assertFalse(answer['client_batches'])
        self.assertFalse(answer['witnessed_chains'])

    def test_separate_mapping_at_same_offsets(self):
        q = self.put(d.QUEUE_OPEN, 64, 0)
        self.push(q, 0, 16)
        other = self.put(d.QUEUE_OPEN, 64, 0)
        b, _ = self.push(other, 0, 16)
        self.put(d.QUEUE_HEAD, other, 16, 16)
        only, = d.join(self.events)['queue_advances']
        self.assertEqual(only['inputs'], [b])
        self.assertEqual(only['queue'], other)

    def test_reject_broken_chain(self):
        for head, tail in [(4, 16), (17, 16), (0, 0), (65, 16)]:
            self.events.clear()
            q = self.put(d.QUEUE_OPEN, 64, 0)
            self.push(q, 0, 16)
            self.put(d.QUEUE_HEAD, q, head, tail)
            with self.assertRaises(ValueError):
                d.join(self.events)

    def test_no_overwrite_or_false_wrap(self):
        for before, after in [(0, 8), (24, 8), (24, 24), (24, 65), (24, 26)]:
            self.events.clear()
            q = self.put(d.QUEUE_OPEN, 64, 24)
            self.push(q, before, after)
            with self.assertRaises(ValueError):
                d.join(self.events)

    def test_snapshot_must_belong_to_the_same_mapping_owner(self):
        q = self.put(d.QUEUE_OPEN, 64, 0)
        self.put(d.QUEUE_HEAD, q, 0, 0, pid=7)
        with self.assertRaises(ValueError):
            d.join(self.events)

    def test_explicit_client_cannot_adopt_a_different_input(self):
        q = self.put(d.QUEUE_OPEN, 64, 0)
        a, hid = self.push(q, 0, 12)
        b, _ = self.push(q, 12, 24)
        notice = self.put(d.NOTIFY, hid)
        p = self.put(d.PORT)
        sent = self.put(d.SEND, p, 0, notice)
        received = self.put(d.TAKE, sent)
        self.put(d.DONE, received)
        batch = self.put(d.BATCH_BEGIN, q, received)
        pop = self.put(d.CLIENT_POP, batch, b, 0, 12)
        with self.assertRaises(ValueError):
            d.join(self.events)
        self.events[pop] = self.events[pop]._replace(b=a)
        self.put(d.CLIENT_POP, batch, 0, 12, 24)
        out = d.join(self.events)
        self.assertEqual([r['read'] for r in out['client_batches'][batch]['entries']], [a, None])
        self.assertFalse(out['witnessed_chains'])
        other = self.put(d.QUEUE_OPEN, 64, 0)
        self.put(d.BATCH_BEGIN, other, received)
        with self.assertRaises(ValueError):
            d.join(self.events)

    def test_cursor_does_not_link_by_swap_number(self):
        q = self.put(d.QUEUE_OPEN, 64, 0)
        s, h = self.push(q, 0, 16)
        first = self.put(d.SWAP_END, 5, 0, 0, 1)
        self.put(d.QUEUE_HEAD, q, 16, 16, first)
        earlier = self.put(d.SWAP, 200, 5, 8)
        later = self.put(d.SWAP, 300, 5, 8)
        self.put(d.SWAP_LINK, first, earlier)
        result = d.join(self.events)
        self.assertEqual(result['swaps'][earlier]['hid_cursors'][0]['removed'], [h])
        self.assertNotIn('hid_cursors', result['swaps'][later])
        self.assertEqual(result['queue_advances'][0]['inputs'], [s])
        self.assertFalse(result['witnessed_chains'])
