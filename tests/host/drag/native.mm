// SPDX-License-Identifier: GPL-3.0-or-later
// Mac only. Exercise the tracing primitives with test-owned Mach ports and
// a detached CALayer. No iDroid process, firmware or desktop automation.
#import <QuartzCore/QuartzCore.h>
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

static int notification, req[2], rep[2], slot[2];
static uint64_t notice, waiting;
static mach_port_t hid;
static std::atomic<bool> ready;
namespace ipc {
// Stub only the transport of the test HID queue. Its actual producer is
// included below, from this checkout's kernel/iokit.cpp.
static void kernel_send(uint32_t, uint32_t, const uint8_t*, uint32_t) {
  notice = tr::queue(&notification, tr::channel(7, 1), 0, tr::notification);
  assert(notice);
  tr::write(tr::QueueSignal, notice, tr::channel(7, 1));
  send_to(hid, 0, 90);
}
}
namespace dragtrace = idroid::dragtrace;
#include "queue.inc"

int main(int argc, char** argv) {
  assert(argc == 2);
  assert(tr::attach(argv[1]));
  assert(!tr::enabled() && tr::write(tr::Input, 1) == 0);
  tr::file->pids[0] = getpid();
  __atomic_store_n(&tr::file->armed, 1, __ATOMIC_RELEASE);
  @autoreleasepool {
    using namespace idroid::hostlink;
    hid = make_port();
    mach_port_t server = make_port(), client = make_port();
    uint64_t recv_notice = 0;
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
    });
    while (!ready.load(std::memory_order_acquire)) std::this_thread::yield();
    std::this_thread::sleep_for(std::chrono::milliseconds(3));
    uint32_t queue[35]{};
    PointerPacer pacer(120);
    PointerPacer::Source source{};
    Input in{};
    in.kind = Input::kPointer;
    in.source = 4;
    in.a = in.b = 1;
    auto post = [&](const Input& e) {
      tr::write(tr::Emit, e.drag_number);
      tr::Context current(tr::input, e.drag_number);
      assert(data_queue_put(queue, 128, 1, &e.drag_number, sizeof(e.drag_number), true));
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
    uint64_t used = 0;
    std::memcpy(&used, queue+7, sizeof(used));
    assert(used == next && first != used);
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
    // Controlled producer ground truth. Track only revisions of this
    // fixture's model position, never infer them from the surface seed.
    CALayer* layer = [CALayer layer];

    unsigned revision = 0;
    for (int j = 0; j < 2; ++j) {
      const auto link = tr::write(tr::Consumed, used, recv_notice, requests[j], replies[j]);
      const CGPoint target = CGPointMake(12 + (getenv("MOVE_AGAIN") ? j : 0), 8);
      const CGPoint before = layer.position;
      [CATransaction begin];
      [CATransaction setDisableActions:YES];
      layer.position = target;
      [CATransaction commit];
      if (!CGPointEqualToPoint(before, layer.position)) ++revision;
      const auto call = tr::write(tr::DirectCall, 300);
      auto frame = tr::write(tr::Swap, 1000+j, j+1, 5, call);
      tr::write(tr::Layer, frame, 0, 5, (uint64_t{1} << 32) | 17);
      tr::write(tr::DirectEnd, call);
      tr::write(tr::Revision, link, frame, 1, revision);
    }
    for (auto port : {hid, server, client}) {
      assert(mach_port_deallocate(mach_task_self(), port) == KERN_SUCCESS);
      assert(mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS);
    }
    __atomic_store_n(&tr::file->armed, 0, __ATOMIC_RELEASE);
    assert(tr::file->lost == 0);
    printf("records=%llu revision=%u\n",tr::file->count,revision);
  }
}
