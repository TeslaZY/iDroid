// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <utility>
#include <vector>

namespace idroid::gpulink {

// Optional kHello side channel. One writer under the GPU host's queue lock.
// Readers in ikernel never wait for the GPU, even if its process has stopped.
// The clock and split-submission semantics are those of RgfxCbComplete.
struct Activity {
  static constexpr uint64_t kVersion = 2;
  static constexpr uint64_t kWindow = 1'000'000'000;
  static constexpr unsigned kSlots = 512;
  static constexpr unsigned kIntervals = 8192;
  static_assert(std::atomic<uint64_t>::is_always_lock_free);
  struct ClientTime {
    // The low word is the host PID. The high word is the registry key,
    // whose remainder mod kSlots identifies this slot even after reuse.
    std::atomic<uint64_t> owner{0}, ns{0}, last_start{0};
  };
  struct Run {
    std::atomic<uint64_t> start{0}, end{0};
  };
  ClientTime clients[kSlots];
  Run runs[kIntervals];
  uint64_t next = 0;  // Host only.

  unsigned attach(int pid) {
    if (pid > 0) {
      for (unsigned i = 0; i < kSlots; ++i) {
        ClientTime& c = clients[i];
        const uint64_t old = c.owner.load();
        if (!static_cast<uint32_t>(old)) {
          uint32_t key = old ? static_cast<uint32_t>(old >> 32) + kSlots : kSlots + i;
          if (!key) key = kSlots;
          c.ns.store(0);
          c.last_start.store(0);
          c.owner.store((uint64_t(key) << 32) | uint32_t(pid));
          return i;
        }
      }
    }
    return kSlots;
  }
  void detach(unsigned slot) {
    if (slot < kSlots) clients[slot].owner.fetch_and(0xffffffff00000000ull);
  }
  void completed(unsigned slot, uint64_t start, uint64_t end) {
    if (!start || end <= start) return;
    if (slot < kSlots) {
      ClientTime& c = clients[slot];
      c.ns.fetch_add(end - start);
      if (start > c.last_start.load()) c.last_start.store(start);
    }
    // Invalidate before reuse. If the new start equals the old start,
    // either end makes a valid interval for that start.
    Run& run = runs[next++ % kIntervals];
    run.start.store(0);
    run.end.store(end);
    run.start.store(start);
  }
  uint64_t task_ns(int pid) const {
    if (pid <= 0) return 0;
    uint64_t total = 0;
    for (const auto& c : clients) {
      const uint64_t owner = c.owner.load();
      if (static_cast<uint32_t>(owner) != static_cast<uint32_t>(pid)) continue;
      const uint64_t ns = c.ns.load();
      if (c.owner.load() == owner) total += ns;
    }
    return total;
  }

  std::vector<uint32_t> client_keys() const {
    std::vector<uint32_t> keys;
    for (const auto& c : clients) {
      const uint64_t owner = c.owner.load();
      if (static_cast<uint32_t>(owner)) keys.push_back(owner >> 32);
    }
    return keys;
  }
  struct Usage {
    int pid;
    uint64_t ns, last_start;
  };
  Usage usage(uint32_t key) const {
    const ClientTime& c = clients[key % kSlots];
    const uint64_t owner = c.owner.load();
    const int pid = static_cast<int>(static_cast<uint32_t>(owner));
    if (!pid || (owner >> 32) != key) return {};
    Usage result{pid, c.ns.load(), c.last_start.load()};
    return c.owner.load() == owner ? result : Usage{};
  }

  // Approximate guest GPU occupancy over the last second. Sum the union
  // across clients, clipping both edges and tolerating out-of-order queues.
  // More than kIntervals completions per second can undercount the window.
  uint64_t percent(uint64_t now) const {
    const uint64_t first = now > kWindow ? now - kWindow : 0;
    std::vector<std::pair<uint64_t, uint64_t>> spans;
    for (const auto& run : runs) {
      const uint64_t start = run.start.load();
      if (!start || start >= now) continue;
      const uint64_t end = run.end.load();
      if (end <= first || end <= start || run.start.load() != start) continue;
      spans.emplace_back(std::max(first, start), std::min(now, end));
    }
    std::sort(spans.begin(), spans.end());
    uint64_t busy = 0, cursor = first;
    for (const auto& [start, end] : spans) {
      if (end > cursor) {
        busy += end - std::max(cursor, start);
        cursor = end;
      }
    }
    return (100 * busy + kWindow / 2) / kWindow;
  }
};

}  // namespace idroid::gpulink
