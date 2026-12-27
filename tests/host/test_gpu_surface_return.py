# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that the host defers IOSurface release while preserving the backing."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "gpu/host/gpu-host.cpp").read_text()


def methods(first, after):
    start = SOURCE.index(first)
    return SOURCE[start:SOURCE.index(after, start)]


HARNESS = r'''
#include <atomic>
#include <algorithm>
#include <cstring>
#include <chrono>
#include <thread>
#include <cassert>
#include <condition_variable>
#include <cstdint>
#include <map>
#include <mutex>
#include <unordered_map>
#include <utility>
#include <vector>

#include "surface_writes.hpp"

using idroid::SurfaceWrites;

struct RgfxSurfacePagesLayout { uint64_t words[17]; };
constexpr int RGFX_CMD_BLOCK_SHARE = 9;
constexpr int RGFX_CMD_BLOCK_UNSHARE = 1, RGFX_CMD_BLOCK_RELEASE = 2;
constexpr int RGFX_EVT_COMPLETE = 3, RGFX_STATUS_OK = 0, RGFX_STATUS_REFUSED = 4;
constexpr uint64_t kSurfaceTotal = 32768, kSurfaceTaken = 32768, kSurfaceClientsAt = 0;
constexpr int kIOReturnSuccess = 0, kIOReturnBadArgument = -1;
#define VERBOSE(...) ((void)0)
#ifdef __APPLE__
#define pthread_setname_np(thread, name) pthread_setname_np(name)
#endif

struct Client {
  uint64_t id = 1;
  uint32_t context = 1;
  unsigned calls = 0;
  bool closed = false;
  std::condition_variable wakes_changed{};
};
struct WireHeader { int type; };
struct RgfxBlockRelease { WireHeader header; uint32_t context; uint64_t offset, size; };
using RgfxBlockGrant = RgfxBlockRelease;

''' + methods("struct Client;", "// A shared event's port") + r'''

struct Host {
  uint64_t ram_size_ = 1024ull << 20;
  std::mutex lock_, surface_lock_, post_lock_, blocks_lock_;
''' + methods("  struct Handoff {", "  std::condition_variable surface_changed_;") + r'''
  std::condition_variable surface_changed_, returns_changed_, blocks_changed_;
  std::atomic<size_t> pending_surface_returns_{0};
  struct Waiter { std::vector<uint8_t> reply; };
  std::map<uint64_t, Waiter> waiters_;
  std::map<uint32_t, SurfaceBlock> surfaces_;
  std::unordered_map<uint64_t, SurfaceBlock*> surfaces_by_offset_;
  SurfaceWrites surface_writes_;
  struct SurfaceReturn { Client* owner; uint32_t surface; uint64_t offset; };
  std::map<uint64_t, SurfaceReturn> surface_returns_;
  uint8_t bytes[16]{};
  uint8_t* region_ = bytes;
  uint64_t posted = 0, reclaimed = 0;
  unsigned unshared = 0, synchronous_releases = 0;
  uint32_t status = RGFX_STATUS_OK;

  void reclaim_block(uint64_t offset, uint64_t size) {
    assert(size == kSurfaceTaken);
    assert(!surfaces_by_offset_.count(offset));
    reclaimed = offset;
  }
  static RgfxBlockRelease bytes_of(RgfxBlockRelease msg) { return msg; }
  uint64_t submit_control(RgfxBlockRelease msg, int kind) {
    assert(msg.header.type == RGFX_CMD_BLOCK_RELEASE && kind == RGFX_EVT_COMPLETE);
    assert(msg.size == kSurfaceTotal);
    SurfaceBlock* b = surfaces_by_offset_.at(msg.offset);
    assert(b->releasing && b->holds.empty() && !b->syncing);
    waiters_[++posted] = {};
    return posted;
  }
  std::vector<uint32_t> grant_order;
  void post(RgfxBlockGrant msg) {
    grant_order.push_back(msg.context);
    if (msg.header.type == RGFX_CMD_BLOCK_SHARE) return;
    assert(msg.header.type == RGFX_CMD_BLOCK_UNSHARE);
    ++unshared;
  }
  template<class Gone>
  void post(RgfxBlockRelease, int, std::vector<uint8_t>*, void*, Gone) {
    ++synchronous_releases;
  }
  uint32_t status_of(const std::vector<uint8_t>&) { return status; }
  bool present_none(const char*, uint64_t) { return false; }
  void store32(uint8_t*, uint32_t) {}

''' + methods("  auto oldest_handoff(", "  // After the close of `c`'s context") + r'''
  SurfaceBlock& add(unsigned id, uint64_t offset) {
    SurfaceBlock& b = surfaces_[id];
    b.offset = offset;
    b.surface = id;
    b.making = false;
    surfaces_by_offset_[offset] = &b;
    return b;
  }
};

static void handoff_test(int scenario) {
  Host h;
  h.reuse_surfaces_ = true;
  Client importer{3, 33}, reader{4, 44};
  SurfaceBlock& b = h.add(90, 1);
  b.serial = 57;
  b.ram_offset = 1024;
  b.length = 8192;
  b.size = 4096;
  b.written = true;
  b.holds[reader.id] = 1;
  b.importer = importer.id;
  b.layout.words[0] = 1;
  assert(h.surface_let_go(reader, 1) == kIOReturnSuccess);
  assert(reader.calls == 1 && h.pending_surface_returns_ == 1 && h.posted == 0);
  assert(b.releasing && h.handoffs_.size() == 1 && h.handoff_bytes_ == b.length);
  RgfxSurfacePagesLayout layout = b.layout;
  if (scenario == 1) ++layout.words[1];
  if (scenario == 2) h.revoke_surface(90);
  if (scenario == 3) ++b.cpu_gen;
  if (scenario == 4) reader.closed = true;
  if (scenario == 5) ++importer.id;
  if (scenario == 6) h.handoffs_.at(90).until = {};
  if (scenario == 7) h.surface_writes_.add(b.writes, 1, 2);
  if (scenario == 8) b.syncing = true;
  const uint64_t ram = scenario == 9 ? 2048 : b.ram_offset;
  bool woke = h.resume_surface(importer, b, ram, b.length, b.size,
                              reinterpret_cast<const uint8_t*>(&layout), sizeof(layout));
  if (scenario) {
    assert(!woke && h.handoffs_.at(90).until == std::chrono::steady_clock::time_point{});
    assert(b.releasing && reader.calls && h.pending_surface_returns_ && h.grant_order.empty());
    return;
  }
  assert(woke && b.serial == 57 && b.written && b.holds.at(3) == 1 && !b.releasing);
  assert((h.grant_order == std::vector<uint32_t>{33, 44}));
  assert(!reader.calls && !h.pending_surface_returns_ && !h.handoff_bytes_ && h.handoffs_.empty());
  assert(h.surface_let_go(importer, 1) == kIOReturnSuccess);
  assert(h.posted == 1 && h.pending_surface_returns_ == 1 && importer.calls == 1);
  assert(!h.resume_surface(importer, b, ram, b.length, b.size,
                           reinterpret_cast<const uint8_t*>(&layout), sizeof(layout)));
  std::unique_lock<std::mutex> hold(h.lock_);
  h.retire_surface_return(h.surface_returns_.begin(), hold);
  assert(!importer.calls && !h.pending_surface_returns_ && h.surfaces_.empty());
}

// A failed admission must not cause a second release. Test both byte and
// count limits, including the surface RAM fraction on a small device.
static void admission_test(unsigned count, uint64_t ram, uint64_t length, uint64_t incoming) {
  Host h;
  h.ram_size_ = ram;
  h.reuse_surfaces_ = true;
  Client importer{3, 33}, reader{4, 44};
  for (unsigned i = 1; i <= count + 1; ++i) {
    auto& b = h.add(i, i);
    b.serial = i + 100;
    b.length = i <= count ? length : incoming;
    b.written = true;
    b.importer = importer.id;
    b.holds[reader.id] = 1;
    assert(h.surface_let_go(reader, i) == kIOReturnSuccess);
  }
  assert(h.posted == 1 && h.surface_returns_.at(1).offset == count + 1);
  assert(h.handoffs_.size() == count && h.handoff_bytes_ == count * length);
  for (unsigned i = 1; i <= count; ++i) {
    auto& b = h.surfaces_.at(i);
    auto layout = b.layout;
    assert(h.resume_surface(importer, b, b.ram_offset, b.length, b.size,
                            reinterpret_cast<const uint8_t*>(&layout), sizeof(layout)));
    assert(b.serial == i + 100 && b.written);
  }
  assert(h.handoff_bytes_ == 0 && h.handoffs_.empty());
  assert(reader.calls == 1 && h.pending_surface_returns_ == 1);
  std::unique_lock<std::mutex> lock(h.lock_);
  h.retire_surface_return(h.surface_returns_.begin(), lock);
  assert(reader.calls == 0 && !h.pending_surface_returns_ && h.surfaces_.size() == count);
}

// Two threads of one client can destroy and recreate the last texture in
// adjacent calls. The original device grant must survive that transition.
static void same_client_test(int scenario) {
  Host h;
  h.reuse_surfaces_ = true;
  Client owner{7, 13}, other{8, 14};
  auto& b = h.add(72, 1);
  b.serial = 42;
  b.length = 278528;
  b.ram_offset = 32768;
  b.size = 4096;
  b.layout.words[0] = 1;
  b.importer = owner.id;
  b.written = true;
  b.holds[owner.id] = 1;
  if (scenario == 1) b.holds[other.id] = 1;
  if (scenario == 2) h.revoke_surface(72);
  if (scenario == 3) h.surface_writes_.add(b.writes, 9, 2);
  if (scenario == 4) ++b.cpu_gen;
  if (scenario == 1) assert(h.surface_let_go(other, 1) == kIOReturnSuccess);
  assert(h.surface_let_go(owner, 1) == kIOReturnSuccess);
  if (scenario >= 1 && scenario <= 4) {
    assert(h.handoffs_.empty() && h.posted == 1);
    return;
  }
  assert(b.releasing && h.handoffs_.size() == 1 && !h.posted && owner.calls == 1);
  auto& until = h.handoffs_.at(72).until;
  // Control expiry independently of test runner scheduling.
  until = std::chrono::steady_clock::now() + std::chrono::seconds(1);
  if (scenario == 5) until = {};
  if (scenario == 6) h.revoke_surface(72);
  auto layout = b.layout;
  if (scenario == 7) ++layout.words[0];
  if (scenario == 8) owner.closed = true;
  auto& client = scenario == 9 ? other : owner;
  bool resumed = h.resume_surface(client, b, b.ram_offset, b.length, b.size,
                                  reinterpret_cast<const uint8_t*>(&layout), sizeof(layout));
  assert(h.grant_order.empty());
  if (scenario) {
    assert(!resumed && b.releasing && !b.importer && owner.calls == 1);
    return;
  }
  assert(resumed && b.written && b.serial == 42 && b.holds.at(owner.id) == 1);
  assert(!b.releasing && !owner.calls && !h.pending_surface_returns_);
  assert(!h.handoff_bytes_ && h.handoffs_.empty());
  h.revoke_surface(72);
  assert(h.surface_let_go(owner, 1) == kIOReturnSuccess && h.posted == 1);
  std::unique_lock<std::mutex> lock(h.lock_);
  h.retire_surface_return(h.surface_returns_.begin(), lock);
  assert(!owner.calls && !h.pending_surface_returns_ && h.surfaces_.empty());
}

int main() {
  for (int i = 0; i <= 9; ++i) same_client_test(i);
  admission_test(32, 2048ull << 20, 4u << 20, 32u << 10);
  admission_test(64, 1024ull << 20, 4096, 4096);
  admission_test(2, 16ull << 20, 1u << 20, 4096);
  for (int i = 0; i <= 9; ++i) handoff_test(i);
  Host h;
  Client owner, other{2};
  SurfaceBlock& b = h.add(11, 1);
  b.holds[owner.id] = 2;
  b.holds[other.id] = 1;
  assert(h.surface_let_go(owner, 1) == kIOReturnSuccess && !h.unshared);
  assert(h.surface_let_go(owner, 1) == kIOReturnSuccess && h.unshared == 1);
  assert(!h.posted && !owner.calls && !b.releasing);

  // The last holder's RPC returns while a writeback is in flight. The host
  // keeps both the block and the release context, including during peer close.
  b.syncing = true;
  assert(h.surface_let_go(other, 1) == kIOReturnSuccess);
  assert(b.releasing && b.release_after_sync == &other && other.calls == 1);
  assert(h.surface_let_go(other, 1) == kIOReturnBadArgument);
  assert(!h.posted && !h.reclaimed && h.surfaces_.count(11));
  assert(!h.synchronous_releases);

  SurfaceBlock& next = h.add(12, 2);
  next.holds[owner.id] = 1;
  assert(h.surface_let_go(owner, 2) == kIOReturnSuccess);
  assert(h.posted == 1 && h.surface_returns_.at(1).owner == &owner && owner.calls == 1);
  assert(!h.reclaimed && next.releasing && h.surfaces_.count(12));
  // The outstanding CPU sync finishes after a later release was submitted.
  b.syncing = false;
  h.post_surface_release(*std::exchange(b.release_after_sync, nullptr), b.surface, b.offset);
  assert(h.posted == 2 && h.pending_surface_returns_ == 2);
  other.closed = true;
  std::unique_lock<std::mutex> hold(h.lock_);
  h.retire_surface_return(h.surface_returns_.find(2), hold);
  assert(!other.calls && !h.surfaces_.count(11) && h.reclaimed == 1);
  assert(owner.calls == 1 && h.pending_surface_returns_ == 1);
  // A refusal keeps the same block and writes alive for a later attempt.
  h.surface_writes_.add(next.writes, 9, 8);
  h.status = RGFX_STATUS_REFUSED;
  h.retire_surface_return(h.surface_returns_.find(1), hold);
  assert(!next.releasing && next.writes.front().second == 8 && h.reclaimed == 1);
  assert(!owner.calls && !h.pending_surface_returns_ && h.waiters_.empty());
  hold.unlock();
  next.holds[owner.id] = 1;
  assert(h.surface_let_go(owner, 2) == kIOReturnSuccess);
  h.status = RGFX_STATUS_OK;
  hold.lock();
  h.retire_surface_return(h.surface_returns_.find(3), hold);
  assert(h.surfaces_.empty() && h.reclaimed == 2 && h.surface_returns_.empty());
  assert(!owner.calls && !h.pending_surface_returns_ && h.waiters_.empty());
}
'''


class SurfaceReturnTest(unittest.TestCase):
    def test_surface_release_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "surface-return.cpp"
            program = Path(tmp) / "surface-return"
            source.write_text(HARNESS)
            subprocess.run(
                [os.environ.get("CXX", "c++"), "-std=c++17", "-pthread", "-Wall", "-Wextra",
                 "-Werror", "-I", str(ROOT / "gpu/host"), str(source), "-o", str(program)],
                check=True,
            )
            subprocess.run([str(program)], check=True)


if __name__ == "__main__":
    unittest.main()
