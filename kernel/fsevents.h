// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <sys/stat.h>

#include "darwin.h"
#include "fsevents_wire.h"

namespace idroid::trap { struct Sys; }

namespace idroid::fsevents {

// Darwin <sys/fsevents.h>: ioctl numbers on the control or cloned descriptor.
inline constexpr uint32_t kClone = 0x80187301;
inline constexpr uint32_t kDeviceFilter = 0x800c7364;
inline constexpr uint32_t kCompact = 0x20007365;
inline constexpr uint32_t kExtended = 0x20007366;
inline constexpr uint32_t kGetCurrentId = 0x40087367;

void init();
void before_fork();
void after_fork(bool child);
bool internal_fd(int fd);

bool interested(Type type);
void publish(Type type, const char* host_path, const struct stat* before = nullptr,
             const char* destination = nullptr);
void modified(int fd);

// Returns false if the number is not an FSEvents ioctl.
bool ioctl(int fd, uint32_t request, uint64_t argument, trap::Sys& result);

template <typename CopyOut>
int copy_id(bool found, uint64_t id, uint64_t addr, CopyOut&& copy_out) {
  if (!found) return darwin::ENOTTY_;
  return addr && copy_out(addr, &id, sizeof(id)) ? 0 : darwin::EFAULT_;
}

}  // namespace idroid::fsevents
