// SPDX-License-Identifier: GPL-3.0-or-later
#include "../../gpu/host/private_surface_writes.hpp"

#include <cassert>
#include <chrono>
#include <future>

using namespace std::chrono_literals;

int main() {
  PrivateSurfaceWrites writes;
  const auto live = [] { return false; };
  const auto deadline = [] { return std::chrono::steady_clock::now() + 2s; };
  using Result = PrivateSurfaceWrites::Result;

  // The GPU has written its private block. The surface still contains its initial pixels.
  writes.note(42, 1, 7, 10);
  writes.note(42, 1, 7, 11);
  int published = 0;
  auto reader = std::async(std::launch::async, [&] {
    assert(writes.acquire(42, 2, true, deadline(), live) == Result::Ready);
    const int pixels = published;
    writes.release(42, 2);
    return pixels;
  });
  assert(reader.wait_for(20ms) == std::future_status::timeout);

  // Other surfaces and the writer's own view are independent.
  assert(writes.acquire(43, 2, true, deadline(), live) == Result::Ready);
  writes.release(43, 2);
  assert(writes.acquire(42, 1, true, deadline(), live) == Result::Ready);
  writes.release(42, 1);

  // A copy already in progress excludes a concurrent write-back.
  assert(writes.acquire(42, 1, false, deadline(), live) == Result::Ready);
  published = 1;
  assert(writes.acquire(42, 3, false, std::chrono::steady_clock::now(), live) ==
         Result::Timeout);
  writes.release(42, 1);
  writes.retire(42, 1, 7, 10);
  assert(reader.wait_for(20ms) == std::future_status::timeout);
  assert(writes.acquire(42, 1, false, deadline(), live) == Result::Ready);
  published = 2;
  writes.release(42, 1);
  writes.retire(42, 1, 7, 11);
  assert(reader.get() == 2);

  writes.note(42, 1, 7, 12);
  // A later post was refused and must retire only its own record.
  writes.note(42, 1, 7, 13);
  writes.retire(42, 1, 7, 13);
  assert(writes.acquire(42, 2, true, std::chrono::steady_clock::now(), live) ==
         Result::Timeout);
  writes.note(42, 1, 8, 1);
  writes.retire(42, 1, 7, 12);
  assert(writes.acquire(42, 2, true, std::chrono::steady_clock::now(), live) ==
         Result::Timeout);
  assert(writes.acquire(42, 2, true, deadline(), [] { return true; }) == Result::Gone);
  assert(writes.acquire(42, 1, false, deadline(), live) == Result::Ready);
  writes.disconnect(1);
  assert(writes.acquire(42, 2, true, deadline(), live) == Result::Ready);
  writes.release(42, 2);
}
