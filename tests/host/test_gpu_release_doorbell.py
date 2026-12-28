# SPDX-License-Identifier: GPL-3.0-or-later
"""Check S11's ordered Free/doorbell interaction with an explicitly held device reply.

The host allocator, eligibility checks and the guest's ordered branch come
from the source under test. The connection and device reply are test doubles.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_gpu_block_return import HARNESS

ROOT = Path(__file__).resolve().parents[2]
KERNEL = (ROOT / 'kernel/gpu.cpp').read_text()


def extract(first, end):
    start = KERNEL.index(first)
    return KERNEL[start:KERNEL.index(end, start)]


def fixture():
    # Keep the original allocator and replace only the existing fixture's timer.
    host = HARNESS.split('void delayed_coalescing()')[0]
    timer = 'std::this_thread::sleep_for(std::chrono::milliseconds(275));'
    assert host.count(timer) == 1
    host = host.replace(timer, 'waiting.set_value(); resume.get_future().wait();')
    return (HEAD + host + KEXT +
            extract('constexpr uint32_t kRgfxSelDoorbell', 'constexpr uint64_t kRgfxContextVaBase') +
            extract('bool is_long_blocking_call(', '// Ensures all pending one-way') +
            REQUEST + extract('  const bool pooled =\n      selector == kRgfxSelWaitCompletions',
                              '  } else {\n    if (selector != kRgfxSelWaitCompletions') +
            CASES)


HEAD = r"""
#include <future>
#include <span>
#include <cstring>
#include <string>
#include "kernel/gpu_link.h"
std::promise<void> waiting, resume;
"""

KEXT = r"""
namespace gpulink = idroid::gpulink;
std::mutex g_ordered_lock, g_lock;
bool g_one_way=true;
uint32_t g_context=1, g_opens=1, g_generation=1;
uint64_t g_client=1, g_window=0;
std::atomic<bool> g_ordered_dirty{false};
constexpr int kIOReturnNotOpen=1, kIOReturnNotFound=2, kIOReturnNotReady=3, kIOReturnAborted=4;
struct PoolBlock { uint64_t va, size; };
std::map<uint64_t,PoolBlock> g_pool_blocks;
namespace vm { void release(uint64_t,uint64_t) { assert(false); } }
namespace memobj { void bump_maps_gen() { assert(false); } }
bool is_tracked_queue_locked(uint64_t){return false;}
namespace idroid::gpulink {
struct ShmRpc {};
template<typename... T> bool shm_rpc_exchange(T&&...) {assert(false); return false;}
template<typename... T> bool shm_rpc_enqueue(T&&...) {assert(false); return false;}
}
"""

REQUEST = r"""
Host host;
Client client;
bool had_queue;
uint64_t bytes;
std::atomic<bool> rang{false};
bool thread_ending(){return false;}
int take_ordered(uint32_t*,uint64_t*,gpulink::ShmRpc**,bool,uint32_t*,uint64_t*) {return 1;}
void give_ordered(int,gpulink::ShmRpc*,uint32_t,bool){}
bool send_only(int, gpulink::Request& rq, const char*) {
    assert(rq.op==gpulink::kMethodNoReply && rq.selector==kRgfxSelDoorbell);
    rang=true;
    return true;
}
bool exchange(int,gpulink::Request& rq,const char*,gpulink::Reply&,std::string&,
              std::nullptr_t,bool*) {
    assert(rq.selector==kRgfxSelFree);
    host.return_block(client,{25*block,bytes},had_queue);
    return true;
}
int issue(uint32_t selector) {
    const auto op=gpulink::kMethod;
    gpulink::Request rq{};
    rq.op=op;
    rq.selector=selector;
    uint64_t arg=selector==kRgfxSelDoorbell ? 1 : 25*block;
    const std::span<const uint64_t> in(&arg,1);
    std::span<uint64_t> out;
    std::string struct_in, struct_out;
    bool require_open=true;
    uint64_t* unconfirmed=nullptr;
"""
CASES = r"""
    (void)recv_fd;
    return 0;
  }
  return selector==kRgfxSelWaitCompletions ? 10 : 11;
}
int main(int argc, char** argv) {
    assert(argc==2);
    const std::string mode(argv[1]);
    const bool defer=mode=="defer";
    host.free_[30*block]=(mode=="pressure" ? 1 : 15)*block;
    had_queue=mode=="queue";
    bytes=mode=="large" ? block+16384 : block;
    if (mode=="full") host.returns_count_=Host::kReturnSlots;
    if (mode=="copied") host.surfaces_in_place_=false;
    std::thread owner([&] {
        assert(issue(kRgfxSelFree)==0);
        if (defer) {
            assert(host.returns_count_==1);
            host.finish_return(host.returns_[0]);
        }
    });
    waiting.get_future().wait();
    // The real return_block releases post_lock_ before it waits in both cases.
    assert(host.post_lock_.try_lock());
    host.post_lock_.unlock();
    assert(host.cleared==0 && !rang);
    assert(issue(kRgfxSelWaitCompletions)==10);
    if (defer) {
        assert(issue(kRgfxSelDoorbell)==0 && rang);
        assert(host.cleared==0);
    } else {
        assert(!g_ordered_lock.try_lock());
    }
    resume.set_value();
    owner.join();
    assert(host.cleared==25*block);
    if (!defer) assert(issue(kRgfxSelDoorbell)==0 && rang);
}
"""


class Doorbell(unittest.TestCase):
    def test_return_holds_order_only_on_synchronous_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "doorbell"
            subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++20', '-O1', '-UNDEBUG',
                            '-pthread', '-I', str(ROOT), '-x', 'c++', '-', '-o', binary],
                           input=fixture(), text=True, check=True, timeout=60)
            for mode in ('defer', 'large', 'pressure', 'queue', 'full', 'copied'):
                with self.subTest(mode=mode):
                    subprocess.run([binary, mode], check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
