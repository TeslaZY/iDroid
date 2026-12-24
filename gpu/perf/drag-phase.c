// SPDX-License-Identifier: GPL-3.0-or-later
// O3 macOS panel benchmark. Run only with the pointer over a safe, draggable
// title bar at (402,73) on a 1024x576-normalized display. See kernel/hostlink.h.
// stdout feeds drag_phase.py. Do not stream logs into the measured interval.
#include <errno.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum { max_hz = 120, second = 1000000000, segment = 22 };
static const double centers[] = {-32, 10, 57, 57, 10, -32};
enum { seconds = segment * sizeof(centers) / sizeof(centers[0]) };

static long long now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (long long)t.tv_sec * second + t.tv_nsec;
}

static bool wait_until(long long ns) {
  struct timespec t = {ns / second, ns % second};
  int err;
  do {
    err = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL);
  } while (err == EINTR);
  return !err;
}

static bool point(int fd, double dx, bool pressed) {
  struct {
    uint32_t magic, buttons, flags;
    float x, y;
  } p = {0x54504449, pressed, 1, (402 + dx) / 1024, 73.0 / 576};
  return send(fd, &p, sizeof(p), MSG_NOSIGNAL) == sizeof(p);
}

static double offset(int step, int hz) {
  int index = (step - 1) / (segment * hz);
  double center = centers[index];
  double t = (double)step / hz - index * segment;
  if (t <= 1)
    return center * (1 - cos(M_PI * t)) / 2;
  if (t > segment - 1)
    return center * (1 + cos(M_PI * (t - segment + 1))) / 2;
  return center + 28 * sin(2 * M_PI * (t - 1));
}

int main(int argc, char **argv) {
  if ((argc != 2 && argc != 3) || strlen(argv[1]) != 1 || !strchr("ABCD", argv[1][0]) ||
      (argc == 3 && strcmp(argv[2], "60") && strcmp(argv[2], "120"))) {
    fprintf(stderr, "usage: drag-phase A|B|C|D [60|120] (moves the foreground macOS window)\n");
    return 2;
  }
  const int hz = argc == 3 && !strcmp(argv[2], "120") ? 120 : 60;
  const int steps = hz * seconds;
  char mode = argv[1][0];
  int fd = socket(AF_UNIX, SOCK_STREAM, 0);
  struct sockaddr_un addr = {.sun_family = AF_UNIX, .sun_path = "files/mac/panel.sock"};
  if (fd < 0 || connect(fd, (struct sockaddr *)&addr, sizeof(addr))) {
    perror("panel connection");
    return 1;
  }
  static struct {
    long long before, after;
    double dx;
  } samples[max_hz * seconds];
  const int phase_ms[] = {0, 500, 250, 750};
  bool hold = mode == 'C' || mode == 'D';
  long long start = (now() / second + (hold ? 9 : 2)) * second + phase_ms[mode - 'A'] * 1000000LL;
  long long down = start - (hold ? 7250000000LL : 100000000LL);
  if (!wait_until(down - 300000000) || !point(fd, 0, false) || !wait_until(down) ||
      !point(fd, 0, true))
    return 1;
  long long pressed = now(), lead = 0;
  // D starts moving seven seconds earlier without releasing the button.
  int first = mode == 'D' ? 1 - 7 * hz : 1;
  for (int i = first; i <= steps; ++i) {
    double dx = i > 0 ? offset(i, hz) : 28 * sin(2 * M_PI * (i + 7 * hz) / hz);
    long long at = start + ((long long)i * second - (i < 0 ? hz - 1 : 0)) / hz;
    if (!wait_until(at)) {
      point(fd, 0, false);
      return 1;
    }
    long long before = now();
    if (!point(fd, dx, true)) {
      point(fd, dx, false);
      return 1;
    }
    long long after = now();
    if (i > 0) {
      samples[i-1].before = before;
      samples[i-1].after = after;
      samples[i-1].dx = dx;
    } else if (i == first) {
      lead = after;
    }
  }
  usleep(150000);
  if (!point(fd, 0, false))
    return 1;
  usleep(150000);
  close(fd);
  fprintf(stderr, "held=%lld first_lead=%lld\n", pressed, lead);
  printf("%lld\n", start);
  for (int i = 0; i < steps; ++i)
    printf("%d %lld %lld %.6f\n", i+1, samples[i].before, samples[i].after, samples[i].dx);
  return ferror(stdout) ? 1 : 0;
}
