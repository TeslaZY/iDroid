# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from surface_generations import windows


def sample(gen, made=2, worker=80, wakes=17, locks=11, block=40):
    return [
        f"gpu-host: surfaces: 1 blocks in place; {made} made, 2 idle hits, {locks} locks, 0 downloads",
        f"gpu-host:   surface 7: block {block:#x}, 512 KiB at 0x40, 2 holders, generation {gen}, written, 0 writes pending",
        f"gpu-host: client 1 ({worker} WindowServer): context 1, 1 queues, 0 calls in flight, wakes {wakes}",
    ]


class Generations(unittest.TestCase):
    def test_drop_boundary_period(self):
        first = "gpu-host: the display: 100 frames to the app in 1.00 s (100 presents asked)"
        second = "gpu-host: the display: 29 frames to the app in 1.02 s (29 presents asked)"
        result, = windows(sample(0) + [first, second] + sample(0, wakes=160))
        self.assertEqual((result['periods'], result['frames'], result['host_fps']), (1, 29, 28.43))
        self.assertEqual((result['advances'], result['wakes']), (0, 143))

    def test_advances_are_not_fills(self):
        result, = windows(sample(1) + sample(4, locks=12))
        self.assertEqual((result['changed_blocks'], result['advances'], result['locks']), (1, 3, 1))
        self.assertEqual(result['host_fps'], "")

    def test_invalid_pairs(self):
        for tail in [sample(0), sample(2, made=3), sample(2, worker=81),
                     sample(2, wakes=3), sample(2, locks=9), sample(2, block=41),
                     sample(2)[:1]+sample(2)[2:], sample(2)[:2]+sample(2)[1:],
                     ["gpu-host: wire 3, region 1024 MiB"]+sample(2),
                     ["gpu-host: the display: the app has no surface"]+sample(2)]:
            self.assertEqual(list(windows(sample(1)+tail)), [])


if __name__ == "__main__":
    unittest.main()
