# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the IOKit enqueue code with a deterministic display worker and timeout."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_gpu_unconfirmed_swap import IOKIT, function


SETUP = r"""
#include <algorithm>
#include <cassert>
#include <chrono>
#include <cstdint>
#include <deque>
#include <mutex>
#include <vector>
struct Swap {
  unsigned surface;
  bool blank = false, presentable = true;
  std::vector<int> waits, signals;
};
namespace identity { bool desktop = true; bool mac() { return desktop; } }
namespace hostlink { int g_refresh_hz = 120; }
namespace Composer { bool composes(const Swap&) { return false; } }
std::deque<Swap> g_swaps;
std::mutex g_swaps_lock;
enum class Action { Timeout, Taken, Blank, Replaced };
struct Worker {
  Action action = Action::Timeout;
  unsigned notifications = 0;
  int64_t budget = 0;
  void notify_all() { ++notifications; }
  template<typename Predicate>
  bool wait_for(std::unique_lock<std::mutex>& hold, std::chrono::nanoseconds duration,
                Predicate changed) {
    assert(hold.owns_lock() && notifications && !changed());
    assert(g_swaps.size() == 2 && g_swaps.front().surface == 1 && g_swaps.back().surface == 2);
    budget = duration.count();
    hold.unlock();
    {
      std::unique_lock<std::mutex> guard(g_swaps_lock);
      if (action == Action::Taken) g_swaps.pop_front();
      if (action == Action::Blank) g_swaps = {Swap{0, true}};
      if (action == Action::Replaced) replace(guard);
    }
    hold.lock();
    return changed();
  }
  void replace(std::unique_lock<std::mutex>&);
} g_swaps_changed;
"""

CHECKS = r"""
void Worker::replace(std::unique_lock<std::mutex>& hold) {
  // The original pair has gone. A fresh pair can reuse both surface IDs.
  g_swaps.clear();
  std::vector<Swap> dropped;
  Swap a{1}, b{2};
  b.signals.push_back(1);
  enqueue_swap(a, hold, dropped);
  enqueue_swap(b, hold, dropped);
  assert(dropped.empty());
}

void check(Swap old, Swap next, Action action, int64_t budget, unsigned count, bool drop) {
  std::unique_lock<std::mutex> hold(g_swaps_lock);
  g_swaps_changed = Worker{action};
  g_swaps.clear();
  if (old.surface || old.blank) g_swaps.push_back(old);
  std::vector<Swap> dropped;
  enqueue_swap(next, hold, dropped);
  assert(hold.owns_lock());
  assert(g_swaps_changed.budget == budget && g_swaps.size() == count);
  assert(dropped.size() == unsigned(drop));
  if (drop) assert(dropped.front().surface == 1);
  if (action == Action::Blank) assert(g_swaps.front().blank);
  else {
    assert(g_swaps.back().surface == 2);
    if (count == 2) assert(g_swaps.front().surface == old.surface);
  }
}

int main() {
  Swap first{1}, next{2};
  for (auto action : {Action::Taken, Action::Blank, Action::Timeout, Action::Replaced})
    check(first, next, action, 8333333, action == Action::Replaced ? 2 : 1,
          action == Action::Timeout);
  for (auto hz : {0, 30, 60, 120, 144}) {
    hostlink::g_refresh_hz = hz;
    check(first, next, Action::Timeout, 1000000000 / std::max(60, hz), 1, true);
  }
  for (auto events : {&Swap::waits, &Swap::signals}) {
    Swap a = first, b = next;
    (a.*events).push_back(1);
    (b.*events).push_back(1);
    check(a, next, Action::Timeout, 0, 2, false);
    check(first, b, Action::Timeout, 0, 2, false);
    check(a, b, Action::Timeout, 0, 2, false);
  }
  check(Swap{0}, next, Action::Timeout, 0, 1, false);
  check(Swap{0, true}, next, Action::Timeout, 0, 2, false);
  check(first, Swap{2, false, false}, Action::Timeout, 0, 2, false);
  identity::desktop = false;
  check(first, next, Action::Timeout, 0, 1, true);
}
"""


class MacSwapQueue(unittest.TestCase):
    def test_queue_decisions(self):
        source = SETUP + '\n'.join(function(IOKIT, signature) for signature in (
            'bool is_eventless_swap(', 'bool swap_replaces_frame(', 'void enqueue_swap(')) + CHECKS
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'queue'
            subprocess.run([os.getenv('CXX', 'c++'), '-std=c++20', '-pthread', '-x', 'c++',
                            '-', '-o', str(binary)], input=source, text=True, check=True)
            subprocess.run([binary], timeout=10, check=True)


if __name__ == '__main__':
    unittest.main()
