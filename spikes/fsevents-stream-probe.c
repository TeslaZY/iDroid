// SPDX-License-Identifier: GPL-3.0-or-later
// Clone and read the Darwin /dev/fsevents stream on a disposable filesystem.
// Build with: xcrun clang -Wall -Wextra -arch arm64 fsevents-stream-probe.c -o fsevents-stream-probe
// Invoke as the guest's root, with a writable parent for the probe's temporary directory.
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/wait.h>
#include <unistd.h>

// Layout and values from Darwin sys/fsevents.h.
struct Clone {
  const uint8_t *actions;
  int32_t count, depth;
  int *fd;
};

struct __attribute__((packed)) Filter {
  uint32_t count;
  const dev_t *devices;
};

struct Event {
  int32_t type, pid;
  unsigned paths;
  uint64_t id, inode;
  uint32_t dev;
  char from[1024], to[1024];
};

static size_t decode(const char *buf, size_t len, struct Event *event) {
  memset(event, 0, sizeof(*event));
  if (len < 10) return 0;
  memcpy(&event->type, buf, sizeof(event->type));
  memcpy(&event->pid, buf + sizeof(event->type), sizeof(event->pid));
  size_t off = 8;
  while (off + 2 <= len) {
    uint16_t tag, size;
    memcpy(&tag, buf + off, 2);
    off += 2;
    if (tag == 0xb33f) return off;
    if (off + 2 > len) return 0;
    memcpy(&size, buf + off, 2);
    off += 2;
    if (off + size > len) return 0;
    if (tag == 2 && size && size <= sizeof(event->from) && buf[off + size - 1] == 0) {
      char *dst = event->paths++ == 0 ? event->from : event->to;
      memcpy(dst, buf + off, size);
    }
    if (tag == 5 && size == 8) memcpy(&event->id, buf + off, 8);
    if (tag == 7 && size == 8 && !event->inode) memcpy(&event->inode, buf + off, 8);
    if (tag == 9 && size == 4 && !event->dev) memcpy(&event->dev, buf + off, 4);
    if (tag == 12 && size == 24 && !event->inode) {
      memcpy(&event->inode, buf + off, 8);
      memcpy(&event->dev, buf + off + 8, 4);
    }
    off += size;
  }
  return 0;
}

static int subscribe(int control, int depth, bool compact) {
  int fd = -1;
  uint8_t mask[16] = {1, 1, 0, 1, 1};
  struct Clone args = {mask, sizeof(mask), depth, &fd};
  if (ioctl(control, _IOW('s', 1, struct Clone), &args) < 0) {
    perror("FSEVENTS_CLONE");
    return -1;
  }
  if (compact && ioctl(fd, _IO('s', 101)) < 0) {
    perror("FSEVENTS_WANT_COMPACT_EVENTS");
    close(fd);
    return -1;
  }
  return fd;
}

static bool rejects_unprivileged_clone(int control) {
  pid_t child = fork();
  if (!child) {
    // Drop credentials only in this disposable guest child.
    if (setuid(501) != 0) _exit(2);
    int fd = -1;
    uint8_t mask[1] = {1};
    struct Clone args = {mask, sizeof(mask), 64, &fd};
    int result = ioctl(control, _IOW('s', 1, struct Clone), &args);
    _exit(result < 0 && errno == EACCES && fd == -1 ? 0 : 3);
  }
  int status;
  return child > 0 && waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status);
}

static int mutate(int d, const char *from, const char *to) {
  int f = openat(d, from, O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (f < 0) return 1;
  int result = write(f, "fixture\n", 8) == 8 ? 0 : 2;
  close(f);
  if (result || renameat(d, from, d, to) < 0) return 3;
  if (unlinkat(d, to, 0) < 0) return 4;
  return 0;
}

static int fixture(int d) {
  return mutate(d, "created.txt", "renamed.txt");
}

static bool concurrent_events(int reader, int dir, const char *directory) {
  enum { workers = 4, expected = workers * 4 };
  pid_t children[workers] = {0};
  char old[workers][32], renamed[workers][32], buf[8192];
  uint32_t seen[workers] = {0};
  int gate[2], added = 0;
  bool ok = true;
  if (pipe(gate) < 0) return false;
  for (int i = 0; i < workers; ++i) {
    snprintf(old[i], sizeof(old[i]), "worker-%d-before", i);
    snprintf(renamed[i], sizeof(renamed[i]), "worker-%d-after", i);
    pid_t child = fork();
    if (child == 0) {
      close(gate[1]);
      char unused;
      _exit(read(gate[0], &unused, 1) == 0 ? mutate(dir, old[i], renamed[i]) : 1);
    }
    if (child < 0) { ok = false; break; }
    children[added++] = child;
  }
  close(gate[0]);
  close(gate[1]);
  for (int i = 0; i < added; ++i) {
    int status;
    if (waitpid(children[i], &status, 0) != children[i] ||
        !WIFEXITED(status) || WEXITSTATUS(status)) ok = false;
  }
  uint64_t last = 0;
  unsigned total = 0;
  size_t prefix = strlen(directory);
  for (int i = 0; i < expected && total < expected && ok; ++i) {
    struct pollfd ready = {reader, POLLIN, 0};
    if (poll(&ready, 1, 250) != 1) break;
    ssize_t n = read(reader, buf, sizeof(buf));
    if (n <= 0) { ok = false; break; }
    for (size_t off = 0; off < (size_t)n;) {
      struct Event e;
      size_t size = decode(buf + off, (size_t)n - off, &e);
      if (!size) { ok = false; break; }
      off += size;
      if (strncmp(e.from, directory, prefix) || e.from[prefix] != '/') continue;
      int owner = 0;
      while (owner < added && e.pid != children[owner]) ++owner;
      if (owner == added || e.type < 0 || e.type >= 16 || e.id <= last) {
        ok = false;
        break;
      }
      const char *name = e.from + prefix + 1;
      const char *want = e.type == 1 ? renamed[owner] : old[owner];
      if (strcmp(name, want) || (seen[owner] & (1u << e.type))) { ok = false; break; }
      last = e.id;
      seen[owner] |= 1u << e.type;
      ++total;
    }
  }
  for (int i = 0; i < added; ++i) {
    unlinkat(dir, old[i], 0);
    unlinkat(dir, renamed[i], 0);
    if (seen[i] != 0x1b) ok = false;
  }
  ok = ok && added == workers && total == expected;
  printf("concurrent-producers=%d complete-records=%u in-order=%d\n", added, total, ok);
  return ok;
}

static bool file_events(int reader, const char *directory, uint32_t dev) {
  char buf[65536], from[2048], to[2048];
  snprintf(from, sizeof(from), "%s/created.txt", directory);
  snprintf(to, sizeof(to), "%s/renamed.txt", directory);
  uint32_t seen = 0;
  uint64_t last = 0;
  for (int i = 0; i < 12 && seen != 0x1b; ++i) {
    struct pollfd ready = {reader, POLLIN, 0};
    if (poll(&ready, 1, 250) != 1 || !(ready.revents & POLLIN)) break;
    ssize_t n = read(reader, buf, sizeof(buf));
    if (n <= 0) return false;
    for (size_t off = 0; off < (size_t)n;) {
      struct Event e;
      size_t size = decode(buf + off, (size_t)n - off, &e);
      if (!size) return false;
      off += size;
      if (strcmp(e.from, from) && strcmp(e.from, to)) continue;
      if (e.dev != dev) {
        fprintf(stderr, "event device %#x, mounted volume device %#x\n", e.dev, dev);
        return false;
      }
      if (e.type < 0 || e.type >= 16 || e.id <= last || !e.inode || e.pid <= 0)
        return false;
      if (e.type == 3 && strcmp(e.to, to)) return false;
      last = e.id;
      seen |= 1u << e.type;
    }
  }
  uint64_t current = 0, duplicate_id = 0;
  int alias = dup(reader);
  bool ok = ioctl(reader, _IOR('s', 103, uint64_t), &current) == 0 &&
            alias >= 0 && ioctl(alias, _IOR('s', 103, uint64_t), &duplicate_id) == 0;
  close(alias);
  printf("types=%#x latest-tracks-events=%d duplicate-id=%d\n",
         seen, last > 0 && current >= last, current == duplicate_id);
  return ok && seen == 0x1b && current >= last && current == duplicate_id;
}

static bool overflow(int reader, int dir, const char *directory, uint32_t dev) {
  int f = openat(dir, "overflow.txt", O_CREAT | O_TRUNC | O_WRONLY, 0600);
  if (f < 0) return false;
  for (int b = 0; b < 900; ++b) {
    if (write(f, "b", 1) != 1) { close(f); return false; }
  }
  close(f);
  bool lost = false;
  char buf[65536];
  for (int i = 0; i < 1000 && !lost; ++i) {
    struct pollfd ready = {reader, POLLIN, 0};
    if (poll(&ready, 1, 250) != 1) break;
    ssize_t n = read(reader, buf, sizeof(buf));
    if (n <= 0) break;
    for (size_t off = 0; off < (size_t)n;) {
      struct Event e;
      size_t size = decode(buf + off, (size_t)n - off, &e);
      if (!size) return false;
      off += size;
      if (e.type == 999) lost = true;
    }
  }
  printf("overflow-reported=%d\n", lost);
  unlinkat(dir, "overflow.txt", 0);
  bool resumed = lost && fixture(dir) == 0 && file_events(reader, directory, dev);
  printf("events-after-overflow=%d\n", resumed);
  return resumed;
}

int main(int argc, char **argv) {
  if (argc < 2 || argc > 3) return 1;
  char parent[4096], path[8192];
  if (!realpath(argv[1], parent)) { perror("realpath"); return 1; }
  int len = snprintf(path, sizeof(path), "%s/FSEStream.XXXXXX", parent);
  if (len < 0 || (size_t)len >= sizeof(path) || !mkdtemp(path)) return 1;
  int dir = open(path, O_EVTONLY | O_DIRECTORY);
  int control = open("/dev/fsevents", O_RDONLY);
  bool compact = argc == 3 && strcmp(argv[2], "compact") == 0;
  struct statfs volume;
  int fd = -1, second = -1, rc = 2;
  if (dir < 0 || control < 0 || fstatfs(dir, &volume) < 0) goto out;
  const dev_t device = volume.f_fsid.val[0];
  char record_path[sizeof(path)];
  // The stream names the backing volume even when callers use a firmlink.
  size_t prefix = strlen(volume.f_mntonname);
  bool inside_mount = strncmp(path, volume.f_mntonname, prefix) == 0 &&
                      (path[prefix] == '/' || path[prefix] == 0);
  len = snprintf(record_path, sizeof(record_path), "%s%s",
                 prefix > 1 && !inside_mount ? volume.f_mntonname : "", path);
  if (len < 0 || (size_t)len >= sizeof(record_path)) goto out;
  if (argc == 3 && strcmp(argv[2], "credentials") == 0) {
    if (!rejects_unprivileged_clone(control)) goto out;
    printf("unprivileged-device-watch-denied=1\n");
  }
  fd = subscribe(control, 256, compact);
  if (fd < 0) goto out;
  if (argc == 3 && strcmp(argv[2], "fanout") == 0) {
    second = subscribe(control, 256, true);
    if (second < 0) goto out;
  }
  uint64_t initial = 99;
  if (ioctl(fd, _IOR('s', 103, uint64_t), &initial) < 0 || initial) goto out;
  pid_t child = fork();
  if (!child) _exit(fixture(dir));
  int status;
  if (child < 0 || waitpid(child, &status, 0) != child || !WIFEXITED(status) ||
      WEXITSTATUS(status)) goto out;
  if (!file_events(fd, record_path, device)) goto out;
  if (argc == 3 && strcmp(argv[2], "concurrent") == 0 &&
      !concurrent_events(fd, dir, record_path)) goto out;
  if (second >= 0) {
    if (!file_events(second, record_path, device)) goto out;
    uint64_t a = 0, b = 0;
    if (ioctl(fd, _IOR('s', 103, uint64_t), &a) < 0 ||
        ioctl(second, _IOR('s', 103, uint64_t), &b) < 0 || a != b || !a) goto out;
    close(second);
    second = -1;
    int replacement = dup(fd);
    if (replacement < 0) goto out;
    close(fd);
    fd = replacement;
    if (fixture(dir) != 0 || !file_events(fd, record_path, device)) goto out;
    printf("fanout-and-surviving-duplicate=1\n");
  }
  if (argc == 3 && strcmp(argv[2], "overflow") == 0 &&
      !overflow(fd, dir, record_path, device)) goto out;
  if (argc == 3 && strcmp(argv[2], "filter") == 0) {
    struct Filter policy = {1, &device};
    if (ioctl(fd, _IOW('s', 100, struct Filter), &policy) < 0) goto out;
    if (fixture(dir) != 0) goto out;
    struct pollfd ready = {fd, POLLIN, 0};
    if (poll(&ready, 1, 250) != 0) goto out;
    policy.count = 0;
    if (ioctl(fd, _IOW('s', 100, struct Filter), &policy) < 0 ||
        fixture(dir) != 0 || !file_events(fd, record_path, device)) goto out;
    printf("device-filter-and-clear=1\n");
  }
  rc = 0;
out:
  if (second >= 0) close(second);
  if (fd >= 0) close(fd);
  if (control >= 0) close(control);
  if (dir >= 0) {
    unlinkat(dir, "created.txt", 0);
    unlinkat(dir, "renamed.txt", 0);
    unlinkat(dir, "overflow.txt", 0);
    close(dir);
  }
  rmdir(path);
  return rc;
}
