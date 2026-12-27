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
#include <atomic>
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
  uint64_t queued_ns = 0;
  bool composed = false;
};
namespace identity { bool desktop = true; bool mac() { return desktop; } }
namespace hostlink { int g_refresh_hz = 120; }
namespace Composer { bool composes(const Swap& s) { return s.composed; } }
std::deque<Swap> g_swaps;
std::mutex g_swaps_lock;
std::atomic<bool> g_front_on_host{true};
enum class Action { Timeout, Taken, Blank, Replaced, Replay };
struct Worker {
  Action action = Action::Timeout;
  unsigned notifications = 0;
  int64_t budget = 0;
  int64_t take_after = 0;
  void notify_all() { ++notifications; }
  template<typename Predicate>
  bool wait_for(std::unique_lock<std::mutex>& hold, std::chrono::nanoseconds duration,
                Predicate changed) {
    assert(hold.owns_lock() && notifications && !changed());
    assert((g_swaps.size() == 2 || g_swaps.size() == 1) && g_swaps.back().surface == 2);
    budget = duration.count();
    hold.unlock();
    {
      std::unique_lock<std::mutex> guard(g_swaps_lock);
      if (action == Action::Taken || (action == Action::Replay && take_after <= budget))
        g_swaps.pop_front();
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

void check(Swap old, Swap next, Action action, int64_t budget, unsigned count, bool drop,
           int64_t take_after = 0) {
  std::unique_lock<std::mutex> hold(g_swaps_lock);
  g_swaps_changed = Worker{action};
  g_swaps_changed.take_after = take_after;
  g_swaps.clear();
  if (old.surface || old.blank) g_swaps.push_back(old);
  std::vector<Swap> dropped;
  enqueue_swap(next, hold, dropped);
  assert(hold.owns_lock());
  assert(g_swaps_changed.budget == budget && g_swaps.size() == count);
  assert(dropped.size() == unsigned(drop));
  if (drop) assert(dropped.front().surface == old.surface);
  if (action == Action::Blank) assert(g_swaps.front().blank);
  else {
    assert(g_swaps.back().surface == 2);
    if (count == 2) assert(g_swaps.front().surface == old.surface);
  }
}

void late_tests() {
  Swap old{1}, next{2};
  constexpr uint64_t period = 8333333;
  old.queued_ns = 1000000000;
  next.queued_ns = old.queued_ns + 2 * period + 1;
  LateSwap state;
  auto take = [&](Swap s, uint64_t age, int hz = 120) {
    state.took(s, old.queued_ns + age, hz);
    return state.budget(next, hz);
  };
  assert(take(old, period) == 0);
  assert(take(old, period + 1) == 1);
  assert(take(old, 4 * period) == period);
  assert(state.budget(old, 120) == 0);
  assert(state.budget(next, 60) == 0);
  assert(state.budget(next, 144) == 6944444);
  for (int hz : {0, 30, 60}) assert(take(old, 4 * period, hz) == 0);
  state.took(old, old.queued_ns - 1, 120);
  assert(!state.surface);
  for (int k = 0; k < 7; ++k) {
    Swap s = old;
    if (k == 0) s.surface = 0;
    if (k == 1) s.presentable = false;
    if (k == 2) s.blank = true;
    if (k == 3) s.composed = true;
    if (k == 4) s.waits.push_back(1);
    if (k == 5) s.signals.push_back(1);
    if (k == 6) s.queued_ns = 0;
    assert(take(old, 3 * period) == period);
    assert(take(s, 3 * period) == 0);
    if (k != 6) {
      assert(take(old, 3 * period) == period);
      if (k != 0) s.surface = 2;
      assert(state.budget(s, 120) == 0);
    }
  }
  g_late_swap.took(old, old.queued_ns + period + 17000, 120);
  for (bool front : {true, false}) for (bool mac : {true, false}) {
    g_front_on_host = front;
    identity::desktop = mac;
    const bool waits = limit_swap_lead() && mac && front;
    for (auto a : {Action::Taken, Action::Timeout, Action::Blank, Action::Replaced}) {
      std::unique_lock<std::mutex> hold(g_swaps_lock);
      g_swaps.clear();
      g_swaps_changed = Worker{a};
      std::vector<Swap> dropped;
      Swap copy = next;
      enqueue_swap(copy, hold, dropped);
      assert(dropped.empty() && hold.owns_lock());
      assert(g_swaps_changed.budget == (waits ? 17000 : 0));
      if (waits && a == Action::Taken) assert(g_swaps.empty());
      else if (waits && a == Action::Replaced) assert(g_swaps.size() == 2);
      else if (waits && a == Action::Blank) assert(g_swaps.front().blank);
      else assert(g_swaps.size() == 1 && g_swaps.front().surface == 2);
    }
  }
  identity::desktop = true;
  g_front_on_host = true;
  next.queued_ns = old.queued_ns + period - 1;  // also below the separate grace threshold
  check(old, next, Action::Timeout, 8333333, 1, true);
  g_late_swap = {};
}

int main() {
  late_tests();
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
  // M367FC trace. Replay the first take after a colliding enqueue, holding
  // the observed worker schedule fixed. This tests policy, not new frame times.
  first.queued_ns = 3463951000ULL;
  next.queued_ns = 3479535000ULL;
  hostlink::g_refresh_hz = 120;
#ifdef IDROID_TEST_MAC_SWAP_GRACE
  constexpr int64_t budget = 16666666;
#else
  constexpr int64_t budget = 8333333;
#endif
  for (int64_t take : {14773000, 13876000, 24157000})
    check(first, next, Action::Replay, budget, 1, take > budget, take);
  check(first, next, Action::Blank, budget, 1, false);
  check(first, next, Action::Replaced, budget, 2, false);
  Swap same = first;
  same.surface = next.surface;
  check(same, next, Action::Timeout, 8333333, 1, true);
  for (auto flag : {&Swap::presentable, &Swap::composed}) {
    Swap other = first;
    other.*flag = !(other.*flag);
    check(other, next, Action::Timeout, 8333333, 1, true);
  }
  Swap video = next;
  video.composed = true;
  check(first, video, Action::Timeout, 8333333, 1, true);
  Swap early = next;
  early.queued_ns = first.queued_ns + 8333332;
  check(first, early, Action::Timeout, 8333333, 1, true);
  early.queued_ns = first.queued_ns - 1;
  check(first, early, Action::Timeout, 8333333, 1, true);
  Swap event = first;
  event.waits.push_back(1);
  check(event, next, Action::Timeout, 0, 2, false);
  hostlink::g_refresh_hz = 60;
  check(first, next, Action::Timeout, 16666666, 1, true);
  hostlink::g_refresh_hz = 120;
  identity::desktop = false;
  check(first, next, Action::Timeout, 0, 1, true);
}
"""


class MacSwapQueue(unittest.TestCase):
    def test_queue_decisions(self):
        source = SETUP + '\n'.join(function(IOKIT, signature) for signature in (
            'bool is_eventless_swap(', 'bool swap_replaces_frame('))
        source += IOKIT[IOKIT.index('struct LateSwap {'):IOKIT.index('void* show_swaps(')]
        source += function(IOKIT, 'void enqueue_swap(') + CHECKS
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'queue'
            for flags in ([], ['-DIDROID_TEST_MAC_SWAP_GRACE'], ['-DIDROID_TEST_MAC_SWAP_DEBT']):
                with self.subTest(flags=flags):
                    subprocess.run([os.getenv('CXX', 'c++'), '-std=c++20', '-pthread', *flags,
                                    '-x', 'c++', '-', '-o', str(binary)],
                                   input=source, text=True, check=True)
                    subprocess.run([binary], cwd=directory, timeout=10, check=True)


if __name__ == '__main__':
    unittest.main()
