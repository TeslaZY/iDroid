// SPDX-License-Identifier: GPL-3.0-or-later
// macOS host check of the actual guest shadow algorithm. No Metal or device needed.
#include <algorithm>
#include <atomic>
#include <cassert>
#include <cstdio>
#include "RgfxMemoryShadow.hpp"

static RgfxShadowCounts counts;
void rgfxShadowsNote(const RgfxShadowCounts &increment) {
  counts = increment;
}

int main() {
  constexpr size_t page = 4096;
  constexpr size_t length = 16 * page;
  std::vector<uint8_t> cpu(length), device(length);
  auto shadow = std::make_shared<RgfxMemoryShadow>(cpu.data(), device.data(), length, true);
  assert(shadow->ok());
  // At this interface the offset of the original texture binding no longer exists.
  // Two distant CPU changes include one outside a hypothetical page-zero view.
  cpu[7] = 12;
  cpu[length - 1] = 13;
  auto writes = rgfxShadowsSyncIn({{shadow, false}});
  assert(writes.empty() && device == cpu);
  assert(counts.bytes[RgfxShadowCounts::kWritable] == length);
  // Repeated bindings within a commit are deduplicated. Another commit scans again.
  counts = {};
  writes = rgfxShadowsSyncIn(std::vector<RgfxShadowUse>(48, {shadow, false}));
  assert(writes.empty() && counts.bytes[RgfxShadowCounts::kWritable] == length);
  auto unchanged = counts.bytes[RgfxShadowCounts::kWritable];
  // Writes by the two sides may be interleaved even within a single word.
  writes = rgfxShadowsSyncIn({{shadow, false}, {shadow, true}, {shadow, false}});
  assert(writes.size() == 1);
  device[page + 2] = 99;
  cpu[page + 3] = 101;
  rgfxShadowsWriteBack(writes);
  assert(cpu[page + 2] == 99 && cpu[page + 3] == 101);
  rgfxShadowsSyncIn({{shadow, false}});
  assert(cpu == device);
  // A last-frame cache that skips a shadow because its object ID is unchanged
  // would retain the old byte at length-1 after the call below.
  cpu.back() = 42;
  rgfxShadowsSyncIn({{shadow, false}});
  assert(device.back() == 42);
  std::printf("one use %zu B, 48 uses (unchanged) %zu B, merge and reuse OK\n",
              length, static_cast<size_t>(unchanged));
}
