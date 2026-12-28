// SPDX-License-Identifier: GPL-3.0-or-later
// Compile the actual SwapEnd state reader with stand-ins for display outputs.
#include <cassert>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <utility>
#include <vector>
#include "drag_trace.h"

namespace dragtrace = idroid::dragtrace;
namespace identity { bool mac() {return true;} }
namespace iosurface {
struct Props { unsigned width, height, plane_count, bytes_per_row; };
bool hold(unsigned, Props*, void**) {return false;}
void unhold(unsigned) {}
}
namespace scaler { bool knows(const iosurface::Props&) {return false;} }
bool valid_picture_layout(const iosurface::Props&) {return false;}
bool said_before(uint64_t) {return true;}
void logf(const char*, ...) {}
constexpr unsigned kPanelWidth = 3408, kPanelHeight = 2272;
struct SwapLayer {
  unsigned surface, src[4], dst[4];
  std::shared_ptr<void> held;
  bool ycbcr, presentable=false;
};
struct SwapEvent { uint64_t name, value; };
struct Swap {
  unsigned id=0, surface=0;
  uint64_t requested=0, observation=0;
  std::vector<SwapLayer> layers;
  std::vector<SwapEvent> waits, signals;
};
namespace Composer { bool composes(const Swap&) {return false;} }
static uint64_t swap_event_name(unsigned port) {return port;}
static unsigned cursors, submitted;
static Swap latest;
static void update_cursor_layer(const std::vector<uint8_t>&, unsigned, size_t) {++cursors;}
static void swap_end(Swap s) {++submitted; latest=std::move(s);}

#ifdef IDROID_DRAG_TRACE
struct Service {uint32_t* queue; dragtrace::QueueProbe probe;};
std::mutex g_hid_lock;
std::vector<Service> g_hid;
namespace trap {
bool copy_in(void* out, uint64_t src, size_t n) {
  std::memcpy(out, reinterpret_cast<const void*>(src), n);
  return true;
}
}
#include "observe.inc"
#endif

static void read_swap(size_t delta, unsigned mask, unsigned event) {
  cursors = submitted = 0;
  latest = {};
  std::vector<uint8_t> inband(0x2d0 + delta);
  uint32_t ids[5] = {7, 8, 9, 0, 0}; // A previous desktop is still named.
  uint64_t stamps[7]{};
  memcpy(inband.data()+0x14c+delta, &mask, sizeof(mask));
  if (event) memcpy(inband.data()+(event==1 ? 0x2a8 : 0x2bc)+delta, &event, sizeof(event));
#include "swap.inc"
}

int main(int argc, char** argv) {
#ifdef IDROID_DRAG_TRACE
  assert(argc == 2 && dragtrace::attach(argv[1]));
  dragtrace::file->pids[0] = getpid();
  __atomic_store_n(&dragtrace::file->armed, 1, __ATOMIC_RELEASE);
  uint32_t q[3] = {128, 0, 0};
  g_hid.push_back({q, {}});
  g_hid[0].probe.id = dragtrace::write(dragtrace::QueueOpen, 128, 0);
#endif
  for (unsigned delta : {0u, 0x40u}) {
    for (unsigned mask : {0u, 1u, 2u, 3u}) {
      for (unsigned event : {0u, 1u, 2u}) {
        read_swap(delta, mask, event);
        assert(cursors == bool(mask & 2));
        assert(submitted == (mask != 2 || event));
        assert(latest.surface == (mask == 2 ? 0u : 8u));
        assert(latest.waits.size() == (event == 1));
        assert(latest.signals.size() == (event == 2));
      }
    }
  }
#ifdef IDROID_DRAG_TRACE
  __atomic_store_n(&dragtrace::file->armed, 0, __ATOMIC_RELEASE);
#endif
}
