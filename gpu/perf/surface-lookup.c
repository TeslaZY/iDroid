// SPDX-License-Identifier: GPL-3.0-or-later
// macOS guest timing of already mapped, CPU-only surfaces. No guest files or GPU context.
// SAMPLE count mode round ns-per-lock-unlock. Mode 0 targets the last
// allocated surface, mode 1 traverses a power-of-two set with an odd stride.
#include <CoreFoundation/CoreFoundation.h>
#include <IOSurface/IOSurface.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define REQUIRE(ok) do { if (!(ok)) { printf("FAILED line=%d\n", __LINE__); exit(1); } } while (0)

int main(void) {
  setbuf(stdout, NULL);
  mach_timebase_info_data_t tb;
  REQUIRE(mach_timebase_info(&tb) == KERN_SUCCESS);
  const double ns = (double)tb.numer / tb.denom;
  uint64_t before = mach_absolute_time();
  usleep(50000);
  printf("timer %.2f ms\n", (mach_absolute_time() - before) * ns / 1e6);
  int width = 16, bpp = 4;
  CFNumberRef w = CFNumberCreate(NULL, kCFNumberIntType, &width);
  CFNumberRef b = CFNumberCreate(NULL, kCFNumberIntType, &bpp);
  const void *keys[] = {kIOSurfaceWidth, kIOSurfaceHeight, kIOSurfaceBytesPerElement};
  const void *values[] = {w, w, b};
  CFDictionaryRef d = CFDictionaryCreate(NULL, keys, values, 3, &kCFTypeDictionaryKeyCallBacks,
                                         &kCFTypeDictionaryValueCallBacks);
  IOSurfaceRef surfaces[1024];
  unsigned used = 0;
  const unsigned counts[] = {1, 64, 256, 512, 1024};
  for (unsigned step = 0; step < sizeof counts / sizeof *counts; ++step) {
    const unsigned n = counts[step];
    while (used < n) {
      surfaces[used] = IOSurfaceCreate(d);
      REQUIRE(surfaces[used] != NULL);
      ++used;
    }
    for (unsigned mode = 0; mode < 2; ++mode) {
      uint32_t seed = 0;
      for (int round = 0; round < 4; ++round) {
        const int loops = 2000;
        uint64_t begin = mach_absolute_time();
        for (int i = 0; i < loops; ++i) {
          unsigned index = mode ? ((i * 137u) & (n - 1)) : n - 1;
          IOSurfaceRef surface = surfaces[index];
          REQUIRE(IOSurfaceLock(surface, kIOSurfaceLockReadOnly, &seed) == 0);
          REQUIRE(IOSurfaceUnlock(surface, kIOSurfaceLockReadOnly, &seed) == 0);
        }
        uint64_t end = mach_absolute_time();
        printf("SAMPLE %u %u %d %.2f\n", n, mode, round, (end - begin) * ns / loops);
      }
    }
  }
  while (used) CFRelease(surfaces[--used]);
  CFRelease(d);
  CFRelease(w);
  CFRelease(b);
  puts("done");
}
