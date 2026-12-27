// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <tuple>
#include <vector>

// Private GPU copies share only the IOSurface's CPU backing. Track posted writes until
// the producer has copied the pixels out of its own block and published the new seed.
class PrivateSurfaceWrites {
 public:
  enum class Result { Ready, Timeout, Gone };
  using Clock = std::chrono::steady_clock;

  void note(uint32_t surface, uint64_t client, uint64_t queue, uint64_t seqno) {
    std::lock_guard<std::mutex> hold(lock_);
    entry(surface)->writers.emplace(client, queue, seqno);
  }

  // A read checks other contexts' writes as of admission. A write-back must be able to
  // drain without waiting on any posted writer, including itself. Both hold the same
  // short lease across the CPU copy, so a later submit cannot cause a torn upload.
  template <typename Gone>
  Result acquire(uint32_t surface, uint64_t client, bool read, Clock::time_point deadline,
                 Gone gone) {
    std::unique_lock<std::mutex> hold(lock_);
    auto state = entry(surface);
    std::vector<Writer> dependencies;
    if (read)
      for (const Writer& writer : state->writers)
        if (std::get<0>(writer) != client) dependencies.push_back(writer);

    const auto pending = [&] {
      return state->copying || std::any_of(dependencies.begin(), dependencies.end(),
          [&](const Writer& writer) { return state->writers.count(writer) != 0; });
    };
    Result result = Result::Ready;
    while (pending()) {
      if (gone()) {
        result = Result::Gone;
        break;
      }
      if (Clock::now() >= deadline) {
        result = Result::Timeout;
        break;
      }
      state->changed.wait_until(hold, std::min(deadline, Clock::now() + std::chrono::milliseconds(100)));
    }
    if (result == Result::Ready && gone()) result = Result::Gone;
    if (result == Result::Ready) state->copying = client;
    state.reset();
    prune(surfaces_.find(surface));
    return result;
  }

  void release(uint32_t surface, uint64_t client) {
    std::lock_guard<std::mutex> hold(lock_);
    auto it = surfaces_.find(surface);
    if (it == surfaces_.end() || it->second->copying != client) return;
    it->second->copying = 0;
    it->second->changed.notify_all();
    prune(it);
  }

  void retire(uint32_t surface, uint64_t client, uint64_t queue, uint64_t seqno) {
    std::lock_guard<std::mutex> hold(lock_);
    auto it = surfaces_.find(surface);
    if (it == surfaces_.end()) return;
    auto& state = *it->second;
    // A rejected post must not retire earlier writes still running on this queue.
    if (state.writers.erase({client, queue, seqno})) state.changed.notify_all();
    prune(it);
  }

  void disconnect(uint64_t client) {
    std::lock_guard<std::mutex> hold(lock_);
    for (auto it = surfaces_.begin(); it != surfaces_.end();) {
      auto current = it++;
      auto& state = *current->second;
      bool changed = state.copying == client;
      if (changed) state.copying = 0;
      for (auto writer = state.writers.lower_bound({client, 0, 0});
           writer != state.writers.end() && std::get<0>(*writer) == client;) {
        writer = state.writers.erase(writer);
        changed = true;
      }
      if (changed) state.changed.notify_all();
      prune(current);
    }
  }

 private:
  using Writer = std::tuple<uint64_t, uint64_t, uint64_t>;  // client, queue, sequence
  struct Surface {
    std::set<Writer> writers;
    uint64_t copying = 0;
    std::condition_variable changed;
  };

  std::shared_ptr<Surface>& entry(uint32_t surface) {
    auto& state = surfaces_[surface];
    if (!state) state = std::make_shared<Surface>();
    return state;
  }

  void prune(std::map<uint32_t, std::shared_ptr<Surface>>::iterator it) {
    auto& state = it->second;
    if (!state->copying && state->writers.empty() && state.use_count() == 1) surfaces_.erase(it);
  }

  std::mutex lock_;
  std::map<uint32_t, std::shared_ptr<Surface>> surfaces_;
};
