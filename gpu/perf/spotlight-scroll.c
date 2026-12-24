// SPDX-License-Identifier: GPL-3.0-or-later
// Run from the test app directory with the macOS Apps grid open at the top.
// Send only pointer movement and wheel events. Wire format: kernel/hostlink.h.
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static int64_t now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

int main(void) {
  int fd = socket(AF_UNIX, SOCK_STREAM, 0);
  struct sockaddr_un addr = {.sun_family = AF_UNIX, .sun_path = "files/mac/panel.sock"};
  if (fd < 0 || connect(fd, (struct sockaddr *)&addr, sizeof(addr))) {
    perror("panel socket");
    return 1;
  }
  struct {
    uint32_t id, buttons, absolute;
    float x, y;
  } pointer = {0x54504449, 0, 1, 504.0f / 1024, 303.0f / 576};
  if (send(fd, &pointer, sizeof(pointer), MSG_NOSIGNAL) != sizeof(pointer))
    return 2;

  // A full second in one direction can spend most of the interval at the
  // list limit. Reverse every quarter second for a continuous redraw test.
  const int64_t start = now() + 3000000000LL;
  int late = 0;
  for (int i = 0; i < 36 * 60; ++i) {
    int64_t at = start + i * 1000000000LL / 60;
    struct timespec deadline = {at / 1000000000, at % 1000000000};
    int err;
    do {
      err = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, NULL);
    } while (err == EINTR);
    if (err)
      return 3;
    struct {
      uint32_t id;
      float dy, dx;
      uint32_t reserved[2];
    } wheel = {0x52434449, (i / 15) % 2 ? -0.30f : 0.30f, 0, {0, 0}};
    if (send(fd, &wheel, sizeof(wheel), MSG_NOSIGNAL) != sizeof(wheel))
      return 4;
    late += now() - at > 2000000;
  }
  close(fd);
  printf("%lld\nlate %d\n", (long long)start, late);
  return 0;
}
