# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise S11's real lock and publish decisions without a device.

Extract the methods as in test_gpu_surface_peer. Only the transport, memory
mapping, port creation and device completion are fixtures. Emit the sequence
for comparison with the decoder test when run with --trace.
"""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HOST = (ROOT / 'gpu/host/gpu-host.cpp').read_text()
KERNEL = (ROOT / 'kernel/iosurface.cpp').read_text()


def portion(src, start, end):
    pos = src.index(start)
    return src[pos:src.index(end, pos)]


def source():
    return (PREAMBLE +
            portion(HOST, '  int32_t surface_lock(int fd,', '\n  // A surface is gone') +
            PUBLISH + portion(HOST, '        case gpulink::kSurfacePublish: {',
                              '        case gpulink::kSurfaceLock:') +
            GUEST + portion(KERNEL, 'bool local(uint32_t id, Local* out)', '\n// Counts one') +
            portion(KERNEL, 'enum class Access { Attachment,', '// Return its memory') +
            TRAP + portion(KERNEL, '    case 2: case 3: {  // lock / unlock', '    case 4: {') +
            PORT + portion(KERNEL, '    case 35: {  // create a mach port', '    case 9: {') + TEST)


PREAMBLE = r"""
#include <array>
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <mutex>
#include <vector>
#include "gpu/host/surface_writes.hpp"
using idroid::SurfaceWrites;
constexpr int kIOReturnSuccess=0, kIOReturnBadArgument=1, kIOReturnAborted=2,
    kIOReturnNotFound=3, kIOReturnNoMemory=4, RGFX_STATUS_OK=0, RGFX_EVT_COMPLETE=1,
    RGFX_CMD_SURFACE_DOWNLOAD=1, kSurfaceGenAt=16;
constexpr uint32_t ID=23;
struct RgfxSurfaceDownload { struct { int type; } header; uint64_t block_offset; };
struct SurfaceBlock {
    uint64_t serial=1, offset=0, cpu_gen=0;
    bool making=false, releasing=false, syncing=false, written=false;
    SurfaceWrites::List writes;
};
namespace gpulink { constexpr int kSurfacePublish=20; }
void store64(uint8_t *at, uint64_t value) { std::memcpy(at, &value, 8); }
struct Host {
    std::mutex surface_lock_, lock_;
    std::condition_variable surface_changed_;
    std::map<uint32_t, SurfaceBlock> surfaces_{{ID,{}}};
    uint8_t region_[32]{};
    SurfaceWrites surface_writes_;
    int surface_locks_=0, surface_waits_out_=0, surface_downloads_=0,
        surface_downloads_refused_=0, downloads=0;
    bool fail=false, replace=false, running=false;
    struct Waiters {
        Host *h;
        template<class T, class U>
        void wait_until(T&, uint64_t, uint64_t, U) { h->running=false; }
    } queue_waiters_{this};
    bool still_runs(uint64_t, uint64_t) { return running; }
    bool peer_gone(int) { return false; }
    void say(const char*, ...) { assert(false); }
    int status_of(const std::vector<uint8_t>&) { return RGFX_STATUS_OK; }
    int bytes_of(const RgfxSurfaceDownload&) { return 0; }
    template<class Fn> int post(int, int, std::vector<uint8_t>*, void*, Fn) {
        ++downloads;
        if (replace) ++surfaces_.at(ID).serial;
        return fail ? kIOReturnAborted : kIOReturnSuccess;
    }
    uint64_t gen() const {
        uint64_t value;
        std::memcpy(&value, region_+kSurfaceGenAt, 8);
        assert(value==surfaces_.at(ID).cpu_gen);
        return value;
    }
"""
PUBLISH = r"""
    void publish(uint32_t id) {
        struct { int scalars_in; uint64_t in[1]; } rq{1,{id}};
        struct { int result; } rp{-1};
        switch (gpulink::kSurfacePublish) {
"""
GUEST = r"""
        }
        assert(rp.result==0);
    }
} host;
namespace gpu {
    void surface_lock(uint32_t id, bool ro) { assert(host.surface_lock(0,id,ro)==0); }
    void surface_publish(uint32_t id) { host.publish(id); }
}
struct Local { uint32_t id=ID; uint64_t addr=1, len=0; int refs=1, busy=0; uint32_t writers=0; };
std::vector<Local> g_local(1);
std::mutex g_local_lock;
namespace vm {
    bool range_in_guest(uint64_t, int) { return true; }
    void release(uint64_t, uint64_t) { assert(false); }
}
namespace trap { bool copy_out(uint64_t, const void*, int) { return true; } }
enum { kStOnGpu, kStSeed };
std::atomic<uint32_t> words[2] = {1u,0u};
auto word(uint64_t, unsigned i) { return &words[i]; }
namespace shm { using Hold=std::lock_guard<std::mutex>; }
struct Surface { bool on_gpu=true; int refs=1; } surface;
struct Global { std::mutex lock; } global;
Global *g=&global;
Surface *find(uint32_t id) { return id==ID ? &surface : nullptr; }
namespace mig { enum class Kobj { kIoSurface }; }
namespace ipc { uint32_t kobject_port(mig::Kobj, uint32_t) { return 1; } }
void drop_global(uint32_t) { assert(false); }
"""
TRAP = r"""
struct SurfacePin {
    uint64_t state_addr;
    SurfacePin(uint32_t id, Access a) : state_addr(pin_local(id,a)) {}
    ~SurfacePin(){ unpin_local(ID); }
};
uint64_t call(uint32_t index, bool ro=false) {
    uint32_t id=ID;
    const uint64_t p[]={id, uint64_t(ro), 0};
    switch(index) {
"""
PORT = r"""
    }
    return 1;
}
int publish() {
    std::vector<uint64_t> in{ID}, out;
    switch(35) {
"""
TEST = r"""
    }
    return 1;
}
int main() {
    std::vector<uint8_t> pixels(2048*1536*4, 0x63);
    auto previous=pixels;
    auto observe=[&](const char *label, uint64_t gen, uint64_t changed) {
        uint64_t n=0;
        for (size_t i=0;i<pixels.size();++i) n += pixels[i]!=previous[i];
        assert(host.gen()==gen && changed==n);
        std::printf("%s %llu %llu\n", label, (unsigned long long)gen, (unsigned long long)n);
        previous=pixels;
    };
    auto &block=host.surfaces_.at(ID);
    observe("cold",0,0);
    assert(publish()==0); // No open write lock.
    observe("warm",0,0);
    assert(call(2,true)==0 && publish()==0 && call(3,true)==0);
    observe("read-lock",0,0);
    assert(call(2)==0);
    observe("write-lock-no-store",1,0);
    observe("repeat-same-use",1,0);
    assert(publish()==0);
    observe("publish-no-store",2,0);
    pixels.back()=0xe1;
    assert(publish()==0);
    observe("publish-one-byte",3,1);
    assert(call(3)==0 && words[kStSeed]==1 && !g_local.front().writers);
    assert(publish()==0);
    observe("unlock",3,0);
    assert(call(2)==0 && publish()==0 && call(3)==0);
    observe("two-advances-before-read",5,0);
    // The GPU marked a write but the downloaded bytes equal the originals.
    block.written=true;
    host.surface_writes_.add(block.writes,1,17);
    host.running=true;
    assert(call(2)==0 && host.downloads==1 && block.writes.empty() && !host.running);
    pixels.back()=0xe1;
    assert(call(3)==0);
    observe("write-same-value",6,0);
    block.written=true;
    assert(call(2)==0 && host.downloads==2);
    pixels.front()=0xe1;
    assert(call(3)==0);
    observe("write-after-sync",7,1);
    // Submissions can retire before their bytes reach the CPU pages.
    block.written=true;
    assert(call(2,true)==0 && call(3,true)==0 && host.gen()==7 && host.downloads==3);
    host.surface_writes_.add(block.writes,1,18);
    assert(call(2)==0 && host.gen()==8 && host.downloads==3);
    for (bool* field : {&block.making,&block.releasing,&block.syncing,&block.written}) {
        *field=true;
        assert(publish()==0 && host.gen()==8);
        *field=false;
    }
    host.surface_writes_.add(block.writes,1,19);
    assert(publish()==0 && host.gen()==8 && call(3)==0);
    block.written=true;
    host.fail=true;
    assert(host.surface_lock(0,ID,false)==kIOReturnAborted && block.written && host.gen()==8);
    host.fail=false;
    host.replace=true;
    assert(host.surface_lock(0,ID,false)==0 && host.gen()==8);
}
"""


def trace():
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / 'generation'
        subprocess.run([os.environ.get('CXX', 'c++'), '-x', 'c++', '-std=c++20', '-O2',
                        '-UNDEBUG', '-Wall', '-Wextra', '-Werror', '-pthread', '-I', str(ROOT),
                        '-', '-o', binary], input=source(), text=True, check=True, timeout=60)
        return subprocess.check_output([binary], text=True, timeout=20)


class SurfaceGeneration(unittest.TestCase):
    def test_visibility_boundaries(self):
        self.assertEqual(len(trace().splitlines()), 11)


if __name__ == '__main__':
    if sys.argv[1:] == ['--trace']:
        print(trace(), end='')
    else:
        unittest.main()
