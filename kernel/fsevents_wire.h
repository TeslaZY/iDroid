// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <cstring>

namespace idroid::fsevents {

// Record layout and values from Darwin sys/fsevents.h and the /dev/fsevents
// read ABI. A record starts with type and pid. Arguments have a 16-bit tag
// and size, and a final tag has no payload. Device numbers are guest fsids.
enum class Type : int32_t {
  Create = 0, Delete = 1, Stat = 2, Rename = 3, Content = 4, Exchange = 5,
  Directory = 7, Owner = 8, Xattr = 9, RemoveXattr = 10, Clone = 14, Dropped = 999,
};

struct File {
  uint64_t inode;
  uint32_t device, mode, uid;
  char path[1024];
};

struct Event {
  uint64_t id;
  Type type;
  int32_t pid;
  File from, to;
};

struct Packet {
  char data[2304];
  size_t length = 0;

  template <typename T>
  void append(T value) {
    memcpy(data + length, &value, sizeof(value));
    length += sizeof(value);
  }

  void argument(uint16_t tag, const void* value, uint16_t size) {
    append(tag);
    append(size);
    memcpy(data + length, value, size);
    length += size;
  }

  template <typename T>
  void argument(uint16_t tag, T value) {
    argument(tag, &value, sizeof(value));
  }

  void file(const File& file, bool compact) {
    argument(2, file.path, static_cast<uint16_t>(strlen(file.path) + 1));
    if (!file.device && !file.inode) return;
    if (compact) {
      // Compact mode is the four fields followed by a 32-bit document id.
      struct Info {
        uint64_t inode;
        uint32_t device, mode, uid, document;
      } info{file.inode, file.device, file.mode, file.uid, 0};
      static_assert(sizeof(Info) == 24);
      argument(12, info);
    } else {
      argument(9, file.device);
      argument(7, file.inode);
      argument(10, file.mode);
      argument(8, file.uid);
      argument<uint32_t>(11, 0);  // document id in the legacy GID slot
    }
  }

  void encode(const Event& event, bool compact) {
    length = 0;
    append(static_cast<int32_t>(event.type));
    append(event.pid);
    if (event.type != Type::Dropped) {
      file(event.from, compact);
      if (event.to.path[0]) file(event.to, compact);
      argument(5, event.id);
    }
    append<uint16_t>(0xb33f);
  }
};
static_assert(sizeof(Packet::data) >= 2 * sizeof(File::path) + 128);

}  // namespace idroid::fsevents
