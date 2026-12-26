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

constexpr int RGFX_CMD_BLOCK_UNSHARE = 1, RGFX_CMD_BLOCK_RELEASE = 2;
constexpr int RGFX_EVT_COMPLETE = 3, RGFX_STATUS_OK = 0, RGFX_STATUS_REFUSED = 4;
constexpr uint64_t kSurfaceTotal = 32768, kSurfaceTaken = 32768, kSurfaceClientsAt = 0;
constexpr int kIOReturnSuccess = 0, kIOReturnBadArgument = -1;
#define VERBOSE(...) ((void)0)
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
  std::mutex lock_, surface_lock_, post_lock_, blocks_lock_;
  std::condition_variable surface_changed_, returns_changed_, blocks_changed_;
  std::atomic<size_t> pending_surface_returns_{0};
  struct Waiter { std::vector<uint8_t> reply; bool done = false; };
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
    assert(b->releasing && b->holds.empty() && !b->busy());
    waiters_[++posted] = {};
    return posted;
  }
  void post(RgfxBlockGrant msg) {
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

''' + methods("  // The client lets go of one ask", "  // After the close of `c`'s context") + r'''
''' + methods("  bool pin_surface_for_warm(", "  int activity_fd_") + r'''
  SurfaceBlock& add(unsigned id, uint64_t offset) {
    SurfaceBlock& b = surfaces_[id];
    b.offset = offset;
    b.surface = id;
    b.making = false;
    surfaces_by_offset_[offset] = &b;
    return b;
  }
};

void warm_release(bool sync, bool sync_first) {
  Host h;
  Client c;
  auto& b = h.add(21, 4);
  b.serial = 7;
  b.syncing = sync;
  b.holds[c.id] = 1;
  assert(h.pin_surface_for_warm(21, 7) && h.pin_surface_for_warm(21, 7));
  assert(h.surface_let_go(c, 4) == kIOReturnSuccess);
  assert(!h.posted && c.calls == 1 && b.deferred_release == &c);
  assert(!h.pin_surface_for_warm(21, 7));
  h.unpin_surface_for_warm(21, 6);  // stale generation
  assert(b.warm_pins == 2);
  h.unpin_surface_for_warm(21, 7);
  if (sync && sync_first) {
    b.syncing = false;
    assert(!b.take_release());
  }
  assert(!h.posted && b.warm_pins == 1);
  h.unpin_surface_for_warm(21, 7);
  if (sync && !sync_first) {
    assert(!h.posted && b.deferred_release == &c);
    b.syncing = false;
    h.post_surface_release(*b.take_release(), b.surface, b.offset);
  }
  h.unpin_surface_for_warm(21, 7);
  assert(h.posted == 1 && !b.take_release() && h.surfaces_.count(21));
  std::unique_lock<std::mutex> hold(h.lock_);
  h.waiters_.at(1).done = true;
  h.retire_surface_return(h.ready_surface_return(), hold);
  assert(!c.calls && h.surfaces_.empty() && !h.pending_surface_returns_);
}

int main() {
  warm_release(false, false);
  warm_release(true, false);
  warm_release(true, true);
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
  assert(b.releasing && b.deferred_release == &other && other.calls == 1);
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
  h.post_surface_release(*b.take_release(), b.surface, b.offset);
  assert(h.posted == 2 && h.pending_surface_returns_ == 2);
  other.closed = true;
  std::unique_lock<std::mutex> hold(h.lock_);
  assert(h.ready_surface_return() == h.surface_returns_.end());
  h.waiters_.at(2).done = true;
  assert(h.ready_surface_return()->first == 2);
  h.retire_surface_return(h.ready_surface_return(), hold);
  assert(!other.calls && !h.surfaces_.count(11) && h.reclaimed == 1);
  assert(owner.calls == 1 && h.pending_surface_returns_ == 1);
  // A refusal keeps the same block and writes alive for a later attempt.
  h.surface_writes_.add(next.writes, 9, 8);
  h.status = RGFX_STATUS_REFUSED;
  assert(h.ready_surface_return() == h.surface_returns_.end());
  h.waiters_.at(1).done = true;
  assert(h.ready_surface_return()->first == 1);
  h.retire_surface_return(h.ready_surface_return(), hold);
  assert(!next.releasing && next.writes.front().second == 8 && h.reclaimed == 1);
  assert(!owner.calls && !h.pending_surface_returns_ && h.waiters_.empty());
  hold.unlock();
  next.holds[owner.id] = 1;
  assert(h.surface_let_go(owner, 2) == kIOReturnSuccess);
  h.status = RGFX_STATUS_OK;
  hold.lock();
  assert(h.ready_surface_return() == h.surface_returns_.end());
  h.waiters_.at(3).done = true;
  assert(h.ready_surface_return()->first == 3);
  h.retire_surface_return(h.ready_surface_return(), hold);
  assert(h.surfaces_.empty() && h.reclaimed == 2 && h.surface_returns_.empty());
  assert(!owner.calls && !h.pending_surface_returns_ && h.waiters_.empty());

  // Context teardown still releases synchronously after all calls finish.
  auto& last = h.add(13, 3);
  last.holds[owner.id] = 1;
  std::unique_lock<std::mutex> surfaces(h.surface_lock_);
  hold.unlock();
  h.surface_drop(owner, last, surfaces);
  assert(!surfaces.owns_lock() && h.synchronous_releases == 1);
  assert(h.reclaimed == 3 && h.surfaces_.empty() && !h.pending_surface_returns_);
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
