// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <stdint.h>
#include <dlfcn.h>

struct AWorkDuration;
struct APerformanceHintSession;

// A lower bound for work absent from SwapEnd -> picture. The host's queue
// lock protects the collector. The presenter only tries that lock. A missed
// turn breaks the host sequence, so later frames cannot inherit the work.
class CompositorGpuWork {
 public:
  struct Sample {
    int64_t start = 0;
    int64_t busy = 0;
  };

  void reset() { *this = {}; }

  // Split CBs report the first start plus the sum of parts, not the last
  // part's finish. Do not ascribe gaps between parts to the GPU. Restrict
  // this estimate to a single ordered queue. No guest-supplied arithmetic
  // is used for the measured terminal timestamps.
  void completed(uint64_t queue, uint64_t seq, uint64_t start, uint64_t end, bool ok) {
    if (!ok || !queue || !seq || !start || start >= end || count_ == kLimit ||
        (queue_ && (queue_ != queue || seq != seq_ + 1 || start < end_))) {
      invalid_ = true;
      return;
    }
    runs_[count_++] = {start, end};
    queue_ = queue;
    seq_ = seq;
    end_ = end;
  }

  // WindowServer also allocates swap IDs for cursor-only updates, which
  // can finish locally. Check adjacency only on the presenter serial. A
  // repeated or backwards guest ID still discards a window.
  Sample take(uint64_t ticket, uint32_t swap, uint64_t since, uint64_t now, uint64_t period, bool drawn) {
    const bool valid = drawn && ticket && swap && period && since && since < now && now <= INT64_MAX;
    const uint32_t delta = swap - swap_;
    const bool continuous = valid && previous_ && ticket == previous_ + 1 && delta && delta < (1u << 31) &&
                            period == period_ && after_ <= since && now - after_ <= 100000000 && !invalid_;
    Sample sample;
    if (continuous) {
      // The first completion can still belong to the previous display
      // writer. Exclude it even if entirely inside the measured interval.
      // Exclude every command crossing the swap too: the old measurement
      // already includes the entire swap-to-picture tail.
      uint64_t first = 0, busy = 0;
      for (unsigned i = 1; i < count_; ++i) {
        const auto& r = runs_[i];
        if (r.start < after_ || r.end > since) continue;
        if (!first) first = r.start;
        busy += r.end - r.start;
      }
      if (first && busy <= since - first && busy >= (now - after_) / 4)
        sample = {static_cast<int64_t>(first), static_cast<int64_t>(busy)};
    }
    previous_ = valid ? ticket : 0;
    swap_ = swap;
    period_ = period;
    after_ = now;
    count_ = 0;
    invalid_ = false;
    if (!continuous) queue_ = seq_ = end_ = 0;
    return sample;
  }

 private:
  struct Run { uint64_t start, end; };
  static constexpr unsigned kLimit = 32;
  Run runs_[kLimit]{};
  unsigned count_ = 0;
  uint32_t swap_ = 0;
  uint64_t previous_ = 0;
  uint64_t after_ = 0, period_ = 0, queue_ = 0, seq_ = 0, end_ = 0;
  bool invalid_ = false;
};

// Android NDK performance_hint.h (API 35). Resolve the whole optional API
// together. The API 33 path and guest session stay available independently.
struct GpuDurationApi {
  AWorkDuration* (*create)() = nullptr;
  void (*release)(AWorkDuration*) = nullptr;
  void (*start)(AWorkDuration*, int64_t) = nullptr;
  void (*total)(AWorkDuration*, int64_t) = nullptr;
  void (*cpu)(AWorkDuration*, int64_t) = nullptr;
  void (*gpu)(AWorkDuration*, int64_t) = nullptr;
  int (*report)(APerformanceHintSession*, AWorkDuration*) = nullptr;

  void load(void* lib) {
    create = reinterpret_cast<decltype(create)>(dlsym(lib, "AWorkDuration_create"));
    release = reinterpret_cast<decltype(release)>(dlsym(lib, "AWorkDuration_release"));
    start = reinterpret_cast<decltype(start)>(dlsym(lib, "AWorkDuration_setWorkPeriodStartTimestampNanos"));
    total = reinterpret_cast<decltype(total)>(dlsym(lib, "AWorkDuration_setActualTotalDurationNanos"));
    cpu = reinterpret_cast<decltype(cpu)>(dlsym(lib, "AWorkDuration_setActualCpuDurationNanos"));
    gpu = reinterpret_cast<decltype(gpu)>(dlsym(lib, "AWorkDuration_setActualGpuDurationNanos"));
    report = reinterpret_cast<decltype(report)>(dlsym(lib, "APerformanceHint_reportActualWorkDuration2"));
  }

  bool send(void* session, int64_t begin, int64_t measured, int64_t busy) const {
    if (!session || !create || !release || !start || !total || !cpu || !gpu || !report) return false;
    auto* sample = create();
    if (!sample) return false;
    start(sample, begin);
    total(sample, measured);
    cpu(sample, 0);  // Unmeasured. The swap-to-picture tail is wall time.
    gpu(sample, busy);
    const int result = report(static_cast<APerformanceHintSession*>(session), sample);
    release(sample);
    return result == 0;
  }
};
