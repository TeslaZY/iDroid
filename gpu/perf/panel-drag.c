// SPDX-License-Identifier: GPL-3.0-or-later
// Run as the app in its data directory, after verifying the title bar position.
// See kernel/hostlink.h. Absolute pointer replay, not Android touchpad motion.
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum { hz = 120, max_seconds = 30, second = 1000000000 };
static const struct sockaddr_un panel = {.sun_family = AF_UNIX, .sun_path = "files/mac/panel.sock"};
static long long now(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec * (long long)second + ts.tv_nsec;
}

static bool until(long long ns) {
#ifdef __APPLE__
  // macOS host protocol test. Recompute the remainder on interruption.
  for (;;) {
    const long long left = ns - now();
    if (left <= 0) return true;
    const struct timespec ts = {left / second, left % second};
    if (nanosleep(&ts, NULL) && errno != EINTR) return false;
  }
#else
  const struct timespec ts = {ns / second, ns % second};
  int err;
  do {
    err = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
  } while (err == EINTR);
  return !err;
#endif
}

// The panel can already be sending its first picture before IDNP. Drain it
// locally so neither the ADB connection nor a full socket can pace replay.
static void *discard(void *arg) {
  char buf[16384];
  const int fd = *(int *)arg;
  for (;;) {
    ssize_t n = recv(fd, buf, sizeof buf, 0);
    if (!n || (n < 0 && errno != EINTR)) break;
  }
  return NULL;
}

static bool send_packet(int fd, uint32_t magic, uint32_t a, uint32_t b, float x, float y) {
  const struct { uint32_t magic, a, b; float x, y; } packet = {magic, a, b, x, y};
  _Static_assert(sizeof packet == 20, "panel record");
  size_t offset = 0;
  while (offset < sizeof packet) {
    ssize_t n = send(fd, (const char *)&packet + offset, sizeof packet - offset, MSG_NOSIGNAL);
    if (n < 0 && errno == EINTR) continue;
    if (n <= 0) return false;
    offset += (size_t)n;
  }
  return true;
}

static bool point(int fd, float x, float y, bool down) {
  return send_packet(fd, 0x54504449, down, 1, x, y);
}

static double number(const char *s) {
  char *end;
  double value = strtod(s, &end);
  return end == s || *end || !isfinite(value) ? NAN : value;
}

int main(int argc, char **argv) {
  const bool across = argc == 7 && !strcmp(argv[1], "--to");
  if (!across && argc != 5) {
    fprintf(stderr, "usage: panel-drag CENTER_X Y AMPLITUDE SECONDS\n"
                    "       panel-drag --to X Y END_X END_Y SECONDS (normalized, even seconds, 120 Hz)\n");
    return 2;
  }
  const double x = number(argv[across ? 2 : 1]), y = number(argv[across ? 3 : 2]);
  const double end_x = across ? number(argv[4]) : x, end_y = across ? number(argv[5]) : y;
  const double amplitude = across ? 0 : number(argv[3]), seconds = number(argv[argc - 1]);
  if (!(x > 0 && x < 1 && y > 0 && y < 1 &&
        seconds >= 2 && seconds <= max_seconds && fmod(seconds, 2) == 0)) return 2;
  if (across) {
    if (!(end_x > 0 && end_x < 1 && end_y > 0 && end_y < 1 && (end_x != x || end_y != y))) return 2;
  } else if (!(amplitude > 0 && x > amplitude && x + amplitude < 1)) {
    return 2;
  }

  int fd = socket(AF_UNIX, SOCK_STREAM, 0);
  if (fd < 0 || connect(fd, (const struct sockaddr *)&panel, sizeof panel)) {
    perror("panel");
    return 1;
  }
  const struct timeval timeout = {.tv_sec = 1};
  if (setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout)) return 1;
  if (!send_packet(fd, 0x504e4449, 1, 0, 0, 0)) return 1; // IDNP
  pthread_t thread;
  if (pthread_create(&thread, NULL, discard, &fd)) return 1;
  static long long stamps[hz * max_seconds][2];
  const int steps = (int)seconds * hz;
  bool ok = point(fd, x, y, false) && until(now() + 230000000) && point(fd, x, y, true);
  const long long start = now() + 170000000;
  for (int i = 1; ok && i <= steps; ++i) {
    // The cross-window trace starts and ends at rest at the verified grab point.
    const double phase = M_PI * i / hz;
    const double u = across ? .5 * (1 - cos(phase)) : 0;
    const double pos = across ? x + (end_x - x) * u : x + amplitude * sin(phase);
    const double row = y + (end_y - y) * u;
    ok = until(start + (long long)i * second / hz);
    stamps[i - 1][0] = now();
    ok = ok && point(fd, pos, row, true);
    stamps[i - 1][1] = now();
  }
  if (!point(fd, x, y, false)) ok = false;
  shutdown(fd, SHUT_RDWR);
  pthread_join(thread, NULL);
  close(fd);
  if (!ok) return 1;
  printf("%lld\n", start);
  for (int i = 0; i < steps; i++)
    printf("%d %lld %lld\n", i + 1, stamps[i][0], stamps[i][1]);
  return ferror(stdout) != 0;
}
