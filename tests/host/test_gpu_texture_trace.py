# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the fault trace's lifetime rules without a driver or firmware."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CODE = r"""
#include "gpu/host/texture_trace.hpp"
#include <cassert>

int main() {
  idroid::TextureTrace t;
  constexpr uint64_t base = 1ull << 40;
  t.remember(base + 1, {2560, 1706, 80, 'i'});
  t.remember(2 * base + 1, {32, 32, 70, 'b'});
  t.retire(2 * base + 1);
  assert(t.lookup(2 * base + 1).kind == 'b');  // posted before destroy
  t.close(2 * base, 3 * base - 1);
  assert(t.lookup(2 * base + 1).kind == '?');
  t.remember(2 * base + 1, {54, 54, 80, 'h'});
  for (uint64_t i = 2; i < 400010; ++i) {
    t.remember(base + i, {64, 64, 80, 'p'});
    t.retire(base + i);
    t.retire(base + i);
  }
  assert(t.lookup(base + 1).width == 2560);
  assert(t.lookup(2 * base + 1).kind == 'h');  // old ticket cannot evict it
  assert(t.lookup(base + 2).kind == '?');
  assert(t.size() == 8194 && t.skipped() == 0);
  for (uint64_t i = 0; i <= 200000; ++i)
    t.remember(3 * base + i, {1, 1, 80, 'm'});
  assert(t.size() == 200000 && t.skipped() == 3);
  assert(t.lookup(base + 1).kind == 'i');
  t.retire(base + 1);
  t.remember(4 * base, {16, 16, 70, 'v'});
  assert(t.lookup(4 * base).kind == 'v' && t.skipped() == 3);
}
"""


class TextureTraceTest(unittest.TestCase):
    def test_live_retired_and_reused_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'texture-trace'
            subprocess.run([os.environ.get('CXX', 'c++'), '-x', 'c++', '-std=c++17',
                            '-O2', '-UNDEBUG', '-I', str(ROOT), '-', '-o', binary],
                           input=CODE, text=True, check=True, timeout=60)
            subprocess.run([binary], check=True, timeout=15)


if __name__ == '__main__':
    unittest.main()
