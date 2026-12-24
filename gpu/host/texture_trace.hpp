// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <utility>

namespace idroid {

// Only metadata, protected by the caller's trace_lock_. A destroy can reach
// the control ring before the trace reader decodes an earlier posted draw.
// Keep a bounded tail of destroyed descriptions without evicting live ones.
class TextureTrace {
 public:
  struct Info {
    uint32_t width = 0, height = 0, format = 0;
    char kind = '?';
  };

  Info lookup(uint64_t id) const {
    auto it = entries_.find(id);
    return it == entries_.end() ? Info{} : it->second.info;
  }

  void remember(uint64_t id, Info info) {
    ++seen_;
    if (entries_.size() >= kLimit && !entries_.count(id)) {
      while (entries_.size() >= kLimit && !retired_.empty()) expire();
      if (entries_.size() >= kLimit) {
        ++skipped_;
        return;
      }
    }
    entries_[id] = {info, 0};
  }

  void retire(uint64_t id) {
    auto it = entries_.find(id);
    if (it == entries_.end() || it->second.ticket) return;
    it->second.ticket = ++ticket_;
    retired_.emplace_back(id, ticket_);
    if (retired_.size() > 8192) expire();
  }

  void close(uint64_t first, uint64_t last) {
    entries_.erase(entries_.lower_bound(first), entries_.upper_bound(last));
  }

  size_t size() const { return entries_.size(); }
  uint64_t seen() const { return seen_; }
  uint64_t skipped() const { return skipped_; }

 private:
  void expire() {
    auto [id, ticket] = retired_.front();
    retired_.pop_front();
    // Reuse, including after context close, must invalidate the old ticket.
    auto it = entries_.find(id);
    if (it != entries_.end() && it->second.ticket == ticket) entries_.erase(it);
  }

  struct Entry {
    Info info;
    uint64_t ticket;
  };
  static constexpr size_t kLimit = 200000;
  std::map<uint64_t, Entry> entries_;
  std::deque<std::pair<uint64_t, uint64_t>> retired_;
  uint64_t ticket_ = 0, seen_ = 0, skipped_ = 0;
};

}  // namespace idroid
