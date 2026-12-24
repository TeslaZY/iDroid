// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <unistd.h>

namespace idroid::kevent::vnode {

// fflags from Darwin <sys/event.h>. Linux notifications name the host inode
// or a child of a directory, so derive the Darwin flags before coalescing them.
enum : uint32_t {
  kDelete = 0x01, kWrite = 0x02, kExtend = 0x04, kAttrib = 0x08,
  kLink = 0x10, kRename = 0x20, kRevoke = 0x40,
};

struct State {
  off_t size;
  nlink_t links;
  mode_t mode;
};

inline int attach(int watched, int receiver, State& state) {
  struct stat st;
  if (fstat(watched, &st) < 0) return -1;
  // Resolve the open descriptor itself, even when the guest used O_EVTONLY
  // or a different name now points at the original path.
  char path[48];
  snprintf(path, sizeof(path), "/proc/self/fd/%d", watched);
  int watch = inotify_add_watch(receiver, path,
      IN_ATTRIB | IN_MODIFY | IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO |
      IN_DELETE_SELF | IN_MOVE_SELF | IN_UNMOUNT);
  if (watch < 0) return -1;
  state = {st.st_size, st.st_nlink, st.st_mode};
  return watch;
}

inline uint32_t event_mask(const inotify_event& event) {
  // A write to a child file is not a write to the directory's entries.
  return event.len ? event.mask & (IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO) : event.mask;
}

inline uint32_t changes(int watched, State& state, uint32_t masks) {
  uint32_t flags = 0;
  if (masks & IN_MOVE_SELF) flags |= kRename;
  if (masks & IN_DELETE_SELF) flags |= kDelete;
  if (masks & IN_UNMOUNT) flags |= kRevoke;
  if (masks & (IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO)) flags |= kWrite;

  struct stat st;
  if (fstat(watched, &st) == 0) {
    if (st.st_nlink != state.links) {
      flags |= kLink;
      if (st.st_nlink < state.links && !S_ISDIR(state.mode)) flags |= kDelete;
    } else if (masks & IN_ATTRIB) {
      flags |= kAttrib;
    }
    if (masks & IN_MODIFY) {
      if (st.st_size < state.size) flags |= kAttrib;
      else {
        flags |= kWrite;
        if (st.st_size > state.size) flags |= kExtend;
      }
    }
    state = {st.st_size, st.st_nlink, st.st_mode};
  } else if (masks & IN_MODIFY) {
    flags |= kWrite;
  }
  return flags;
}

}  // namespace idroid::kevent::vnode
