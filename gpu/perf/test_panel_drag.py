# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the device-side replay protocol locally with a fake panel socket."""

import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import unittest


class PanelDrag(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.binary = Path(cls.tmp.name) / "drag"
        subprocess.run([os.getenv("CC", "cc"), "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                        "-pthread", str(Path(__file__).with_name("panel-drag.c")),
                        "-lm", "-o", str(cls.binary)], check=True)

    def test_bounds(self):
        for args in ["nan .5 .1 2", ".05 .5 .1 2", ".9 .5 .2 2", ".4 .4 .1 3",
                     ".4 .4 .1 32", ".4 .4 0 2", ".4 .4 .1 2s",
                     "--to .4 .5 .4 .5 2", "--to 0 .5 .3 .2 2", "--to .4 .5 1 .2 2",
                     "--to .4 .5 .2 nan 2", "--to .4 .5 .2 .2 1", "--from .4 .5 .3 .2 2"]:
            with self.subTest(args=args):
                result = subprocess.run([self.binary, *args.split()], cwd=self.tmp.name, timeout=3)
                self.assertEqual(result.returncode, 2)

    def replay(self, args):
        root = Path(self.tmp.name)
        (root / "files/mac").mkdir(parents=True, exist_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            path = root / "files/mac/panel.sock"
            self.addCleanup(path.unlink, missing_ok=True)
            server.bind(str(path))
            server.listen()
            server.settimeout(5)
            with subprocess.Popen([self.binary, *args],
                                  cwd=root, stdout=subprocess.PIPE, text=True) as proc:
                peer, _ = server.accept()
                with peer:
                    peer.settimeout(5)
                    # A picture was already in flight when IDNP arrived.
                    peer.sendall(bytes(512 * 1024))
                    data = bytearray()
                    while chunk := peer.recv(4096):
                        data.extend(chunk)
                output, _ = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0)
        header, *motion = struct.iter_unpack("<4sIIff", data)
        self.assertEqual(header, (b"IDNP", 1, 0, 0., 0.))
        self.assertEqual(len(motion), 243)
        self.assertEqual([r[1] for r in motion], [0] + [1] * 241 + [0])
        self.assertTrue(all(r[0] == b"IDPT" and r[2] == 1 for r in motion))
        start, *rows = output.splitlines()
        self.assertEqual(len(rows), 240)
        for step, row in enumerate(rows, 1):
            seq, before, after = map(int, row.split())
            self.assertEqual(step, seq)
            self.assertGreaterEqual(before, int(start) + seq * 1_000_000_000 // 120)
            self.assertGreaterEqual(after, before)
        return motion

    def test_records(self):
        motion = self.replay([".4", ".25", ".1", "2"])
        self.assertTrue(all(r[4] == .25 for r in motion))
        for i, x in [(0, .4), (61, .5), (181, .3), (-1, .4)]:
            self.assertAlmostEqual(motion[i][3], x)

    def test_return_to_title_bar(self):
        motion = self.replay(["--to", ".585", ".532", ".294", ".073", "2"])
        for i, x, y in [(0, .585, .532), (61, .4395, .3025), (121, .294, .073),
                        (181, .4395, .3025), (241, .585, .532), (-1, .585, .532)]:
            self.assertAlmostEqual(motion[i][3], x)
            self.assertAlmostEqual(motion[i][4], y)


if __name__ == "__main__":
    unittest.main()
