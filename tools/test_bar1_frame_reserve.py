#!/usr/bin/env python3
"""Exercise the real grant, release and reserve paths with injected RM failures."""
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parents[1]
fb = root / "kexts/NVRMFB"
src = (fb / "fb/nvrm-fb.cpp").read_text()
accel = (root / "kexts/NVRM/accel/nvrm-accel.cpp").read_text()
hint = accel[accel.index("struct NVImportBudget {"):accel.index("class NVAccel : public IOGraphicsAccelerator2")]
release = accel.split("void NVVidMemory::releaseVram(", 1)[1].split("if (NVAccel *owner", 1)[0]
fields = src[src.index("    static constexpr unsigned kSpareCount"):src.index("    bool     vramGrant(")]
methods = src[src.index("static inline uint64_t nvrmGrantLimit("):src.index("IOReturn NVRMNVDAFramebuffer::callPlatformFunction(")]
fixture = r'''
#include <cassert>
#include <cstdint>
#include <cstring>
#include "nvrm_vram_abi.h"
#include "fb/nvrm-allocation-table.h"
#include "fb/nvrm-vram-class.h"
#include "fb/nvrm-vram-holes.h"
using SInt64 = long long;
using SInt32 = int;
using NvU64 = unsigned long long;
using UInt64 = NvU64;
using NvU8 = unsigned char;
constexpr NvU64 MB = 1ull << 20;
static SInt64 gCntGrant, gCntRelease, gCntGrantBytes, gCntReleaseBytes, gCntRefusedBudget;
static SInt64 gVramBudgetBytes, gVramDisplayBytes, gVramMappedBytes, gVramParkedBytes, gVramBar1MappedBytes;
static SInt64 gCntRefusedRm, gCntRefusedFrag, gSpareHits, gSpareReady;
static int gVramUnmappedBar1 = 0;
static uint64_t nvrmUnmappedVramBudget(uint64_t) { return 4ull << 30; }
static int gNParkedForever;
static struct {void *m, *k; NvU64 n;} gParkedForever[64];
static NvrmHoleTable gVramHoles;
static uint64_t now = 1;
static uint64_t mach_absolute_time() { return now; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t; }
static uint64_t nvrmSurfaceBudget(uint64_t, SInt64) { return 218169344; }
static SInt64 nvrmParkCeiling(uint64_t) { return 32 * MB; }
static SInt64 OSAddAtomic64(SInt64 n, volatile SInt64 *p) { return __atomic_fetch_add(p,n,0); }
static int OSIncrementAtomic(volatile int *p) { return (*p)++; }
#define OSCompareAndSwap(a,b,c) false
#define FBLOG(...)
#define FBLOGV(...)
static void nvrmfbInstallSysctl() {}
static void advanceFlipEpoch() {}
static void nvu_zero(void *p, size_t n) { memset(p,0,n); }
static void nvu_zero_wide(void *p, size_t) { *(NvU64*)p = 0; }
struct NVRMDisplayGate { bool valid() { return true; } };
enum {NvKmsSurfaceMemoryLayoutPitch, NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT,
      NVKMS_KAPI_ALLOCATION_TYPE_OFFSCREEN, NVKMS_KAPI_MAPPING_TYPE_KERNEL, NV_TRUE};
struct NvKmsKapiAllocateMemoryParams { int layout,type,useVideoMemory; NvU64 size; NvU8 *compressible; };
struct NvKmsKapiMemory { NvU64 data; bool active, mapped; };
static NVRMAllocationTable<NvKmsKapiMemory,32> gAllocations;
static NvKmsKapiMemory blocks[12];
static bool failMap;
static int attempts;
static NvU64 address(void *p) { return 0x100000000ull + ((NvKmsKapiMemory*)p - blocks)*16*MB; }
struct MockKms {
    NvKmsKapiMemory *allocateMemory(int, NvKmsKapiAllocateMemoryParams*) {
        for (auto &b : blocks) if (!b.active) { b.active=true; return &b; }
        return nullptr;
    }
    bool mapMemory(int, NvKmsKapiMemory *b, int, void **out) {
        ++attempts;
        if (failMap) return false;
        *out=b;
        b->mapped=true;
        return true;
    }
    void unmapMemory(int, NvKmsKapiMemory *b, int, void *p) {
        assert(b->mapped && b==p);
        b->mapped=false;
    }
    void freeMemory(int, NvKmsKapiMemory *b) {
        assert(b->active && !b->mapped);
        b->active=false;
    }
} kms;
''' + hint + r'''
struct NVRMNVDAFramebuffer {
    MockKms *fKms=&kms;
    int fDev=1, fVramGrants=0, fVramGrantLogged=0;
    bool fStopping=false, fHeadSlept=false;
    NvU64 fBarLen=256*MB, fVramBytes=22ull<<30, fSize=14745600, fBar1Base=0x100000000ull;
    NvU64 fConsPhys=0, fConsSize=0, fPhys=0;
    decltype(&address) fPhysForVa=address;
''' + fields + r'''
    bool vramGrant(NVRMVramRequest*);
    bool vramRelease(NVRMVramRequest*);
} fb;
''' + methods + r'''
void releaseVram(''' + release + r'''
    assert(fb.vramRelease(&r));
}
void release(const NVRMVramRequest &r) {
    releaseVram(r.handle,r.kva,r.phys,r.actualSize,r.allocationCookie);
}
int main() {
    NVRMVramRequest icon = {};
    icon.size = 65536;
    icon.flags = NVRM_VRAM_OPTIONAL_IMPORT;
    NVImportBudget retry;
    gVramMappedBytes = 192 * MB;
    for (int i=0; i<1000; ++i) {
        if (!retry.skip(icon.size)) {
            auto before = retry.current();
            assert(!fb.grantSurface(&icon));
            assert(icon.flags & NVRM_VRAM_IMPORT_FULL);
            retry.refused(icon.size, before);
        }
        now += 1000000;
    }
    assert(gCntRefusedBudget == 10 && !retry.skip(icon.size));
    retry.refused(2*MB, retry.current());
    assert(retry.skip(4*MB) && !retry.skip(MB));
    auto generation = retry.current();
    retry.released();
    assert(!retry.skip(2*MB));
    retry.refused(2*MB, generation);
    assert(!retry.skip(2*MB));
    gVramMappedBytes = 0;
    for (int i=0;i<2;i++) {
        assert(fb.grantSurface(&icon));
        assert(!(icon.flags & NVRM_VRAM_IMPORT_FULL));
        release(icon);
    }
    for (int i=0;i<1000;i++) {
        assert(gSpareReady==2 && gVramMappedBytes==32*MB && gVramHoles.n==2);
        NVRMVramRequest frame = {}, next = {};
        frame.size=next.size=14745600;
        failMap=true;
        assert(!fb.grantSurface(&icon));
        int calls=attempts;
        assert(!fb.grantSurface(&icon) && attempts==calls);
        assert(fb.grantSurface(&frame) && fb.grantSurface(&next));
        assert(frame.handle!=next.handle && frame.size==14745600 && frame.actualSize==16*MB);
        assert(!gSpareReady && gVramMappedBytes==32*MB);
        NVRMVramRequest third = {};
        third.size=frame.size;
        assert(!fb.grantSurface(&third));
        failMap=false;
        release(frame);
        assert(!fb.vramRelease(&frame)); // old cookie after address reuse
        release(next);
        now+=2000000000;
    }
    assert(gSpareHits==2000 && !gVramHoles.dropped);
    fb.fStopping=true;
    while (fb.fSpareCount) release(fb.fSpare[--fb.fSpareCount]);
    assert(!gVramHoles.n && !gVramMappedBytes && gCntGrantBytes==gCntReleaseBytes);
    for(auto &b:blocks) assert(!b.active);
    fb.fStopping=false;
    fb.fBarLen=8ull<<30;
    assert(fb.grantSurface(&icon) && !fb.fSpareCount);
    release(icon);
}
'''
with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / "test"
    subprocess.run(["clang++", "-std=c++17", "-I", fb, "-x", "c++", "-", "-o", binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print("PASS: 1000 cycles, 2000 rescued wires, stale cookies rejected, no leaked mappings")
