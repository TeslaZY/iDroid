// SPDX-License-Identifier: GPL-3.0-or-later
// Mac only. Exercise the tracing primitives with test-owned Mach ports and
// a detached CALayer. No iDroid process, firmware or desktop automation.
#import <QuartzCore/QuartzCore.h>
#include <IOKit/IODataQueueClient.h>
#include <array>
#include <deque>
#include <mach/mach.h>
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <chrono>
#include <thread>
#include "drag_trace.h"
#include "pointer_pacer.h"

namespace tr = idroid::dragtrace;

static mach_port_t make_port() {
  mach_port_t port = MACH_PORT_NULL;
  assert(mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) == KERN_SUCCESS);
  assert(mach_port_insert_right(mach_task_self(), port, port, MACH_MSG_TYPE_MAKE_SEND) == KERN_SUCCESS);
  return port;
}
static void send_to(mach_port_t port, mach_port_t reply, int opcode, bool once = false) {
  mach_msg_header_t h{};
  h.msgh_bits = MACH_MSGH_BITS(once ? MACH_MSG_TYPE_MOVE_SEND_ONCE : MACH_MSG_TYPE_COPY_SEND,
                              reply ? MACH_MSG_TYPE_MAKE_SEND_ONCE : 0);
  h.msgh_remote_port = port;
  h.msgh_local_port = reply;
  h.msgh_size = sizeof(h);
  h.msgh_id = opcode;
  assert(mach_msg(&h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(h), 0, 0, 1000, 0) == MACH_MSG_SUCCESS);
}
static mach_port_t recv_from(mach_port_t port, int opcode) {
  struct { mach_msg_header_t h; mach_msg_max_trailer_t trailer; } packet{};
  assert(mach_msg(&packet.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(packet), port, 2000, 0) ==
         MACH_MSG_SUCCESS);
  assert(packet.h.msgh_id == opcode);
  return packet.h.msgh_remote_port;
}

static bool workload;
static int notification, req[2], rep[2], slot[2];
static uint64_t notice, waiting;
static mach_port_t hid;
static std::atomic<bool> ready;
namespace ipc {
// Stub only the transport of the test HID queue. Its actual producer is
// included below, from this checkout's kernel/iokit.cpp.
static void kernel_send(uint32_t, uint32_t, const uint8_t*, uint32_t) {
  if (workload) return;
  notice = tr::queue(&notification, tr::channel(7, 1), 0, tr::notification);
  assert(notice);
  tr::write(tr::QueueSignal, notice, tr::channel(7, 1));
  send_to(hid, 0, 90);
}
}
namespace dragtrace = idroid::dragtrace;
#include "queue.inc"

// The client reads entries with the public macOS API, not by looking into
// the writer's storage. The payload is an opaque test input ordinal.
static uint64_t dequeue(uint32_t* q) {
  uint64_t result = 0;
  uint32_t bytes = sizeof(result);
  auto* queue = reinterpret_cast<IODataQueueMemory*>(q);
  assert(IODataQueueDataAvailable(queue));
  assert(IODataQueueDequeue(queue, &result, &bytes) == kIOReturnSuccess);
  assert(bytes == sizeof(result));
  return result;
}

@interface PositionObserver : NSObject
@property(nonatomic) unsigned changes;
@end
@implementation PositionObserver
- (void)observeValueForKeyPath:(NSString*)path ofObject:(id)obj
                        change:(NSDictionary*)change context:(void*)context {
  ++_changes;
}
@end

@interface RevisionLayer : CALayer
@property(nonatomic) NSUInteger displays;
@end
@implementation RevisionLayer
- (void)display {
  ++_displays;
  [super display];
}
@end

// An isolated model tree, in memory. Do not save or sample the desktop.
using Pixels = std::array<unsigned char, 64 * 48 * 4>;
static Pixels snapshot(CALayer* root) {
  Pixels bytes = {};
  auto space = CGColorSpaceCreateDeviceRGB();
  auto ctx = CGBitmapContextCreate(bytes.data(), 64, 48, 8, 64*4, space,
                                    kCGImageAlphaPremultipliedLast);
  assert(ctx);
  [root renderInContext:ctx];
  CGContextRelease(ctx);
  CGColorSpaceRelease(space);
  return bytes;
}

// Stress independent queue lifetimes at one address. Compare the decoder
// against the IDs read by the actual client, including explicitly discarded
// entries. No data from the client is ever written into the trace.
static void exercise_heads() {
  workload = true;
  std::array<uint32_t, 128> words{};
  unsigned wraps = 0, full = 0, discarded = 0, reads = 0, at_end = 0;
  for (uint32_t capacity : {48u, 64u, 100u, 128u, 132u, 252u}) {
    tr::QueueProbe probe;
    words.fill(0);
    words[0] = capacity;
    auto* q = reinterpret_cast<IODataQueueMemory*>(words.data());
    std::deque<uint64_t> expected;
    auto pop = [&](bool discard) {
      const auto head = words[1];
      assert(IODataQueuePeek(q) != nullptr && words[1] == head);
      uint64_t result[4] = {};
      uint32_t size = 1;
      assert(IODataQueueDequeue(q, result, &size) != kIOReturnSuccess && words[1] == head);
      size = sizeof(result);
      if (discard) {
        assert(IODataQueueDequeue(q, nullptr, nullptr) == kIOReturnSuccess);
        ++discarded;
      } else {
        assert(IODataQueueDequeue(q, result, &size) == kIOReturnSuccess);
        assert(result[0] == expected.front());
        ++reads;
      }
      printf("%llu\n", expected.front());
      expected.pop_front();
    };
    for (unsigned i = 0; i < 1024; ++i) {
      uint64_t body[4] = {};
      if (i % 7 != 6) {
        body[0] = tr::write(tr::Input, 1);
        tr::write(tr::Emit, body[0]);
      }
      tr::Context context(tr::input, body[0]);
      const auto old = words[2];
      const auto bytes = 8 + 4 * (i%7);
      if (data_queue_put(words.data(), capacity, 1, body, bytes, &probe)) {
        expected.push_back(body[0]);
        wraps += words[2] < old;
        at_end += words[2] == capacity;
      } else {
        ++full;
        if (body[0]) tr::write(tr::Rejected, body[0]);
      }
      if (i%4 == 3) {
        for (int k = 0; k < 3 && !expected.empty(); ++k) pop((i + k)%9 == 0);
      }
    }
    while (!expected.empty()) pop(false);
    probe.sample(words[1], words[2]);
    assert(!IODataQueueDataAvailable(q));
  }
  assert(wraps && full && discarded && at_end);
  fprintf(stderr, "reads=%u discarded=%u wraps=%u full=%u at_end=%u\n", reads, discarded, wraps, full, at_end);
}

// The old trace records the tail only. Start at its first known offset
// with an empty queue, then replay every later packet at two read cadences.
// Supply test ordinals and padding only, with the original entry lengths.
static void replay_tails(unsigned group) {
  workload = true;
  constexpr uint32_t capacity = 0x10000 - 12 - 28;
  std::array<uint32_t, 0x10000/4> words{};
  words[0] = capacity;
  uint32_t buttons, expected;
  assert(scanf("%u%u", &buttons, &expected) == 2 && expected <= capacity);
  words[1] = words[2] = expected;
  auto* q = reinterpret_cast<IODataQueueMemory*>(words.data());
  unsigned pushes = 0, reads = 0, batches = 0, wraps = 0, held = 0;
  auto drain = [&] {
    ++batches;
    while (IODataQueueDataAvailable(q)) {
      uint32_t copy[34]{}, size = sizeof(copy);
      assert(IODataQueueDequeue(q, copy, &size) == kIOReturnSuccess);
      assert(copy[0] == ++reads);
    }
  };
  uint32_t next;
  while (scanf("%u%u", &next, &expected) == 2) {
    const uint32_t size = 28 + 48 + (next == buttons ? 0 : 28 + 32);
    const uint32_t body[34] = {++pushes};
    held += next;
    assert(data_queue_put(words.data(), capacity, 1, body, size));
    assert(words[2] == expected);
    if (pushes % group == 0) drain();
    wraps += words[2] == size + 4;
    buttons = next;
  }
  if (IODataQueueDataAvailable(q)) drain();
  assert(pushes && reads == pushes && words[1] == words[2]);
  printf("%u %u %u %u\n", pushes, held, batches, wraps);
}

int main(int argc, char** argv) {
  assert(argc == 3);
  const int mode = atoi(argv[2]);
  assert(tr::attach(argv[1]));
  assert(!tr::enabled() && tr::write(tr::Input, 1) == 0);
  if (mode == 8 || mode == 9) {
    replay_tails(mode == 8 ? 1 : 8);
    return 0;
  }
  tr::file->pids[0] = getpid();
  __atomic_store_n(&tr::file->armed, 1, __ATOMIC_RELEASE);
  if (mode == 5) {
    exercise_heads();
    __atomic_store_n(&tr::file->armed, 0, __ATOMIC_RELEASE);
    assert(tr::file->lost == 0);
    return 0;
  }
  @autoreleasepool {
    using namespace idroid::hostlink;
    hid = make_port();
    mach_port_t server = make_port(), client = make_port();
    uint64_t recv_notice = 0, used = 0, received_first = 0;
    uint32_t queue[35]{128};
    tr::QueueProbe probe;
    std::atomic<bool> published{false};
    std::thread receiver([&] {
      waiting = tr::write(tr::Wait, tr::channel(7, 1));
      tr::write(tr::SpinEnd, waiting, 0);
      ready.store(true, std::memory_order_release);
      recv_from(hid, 90);
      tr::write(tr::WaitEnd, waiting);
      while (!published.load(std::memory_order_acquire)) std::this_thread::yield();
      recv_notice = tr::take(&notification, nullptr, waiting);
      tr::write(tr::Delivered, recv_notice);
      // Only this owner knows which reads it grouped into one operation
      // and whether an item was delivered to the gesture handler at all.
      auto batch = tr::write(tr::BatchBegin, probe.id, recv_notice);
      auto head = queue[1];
      received_first = dequeue(queue);
      tr::write(tr::ClientPop, batch, received_first, head, queue[1]);
      if (mode == 6) batch = tr::write(tr::BatchBegin, probe.id, recv_notice);
      head = queue[1];
      if (mode == 7) {
        auto* q = reinterpret_cast<IODataQueueMemory*>(queue);
        assert(IODataQueueDequeue(q, nullptr, nullptr) == kIOReturnSuccess);
        tr::write(tr::ClientPop, batch, 0, head, queue[1]);
        used = received_first;
      } else {
        used = dequeue(queue);
        tr::write(tr::ClientPop, batch, used, head, queue[1]);
      }
      assert(!IODataQueueDataAvailable(reinterpret_cast<IODataQueueMemory*>(queue)));
    });
    while (!ready.load(std::memory_order_acquire)) std::this_thread::yield();
    std::this_thread::sleep_for(std::chrono::milliseconds(3));

    PointerPacer pacer(120);
    PointerPacer::Source source{};
    Input in{};
    in.kind = Input::kPointer;
    in.source = 4;
    in.a = in.b = 1;
    auto post = [&](const Input& e) {
      tr::write(tr::Emit, e.drag_number);
      tr::Context current(tr::input, e.drag_number);
      assert(data_queue_put(queue, 128, 1, &e.drag_number, sizeof(e.drag_number), &probe));
    };
    const auto first = in.drag_number = tr::write(tr::Input, 1);
    pacer.submit(source, in, 10000, post);
    const auto next = in.drag_number = tr::write(tr::Input, 1);
    pacer.submit(source, in, 10050, post);
    pacer.flush(post);
    assert(queue[2] == 24);
    published.store(true, std::memory_order_release);
    receiver.join();
    // Consume both reports from one notification. The fixture knows which
    // report it used. The kernel observing the notification cannot know.
    assert(received_first == first && used == (mode == 7 ? first : next));
    assert(queue[1] == queue[2]);
    probe.sample(queue[1], queue[2]);
    uint64_t requests[2], replies[2];
    mach_port_t reply[2];
    for (int j = 0; j < 2; ++j) {
      requests[j] = tr::queue(&req[j], tr::channel(8, 1), 101, 0);
      {
        tr::Context source(tr::packet, requests[j]);
        tr::posted(8, 1, j != 0, true);
      }
      send_to(server, client, 101);
      reply[j] = recv_from(server, 101);
      const auto t = tr::take(&req[j], &slot[j], 0);
      tr::write(tr::Delivered, t);
    }
    tr::drained(8, 1, true);
    // Identical message IDs, one common reply destination, reverse order.
    for (int j : {1,0}) {
      auto token = tr::request(&slot[j]);
      tr::release(&slot[j]);
      assert(token && !tr::request(&slot[j]));
      replies[j] = tr::queue(&rep[j], tr::channel(9, 1), 201, token);
      send_to(reply[j], 0, 201, true);
      recv_from(client, 201);
      auto t = tr::take(&rep[j], nullptr, 0);
      tr::write(tr::Delivered, t);
    }
    assert(tr::channel(9, 1) != tr::channel(9, 2));
    // This producer owns every mutation. Its logical generation is an
    // observation of its own model, not a QuartzCore-private counter.
    CALayer* root = [CALayer layer];
    RevisionLayer* layer = [RevisionLayer layer];
    CALayer* child = [CALayer layer];
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    root.frame = CGRectMake(0,0,64,48);
    layer.frame = CGRectMake(0,0,20,16);
    child.frame = CGRectMake(1,1,8,8);
    CGColorRef white = CGColorCreateGenericGray(1, 1);
    CGColorRef black = CGColorCreateGenericGray(0, 1);
    layer.backgroundColor = white;
    child.backgroundColor = black;
    CGColorRelease(white);
    CGColorRelease(black);
    [root addSublayer:layer];
    [layer addSublayer:child];
    [CATransaction commit];
    PositionObserver* observer = [PositionObserver new];
    [layer addObserver:observer forKeyPath:@"position" options:0 context:nullptr];
    unsigned revision = 0;
    Pixels previous = {};
    for (int j = 0; j < 2; ++j) {
      const auto link = tr::write(tr::Consumed, used, recv_notice, requests[j], replies[j]);
      const CGPoint target = CGPointMake(12 + (mode == 1 ? j : 0), 8);
      const CGPoint before = layer.position;
      const float opacity = child.opacity;
      const NSUInteger old_displays = layer.displays;
      [CATransaction begin];
      [CATransaction setDisableActions:YES];
      if (mode != 4 || !CGPointEqualToPoint(before, target)) layer.position = target;
      if (j && mode == 2) child.opacity = 0;
      if (!j || mode == 3) [layer setNeedsDisplay];
      const bool dirty = layer.needsDisplay;
      [layer displayIfNeeded];
      [CATransaction commit];
      const auto pixels = snapshot(root);
      const bool moved = !CGPointEqualToPoint(before, layer.position);
      const bool changed = opacity != child.opacity;
      const NSUInteger draws = layer.displays - old_displays;
      const bool different = pixels != previous;
      if (moved || changed || dirty || draws) ++revision;
      assert(different == (!j || mode == 1 || mode == 2));
      assert(draws == (!j || mode == 3 ? 1u : 0u));
      previous = pixels;
      tr::write(tr::ModelState, link, moved | (changed<<1) | (dirty<<2), draws, different);
      const auto call = tr::write(tr::DirectCall, 300);
      const auto begin = tr::write(tr::SwapBegin, j+1, call, 0, 1);
      probe.sample(queue[1], queue[2], begin);
      const auto end = tr::write(tr::SwapEnd, j+1, call, 0, 1);
      probe.sample(queue[1], queue[2], end);
      auto frame = tr::write(tr::Swap, 1000+j, j+1, 5, call);
      tr::write(tr::SwapLink, end, frame);
      tr::write(tr::Layer, frame, 0, 5, (uint64_t{1} << 32) | 17);
      tr::write(tr::DirectEnd, call);
      tr::write(tr::Revision, link, frame, 1, revision);
    }
    [layer removeObserver:observer forKeyPath:@"position"];
    printf("position notifications=%u\n", observer.changes);
    assert(observer.changes == (mode == 1 ? 2u : 1u));
    for (auto port : {hid, server, client}) {
      assert(mach_port_deallocate(mach_task_self(), port) == KERN_SUCCESS);
      assert(mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS);
    }
    __atomic_store_n(&tr::file->armed, 0, __ATOMIC_RELEASE);
    assert(tr::file->lost == 0);
    printf("records=%llu revision=%u\n",tr::file->count,revision);
  }
}
