// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

// Diagnostic builds only. The record number is a session-local identity, not a
// Mach name. Anonymous tables never export addresses. All port, message and
// reply table operations are serialized by the existing IPC lock.
namespace idroid::dragtrace { struct QueueProbe; }
#ifdef IDROID_DRAG_TRACE
#include <atomic>
#include <cstdint>
#include <cstddef>
#include <cstdlib>
#include <fcntl.h>
#include <new>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <pthread.h>
#endif

namespace idroid::dragtrace {
enum Kind : uint64_t {
  Input = 1, Emit, Hid, Notification, Port, Enqueue, Take, Delivered, Failed,
  Wait, SpinEnd, WaitEnd, Swap, Layer, SurfaceWrite, DirectCall, DirectEnd,
  QueueSignal, Rejected,
  // Only a cooperating producer can witness its input and layer revision.
  Consumed, Revision, HookPost, HookJoin, HookDrain, HookOverflow,
  QueueOpen, QueueWrite, QueueHead, SwapBegin, SwapLink, SwapEnd,
  // The kernel never supplies the client's dispatch or logical state.
  ModelState, BatchBegin, ClientPop,
};
constexpr size_t kSize = 16u << 20;
constexpr size_t kHeader = 4096;
constexpr uint64_t kFormat = 0x3143525447524449ULL; // IDRGTRC1
struct Record {
  uint64_t serial, time, actor, kind, a, b, c, d;
};
static_assert(sizeof(Record) == 64);
constexpr uint64_t kLimit = (kSize - kHeader) / sizeof(Record);
struct File {
  uint64_t format, armed, count, lost, pids[4];
  char padding[kHeader - 64];
  Record rows[kLimit];
};
static_assert(sizeof(File) == kSize);
static_assert(std::atomic<uint64_t>::is_always_lock_free);

// An exhausted probe window invalidates the whole capture,
// even if the two events would otherwise appear to match.
struct Table {
  struct Slot { const void* key; uint64_t value; };
  static constexpr size_t kSlots = 32768;
  Slot slots[kSlots];
  Slot* find(const void* key, bool insert = false) {
    const auto start = ((uint64_t(reinterpret_cast<uintptr_t>(key)) >> 3) *
                        0x9e3779b97f4a7c15ULL) >> 49;
    Slot* empty = nullptr;
    for (size_t i = 0; i < 8; ++i) {
      Slot& s = slots[(start+i) % kSlots];
      if (s.key == key) return &s;
      if (!s.key && !empty) empty = &s;
    }
    return insert ? empty : nullptr;
  }
  uint64_t get(const void* key) {
    Slot* s = key ? find(key) : nullptr;
    return s ? s->value : 0;
  }
  void erase(const void* key) {
    if (!key) return;
    if (Slot* s = find(key)) *s = {};
  }
  void put(const void* key, uint64_t value, File& file) {
    if (!key || !value) return;
    if (Slot* s = find(key, true)) *s = {key, value};
    else __atomic_fetch_add(&file.lost, 1, __ATOMIC_RELAXED);
  }
};
struct State {
  Table packets, replies;
  struct Channel { uint32_t generation; uint64_t serial, hook; } channels[65536];
};
inline State* state;
inline File* file;
// Set once before processes fork. No creation, truncation or environment
// override of an existing session. A capture starts disabled, with a host PID
// allow-list, and has one arm/stop cycle. Only use an app-private file.
inline bool attach(const char* path) {
  if (!path || !*path || file) return false;
  int fd = open(path, O_RDWR | O_NOFOLLOW | O_CLOEXEC);
  if (fd < 0) return false;
  struct stat s{};
  bool ok = fstat(fd, &s) == 0 && S_ISREG(s.st_mode) && s.st_size == kSize &&
            s.st_uid == geteuid() && !(s.st_mode & 0077) && s.st_nlink == 1;
  void* mapped = ok ? mmap(nullptr, kSize, PROT_READ|PROT_WRITE, MAP_SHARED, fd, 0) : MAP_FAILED;
  close(fd);
  if (mapped == MAP_FAILED) return false;
  File* f = ::new (mapped) File;
  if (f->format != kFormat || f->armed || f->count || f->lost) {
    munmap(mapped, kSize);
    return false;
  }
  void* mem = mmap(nullptr, sizeof(State), PROT_READ|PROT_WRITE, MAP_ANONYMOUS|MAP_SHARED, -1, 0);
  if (mem == MAP_FAILED) { munmap(mapped, kSize); return false; }
  state = ::new (mem) State{};
  file = f;
  return true;
}
inline bool enabled() {
  if (!file || __atomic_load_n(&file->armed, __ATOMIC_ACQUIRE) != 1) return false;
  const uint64_t pid = getpid();
  for (uint64_t watched : file->pids) if (watched == pid) return true;
  return false;
}
inline uint64_t write(Kind kind, uint64_t a=0, uint64_t b=0, uint64_t c=0, uint64_t d=0) {
  if (!enabled()) return 0;
  uint64_t ix = __atomic_fetch_add(&file->count, 1, __ATOMIC_RELAXED);
  if (ix >= kLimit) {
    __atomic_fetch_add(&file->lost, 1, __ATOMIC_RELAXED);
    return 0;
  }
  timespec ts{};
  clock_gettime(CLOCK_MONOTONIC, &ts);
#ifdef __APPLE__
  uint64_t tid = 0;
  pthread_threadid_np(nullptr, &tid);
#else
  const uint64_t tid = gettid();
#endif
  Record& r = file->rows[ix];
  r.time = uint64_t(ts.tv_sec)*1000000000 + ts.tv_nsec;
  r.actor = (uint64_t(getpid()) << 32) | uint32_t(tid);
  r.kind = kind;
  r.a = a; r.b = b; r.c = c; r.d = d;
  __atomic_store_n(&r.serial, ix+1, __ATOMIC_RELEASE);
  return ix+1;
}
inline uint64_t channel(uint32_t index, uint32_t gen) {
  if (!enabled() || !index || index >= 65536) return 0;
  auto& ch = state->channels[index];
  if (!ch.serial || ch.generation != gen) ch = {gen, write(Port), 0};
  return ch.serial;
}
inline void forget(const void* msg) { if (state) state->packets.erase(msg); }
inline void release(const void* entry) { if (state) state->replies.erase(entry); }
inline uint64_t request(const void* entry) {
  if (!enabled()) return 0;
  const auto token = state->replies.get(entry);
  if (!token || token > kLimit) return 0;
  const auto& receive = file->rows[token-1];
  if (__atomic_load_n(&receive.serial, __ATOMIC_ACQUIRE) != token ||
      receive.kind != Take || (receive.actor >> 32) != uint64_t(getpid())) return 0;
  return token;
}
inline uint64_t queue(const void* msg, uint64_t dest, uint32_t opcode, uint64_t link) {
  if (!state) return 0;
  forget(msg);
  if (!dest) return 0;
  const uint64_t token = write(Enqueue, dest, opcode, link);
  state->packets.put(msg, token, *file);
  return token;
}
inline uint64_t take(const void* msg, const void* once, uint64_t waiting) {
  if (!state) return 0;
  const uint64_t token = state->packets.get(msg);
  forget(msg);
  if (once) release(once);
  if (!token || !enabled()) return 0;
  const uint64_t id = write(Take, token, waiting, once != nullptr);
  if (once) state->replies.put(once, id, *file);
  return id;
}
inline thread_local uint64_t input, notification, call, packet;
// A watcher can receive a single ready indication for several messages.
// A port and each of its sets have independent pending indications.
inline void posted(uint32_t index, uint32_t generation, bool pending, bool queued) {
  const uint64_t route = channel(index, generation);
  if (!route) {
    if (state && index < 65536) state->channels[index].hook = 0;
    return;
  }
  auto& hook = state->channels[index].hook;
  if (!queued) {
    hook = 0;
    write(HookOverflow, route, packet);
  } else if (pending) {
    write(HookJoin, route, packet, hook);
  } else {
    hook = write(HookPost, route, packet);
  }
}
inline void drained(uint32_t index, uint32_t generation, bool ready) {
  const uint64_t route = channel(index, generation);
  if (!route) {
    if (state && index < 65536) state->channels[index].hook = 0;
    return;
  }
  auto& hook = state->channels[index].hook;
  write(HookDrain, route, hook, ready);
  hook = 0;
}

// One service mapping, serialized by the HID lock. Only start a
// history at a known empty queue. Keep unlabelled entries in that history
// too, or a head advance could be attributed to the wrong input.
struct QueueProbe {
  uint64_t id = 0;
  void before(uint32_t capacity, uint32_t head, uint32_t tail) {
    if (!id && input && head == tail) id = write(QueueOpen, capacity, head);
    sample(head, tail);
  }
  void pushed(uint64_t hid, uint32_t tail, uint32_t next) const {
    if (id) write(QueueWrite, id, hid, tail, next);
  }
  void sample(uint32_t head, uint32_t tail, uint64_t begin = 0) const {
    if (id) write(QueueHead, id, head, tail, begin);
  }
};

struct Context {
  uint64_t& slot;
  uint64_t old;
  Context(uint64_t& s, uint64_t value) : slot(s), old(s) { slot = value; }
  ~Context() { slot = old; }
  Context(const Context&) = delete;
};
} // namespace idroid::dragtrace
#endif
