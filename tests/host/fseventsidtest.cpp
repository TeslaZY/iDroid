// SPDX-License-Identifier: GPL-3.0-or-later
#include <cstdint>
#include <cstdio>
#include <cstring>

#include "../../kernel/fsevents.h"

namespace f = idroid::fsevents;
namespace d = idroid::darwin;

struct Output {
  uint64_t value = UINT64_MAX;
  size_t size = 0;
  bool inaccessible = false;

  bool operator()(uint64_t destination, const void* source, size_t bytes) {
    if (inaccessible || destination != 8 || bytes != sizeof(value)) return false;
    memcpy(&value, source, bytes);
    size = bytes;
    return true;
  }
};

int main() {
  Output out;
  if (f::kGetCurrentId != 0x40087367 || f::copy_id(false, 123, 8, out) != d::ENOTTY_ || out.size)
    return 1;
  if (f::copy_id(true, 0, 8, out) || out.value != 0 || out.size != 8) return 2;
  if (f::copy_id(true, 0x123456789abcdef0ull, 8, out) || out.value != 0x123456789abcdef0ull)
    return 3;
  out.inaccessible = true;
  if (f::copy_id(true, 9, 8, out) != d::EFAULT_ || f::copy_id(true, 9, 0, out) != d::EFAULT_)
    return 4;
  printf("ok FSEvents watcher id validation and 64-bit output\n");
  return 0;
}
