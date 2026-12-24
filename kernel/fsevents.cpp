// SPDX-License-Identifier: GPL-3.0-or-later
#include "fsevents.h"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <fcntl.h>
#include <new>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <unistd.h>

#include "commpage.h"
#include "fileport.h"
#include "lock.h"
#include "path.h"
#include "proc.h"
#include "shm.h"
#include "signals.h"
#include "trap.h"

namespace idroid::fsevents {
namespace {

namespace d = idroid::darwin;
using trap::Sys;
constexpr unsigned kWatchCount = 8, kCapacity = 256, kEventTypes = 16, kDeviceLimit = 32;

struct Watch {
  uint64_t cookie, latest, start;
  pid_t owner;
  uint32_t mask;
  bool compact;
  uint8_t devices;
  uint32_t excluded[kDeviceLimit];
};

struct Bus {
  shm::Lock lock;
  std::atomic<uint32_t> interest{}, sequence{};
  uint64_t tail = 0, latest = 0;
  Watch watchers[kWatchCount]{};
  Event events[kCapacity];
};
Bus* bus = nullptr;

// A relay's sending end belongs only to the host process running its thread.
// Fork may retain guest read ends, but a child must not keep a writer alive.
Lock relay_lock;
struct Relay { int writer = -1; unsigned slot; uint64_t cookie; };
Relay relays[kWatchCount];
std::atomic<int> senders[kWatchCount]{};

void update_interest() {
  uint32_t mask = 0;
  for (auto& w : bus->watchers) if (w.cookie) mask |= w.mask;
  bus->interest.store(mask, std::memory_order_release);
}

uint64_t socket_cookie(int fd) {
  uint64_t cookie = 0;
  socklen_t size = sizeof(cookie);
  return getsockopt(fd, SOL_SOCKET, SO_COOKIE, &cookie, &size) == 0 ? cookie : 0;
}

Watch* find(uint64_t cookie) {
  if (cookie)
    for (auto& w : bus->watchers) if (w.cookie == cookie) return &w;
  return nullptr;
}

bool accepts(const Watch& w, const Event& e) {
  if (e.type == Type::Dropped) return true;
  if (!(w.mask & (1u << static_cast<unsigned>(e.type)))) return false;
  for (unsigned i = 0; i < w.devices; ++i)
    if (w.excluded[i] == e.from.device) return false;
  return true;
}

bool readable_peer(int writer) {
  pollfd p{writer, 0, 0};
  int ready;
  do ready = poll(&p, 1, 0); while (ready < 0 && errno == EINTR);
  return ready >= 0 && !(p.revents & (POLLERR | POLLHUP | POLLNVAL));
}

bool send_packet(int writer, const Packet& p) {
  for (;;) {
    ssize_t n = send(writer, p.data, p.length, MSG_DONTWAIT | MSG_NOSIGNAL);
    if (n >= 0) return static_cast<size_t>(n) == p.length;
    if (errno == EINTR) continue;
    if (errno != EAGAIN) return false;
    pollfd ready{writer, POLLOUT, 0};
    // Waiting here does not hold the arena lock or slow future publishers.
    if (poll(&ready, 1, 500) < 0 && errno != EINTR) return false;
    if (ready.revents & (POLLERR | POLLHUP | POLLNVAL)) return false;
  }
}

void* relay_thread(void* opaque) {
  auto* relay = static_cast<Relay*>(opaque);
  const Relay self = *relay;  // its entry is reserved until this thread releases it
  uint64_t cursor;
  {
    shm::Hold hold(bus->lock);
    cursor = bus->watchers[self.slot].start;
  }
  Packet packet;
  Event event;
  while (readable_peer(self.writer)) {
    uint32_t seq;
    bool ready = false, compact = false;
    {
      shm::Hold hold(bus->lock);
      const Watch& w = bus->watchers[self.slot];
      if (w.cookie != self.cookie) break;
      if (bus->tail - cursor > kCapacity) {
        event.type = Type::Dropped;
        event.pid = 0;
        cursor = bus->tail;  // the client will rescan; do not replay a partial prefix
        ready = true;
      } else {
        for (; cursor != bus->tail; ++cursor) {
          const Event& next = bus->events[cursor % kCapacity];
          if (!accepts(w, next)) continue;
          event = next;
          compact = w.compact;
          ++cursor;
          ready = true;
          break;
        }
      }
      seq = bus->sequence.load(std::memory_order_relaxed);
    }
    if (!ready) {
      // A peer close also has to retire the watcher when the filesystem is idle.
      shm::wait_raw(&bus->sequence, seq, 500000000);
      continue;
    }
    packet.encode(event, compact);
    if (!send_packet(self.writer, packet)) break;
  }
  {
    shm::Hold hold(bus->lock);
    Watch& w = bus->watchers[self.slot];
    if (w.cookie == self.cookie) w = {};
    update_interest();
  }
  {
    Hold hold(relay_lock);
    close(self.writer);
    relay->writer = -1;
    senders[relay - relays].store(0, std::memory_order_release);
  }
  return nullptr;
}

bool file_info(File& f, const char* host, const struct stat* before) {
  char guest[path::kMax];
  if (!path::strip_root(host, guest) || guest[0] != '/') return false;
  // The daemon's event journal does not describe changes to itself.
  const char* journal = strstr(guest, "/.fseventsd");
  if (journal && (journal[11] == 0 || journal[11] == '/')) return false;
  // fseventsd routes records through the mounted volume's stream. A Mac
  // firmlink needs both the Data device and its path through the Data mount
  // so the daemon can strip that mount point for a device-relative stream.
  const int32_t dev = trap::mounted_volume_dev(guest);
  const char* mount = trap::firmlink_mount(guest);
  const size_t prefix_len = mount ? strlen(mount) : 0;
  const size_t path_len = strlen(guest);
  if (prefix_len + path_len >= sizeof(f.path)) return false;
  struct stat snapshot{};
  if (before) snapshot = *before;
  else if (lstat(host, &snapshot) != 0) return false;
  d::apply_guest_mode(snapshot, host, -1, false);
  f.inode = snapshot.st_ino;
  f.device = static_cast<uint32_t>(dev);
  f.mode = snapshot.st_mode;
  f.uid = snapshot.st_uid;
  if (prefix_len) memcpy(f.path, mount, prefix_len);
  memcpy(f.path + prefix_len, guest, path_len + 1);
  return true;
}

Sys clone_watch(int control, uint64_t argument) {
  if (!bus) return Sys::fail(d::ENOTTY_);
  // The device-wide stream includes names outside a caller's own directories.
  if (proc::cred().euid != 0) return Sys::fail(d::EACCES_);
  // /dev/fsevents uses the kernel's existing /dev/null control stub.
  struct stat opened{}, stub{};
  if (fstat(control, &opened) != 0) return Sys::fail(d::err(errno));
  if (stat("/dev/null", &stub) != 0 || !S_ISCHR(opened.st_mode) || opened.st_rdev != stub.st_rdev)
    return Sys::fail(d::ENOTTY_);
  struct CloneArgs { uint64_t list; int32_t count, depth; uint64_t descriptor; } args;
  static_assert(sizeof(CloneArgs) == 24);
  if (!trap::copy_in(&args, argument, sizeof(args))) return Sys::fail(d::EFAULT_);
  if (args.count < 1 || args.count > 256 || args.depth < 1) return Sys::fail(d::EINVAL_);
  uint8_t actions[kEventTypes]{};
  unsigned count = std::min<unsigned>(args.count, kEventTypes);
  if (!trap::copy_in(actions, args.list, count)) return Sys::fail(d::EFAULT_);
  uint32_t mask = 0;
  for (unsigned i = 0; i < count; ++i) if (actions[i] == 1) mask |= 1u << i;

  int pair[2];
  Hold relay_guard(relay_lock);
  Relay* local = nullptr;
  for (auto& r : relays) if (r.writer < 0) { local = &r; break; }
  if (!local) return Sys::fail(d::ENOSPC_);
  if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair) != 0)
    return Sys::fail(d::err(errno));
  const int writer = fcntl(pair[1], F_DUPFD_CLOEXEC, fileport::kPrivate);
  const int dup_err = errno;
  close(pair[1]);
  if (writer < 0) {
    close(pair[0]);
    return Sys::fail(d::err(dup_err));
  }
  pair[1] = writer;
  auto& sender = senders[local - relays];
  sender.store(writer, std::memory_order_release);
  const uint64_t cookie = socket_cookie(pair[0]);
  int err = 0;
  unsigned slot = kWatchCount;
  if (!cookie) err = d::ENOTSUP_;
  else if (!trap::copy_out(args.descriptor, &pair[0], sizeof(pair[0]))) err = d::EFAULT_;
  else {
    shm::Hold hold(bus->lock);
    for (unsigned i = 0; i < kWatchCount; ++i) {
      Watch& w = bus->watchers[i];
      if (w.cookie && kill(w.owner, 0) < 0 && errno == ESRCH) w = {};
      if (!w.cookie && slot == kWatchCount) slot = i;
    }
    if (slot == kWatchCount) err = d::ENOSPC_;
    else {
      bus->watchers[slot] = {cookie, 0, bus->tail, getpid(), mask, false, 0, {}};
      update_interest();
    }
  }
  if (!err) {
    *local = {pair[1], slot, cookie};
    pthread_t thread;
    if (int e = create_host_thread(&thread, nullptr, relay_thread, local)) {
      local->writer = -1;
      shm::Hold hold(bus->lock);
      bus->watchers[slot] = {};
      update_interest();
      err = d::err(e);
    } else {
      pthread_detach(thread);
    }
  }
  if (err) {
    close(pair[0]);
    close(pair[1]);
    sender.store(0, std::memory_order_release);
    return Sys::fail(err);
  }
  return Sys::ok();
}

}  // namespace

void init() { bus = new (shm::alloc(sizeof(Bus))) Bus; }
void before_fork() { relay_lock.lock(); }
void after_fork(bool child) {
  if (!child) {
    relay_lock.unlock();
    return;
  }
  for (auto& r : relays) {
    if (r.writer >= 0) close(r.writer);
    r.writer = -1;
    senders[&r - relays].store(0, std::memory_order_relaxed);
  }
  new (&relay_lock) Lock();
}

bool internal_fd(int fd) {
  if (fd < fileport::kPrivate) return false;
  for (auto& sender : senders)
    if (sender.load(std::memory_order_acquire) == fd) return true;
  return false;
}

bool interested(Type type) {
  return bus && (bus->interest.load(std::memory_order_acquire) & (1u << static_cast<unsigned>(type)));
}

void publish(Type type, const char* host_path, const struct stat* before, const char* destination) {
  if (!interested(type)) return;
  Event event{};
  if (!file_info(event.from, host_path, before) ||
      (destination && !file_info(event.to, destination, nullptr))) return;
  event.type = type;
  event.pid = proc::self_pid();
  {
    shm::Hold hold(bus->lock);
    event.id = std::max(commpage::absolute_time(), bus->latest + 1);
    bool any = false;
    for (Watch& w : bus->watchers) {
      if (!w.cookie || !accepts(w, event)) continue;
      w.latest = event.id;
      any = true;
    }
    if (!any) return;
    bus->latest = event.id;
    bus->events[bus->tail % kCapacity] = event;
    ++bus->tail;
    bus->sequence.fetch_add(1, std::memory_order_release);
  }
  shm::futex_wake_all(&bus->sequence);
}

void modified(int fd) {
  if (!interested(Type::Content)) return;
  struct stat st;
  if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) return;
  char proc[64], host[path::kMax];
  path::format_proc_self_fd(proc, sizeof(proc), fd);
  ssize_t n = readlink(proc, host, sizeof(host) - 1);
  if (n <= 0 || static_cast<size_t>(n) >= sizeof(host) - 1) return;
  host[n] = 0;
  if (st.st_nlink == 0) return;
  publish(Type::Content, host, &st);
}

bool ioctl(int fd, uint32_t request, uint64_t argument, Sys& result) {
  if (request == kClone) {
    result = clone_watch(fd, argument);
    return true;
  }
  if (request != kGetCurrentId && request != kCompact && request != kExtended &&
      request != kDeviceFilter) return false;
  result = Sys::fail(d::ENOTTY_);
  if (!bus) return true;
  uint64_t cookie = socket_cookie(fd), id = 0;
  uint32_t excluded[kDeviceLimit]{}, count = 0;
  if (request == kDeviceFilter) {
    struct __attribute__((packed)) Filter { uint32_t count; uint64_t devices; } filter;
    if (!trap::copy_in(&filter, argument, sizeof(filter))) {
      result = Sys::fail(d::EFAULT_);
      return true;
    }
    if (filter.count > kDeviceLimit) {
      result = Sys::fail(d::EINVAL_);
      return true;
    }
    count = filter.count;
    if (count && !trap::copy_in(excluded, filter.devices, count * sizeof(excluded[0]))) {
      result = Sys::fail(d::EFAULT_);
      return true;
    }
  }
  {
    shm::Hold hold(bus->lock);
    Watch* w = find(cookie);
    if (!w) return true;
    if (request == kCompact) w->compact = true;
    if (request == kDeviceFilter) {
      w->devices = static_cast<uint8_t>(count);
      std::copy_n(excluded, count, w->excluded);
    }
    id = w->latest;
  }
  result = Sys::ok();
  if (request == kGetCurrentId)
    if (int err = copy_id(true, id, argument, trap::copy_out)) result = Sys::fail(err);
  return true;
}

}  // namespace idroid::fsevents
