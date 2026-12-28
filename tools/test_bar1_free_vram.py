#!/usr/bin/env python3
"""Exercise BAR1-free VRAM allocation, transient zero-fill, fallback, and legacy mode."""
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
budget_start = src.index("static inline uint64_t nvrmUnmappedVramBudget(")
budget_fn = src[budget_start:src.index("\n}\n", budget_start) + 3]
fields = src[src.index("    static constexpr unsigned kSpareCount"):src.index("    bool     vramGrant(")]
methods = src[src.index("static inline uint64_t nvrmGrantLimit("):src.index("IOReturn NVRMNVDAFramebuffer::callPlatformFunction(")]

fixture = r'''
#include <cassert>
#include <cstdint>
#include <cstring>
#include <vector>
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
constexpr NvU64 GB = 1ull << 30;
static SInt64 gCntGrant, gCntRelease, gCntGrantBytes, gCntReleaseBytes, gCntRefusedBudget;
static SInt64 gVramBudgetBytes, gVramDisplayBytes, gVramMappedBytes, gVramParkedBytes, gVramBar1MappedBytes;
static SInt64 gCntRefusedRm, gCntRefusedFrag, gSpareHits, gSpareReady;
static int gVramUnmappedBar1 = 1;
static int gNParkedForever;
static struct {void *m, *k; NvU64 n;} gParkedForever[64];
static NvrmHoleTable gVramHoles;
static uint64_t now = 1;
static uint64_t mach_absolute_time() { return now; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t; }
static uint64_t nvrmSurfaceBudget(uint64_t, SInt64) { return 218169344; }
static SInt64 nvrmParkCeiling(uint64_t) { return 32 * MB; }
static SInt64 OSAddAtomic64(SInt64 n, volatile SInt64 *p) { return __atomic_fetch_add(p, n, 0); }
static int OSIncrementAtomic(volatile int *p) { return (*p)++; }
#define OSCompareAndSwap(a,b,c) false
#define FBLOG(...)
#define FBLOGV(...)
static void nvrmfbInstallSysctl() {}
static void advanceFlipEpoch() {}
static void nvu_zero(void *p, size_t n) { memset(p, 0, n); }
static void nvu_zero_wide(void *p, size_t) { *(NvU64*)p = 0; }
struct NVRMDisplayGate { bool valid() { return true; } };
enum {
    NvKmsSurfaceMemoryLayoutPitch,
    NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT,
    NVKMS_KAPI_ALLOCATION_TYPE_OFFSCREEN,
    NVKMS_KAPI_MAPPING_TYPE_KERNEL,
    NV_TRUE
};
struct NvKmsKapiAllocateMemoryParams { int layout, type, useVideoMemory; NvU64 size; NvU8 *compressible; };
struct NvKmsKapiMemory { NvU64 data; int type; bool active, mapped, zeroed; };
static NVRMAllocationTable<NvKmsKapiMemory, 256> gAllocations;
static NvKmsKapiMemory blocks[128];
static int failedMapsRemaining = 0;
static bool failScanout = false;
static int mapCalls = 0, unmapCalls = 0, peakMapped = 0, curMapped = 0;
static NvU64 address(void *p) { return 0x100000000ull + ((NvKmsKapiMemory*)p - blocks) * 16 * MB; }
struct MockKms {
    NvKmsKapiMemory *allocateMemory(int, NvKmsKapiAllocateMemoryParams *mp) {
        if (failScanout && mp->type == NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT) return nullptr;
        for (auto &b : blocks) {
            if (!b.active) {
                b.active = true;
                b.mapped = false;
                b.data = 0xDEADBEEFCAFEBABEull;
                b.type = mp->type;
                return &b;
            }
        }
        return nullptr;
    }
    bool mapMemory(int, NvKmsKapiMemory *b, int, void **out) {
        ++mapCalls;
        if (failedMapsRemaining) { --failedMapsRemaining; return false; }
        assert(!b->mapped);
        *out = &b->data;
        b->mapped = true;
        if (++curMapped > peakMapped) peakMapped = curMapped;
        return true;
    }
    void unmapMemory(int, NvKmsKapiMemory *b, int, void *p) {
        assert(b->mapped && &b->data == p);
        b->mapped = false;
        --curMapped;
        ++unmapCalls;
    }
    void freeMemory(int, NvKmsKapiMemory *b) {
        assert(b->active && !b->mapped);
        b->active = false;
    }
} kms;
''' + budget_fn + hint + r'''
struct NVRMNVDAFramebuffer {
    MockKms *fKms = &kms;
    int fDev = 1, fVramGrants = 0, fVramGrantLogged = 0;
    bool fStopping = false, fHeadSlept = false;
    NvU64 fBarLen = 256 * MB, fVramBytes = 22 * GB, fSize = 14745600, fBar1Base = 0x100000000ull;
    NvU64 fConsPhys = 0, fConsSize = 0, fPhys = 0;
    decltype(&address) fPhysForVa = address;
''' + fields + r'''
    bool vramGrant(NVRMVramRequest*);
    bool vramRelease(NVRMVramRequest*);
} fb;
''' + methods + r'''
void releaseVram(''' + release + r'''
    assert(fb.vramRelease(&r));
}
void release(const NVRMVramRequest &r) {
    releaseVram(r.handle, r.kva, r.phys, r.actualSize, r.allocationCookie);
}
int main() {
    // 1. Verify budget formula across GPU VRAM sizes
    assert(nvrmUnmappedVramBudget(22 * GB) == 4 * GB);
    assert(nvrmUnmappedVramBudget(8 * GB) == 2 * GB);
    assert(nvrmUnmappedVramBudget(4 * GB) == 1 * GB);
    assert(nvrmUnmappedVramBudget(0) == 1 * GB);

    // 2. Keep 900 MiB of 1440p surfaces with no persistent BAR1 mappings.
    std::vector<NVRMVramRequest> held;
    for (int i = 0; i < 64; ++i) {
        NVRMVramRequest r = {};
        r.size = 14745600; // 2560x1440 BGRA
        r.flags = (i & 1) ? NVRM_VRAM_OPTIONAL_IMPORT : 0;
        assert(fb.grantSurface(&r));
        assert(r.handle != nullptr);
        assert(r.kva == nullptr);
        assert(r.phys == 0);
        assert((r.flags & NVRM_VRAM_UNMAPPED_BAR1) != 0);
        assert((r.flags & NVRM_VRAM_SMALL_BAR) == 0);
        // 64 KiB aligned (14,745,600 is exact multiple of 64 KiB, NOT rounded to 16 MiB!)
        assert(r.actualSize == 14745600);
        // Verify transient zero-fill actually cleared memory and unmapped immediately
        auto *m = (NvKmsKapiMemory *)r.handle;
        assert(m->data == 0);
        assert(!m->mapped);
        held.push_back(r);
    }
    assert(gVramBudgetBytes == 4 * GB);
    assert(gVramBar1MappedBytes == 0);
    assert(gVramHoles.n == 0);
    assert(gSpareReady == 0);
    assert(curMapped == 0 && peakMapped == 1);
    assert(mapCalls == 64 && unmapCalls == 64);
    assert(gVramMappedBytes == (SInt64)(64ull * 14745600ull));

    // 3. Small 64 KiB surface stays 64 KiB (not bloated to 512 KiB!)
    NVRMVramRequest small = {};
    small.size = 4096;
    small.flags = NVRM_VRAM_OPTIONAL_IMPORT;
    assert(fb.grantSurface(&small));
    assert(small.actualSize == 65536);
    assert(small.kva == nullptr && small.phys == 0);
    release(small);

    // 4. Recover once, but never hand an uncleared surface to a client.
    failedMapsRemaining = 1;
    NVRMVramRequest duringModeset = {};
    duringModeset.size = 14745600;
    assert(fb.grantSurface(&duringModeset));
    assert(duringModeset.handle != nullptr && duringModeset.kva == nullptr && duringModeset.phys == 0);
    assert((duringModeset.flags & NVRM_VRAM_UNMAPPED_BAR1) != 0);
    release(duringModeset);
    const auto live = gVramMappedBytes;
    failedMapsRemaining = 2;
    assert(!fb.grantSurface(&duringModeset));
    assert(!duringModeset.handle && !duringModeset.allocationCookie);
    assert(gVramMappedBytes == live && curMapped == 0 && gCntRefusedRm == 1);
    NVRMVramRequest large = {};
    large.size = 80 * MB;
    const int previousMaps = mapCalls;
    assert(fb.grantSurface(&large) && mapCalls == previousMaps + 1);
    assert(((NvKmsKapiMemory *)large.handle)->data == 0 && curMapped == 0);
    auto badSize = large;
    badSize.actualSize++;
    assert(!fb.vramRelease(&badSize));
    release(large);
    large.size = 257 * MB;
    assert(!fb.grantSurface(&large) && gVramMappedBytes == live);

    // 5. Optional import falls back to OFFSCREEN if contiguous SCANOUT fails under heavy VRAM load
    failScanout = true;
    NVRMVramRequest opt = {};
    opt.size = 2 * MB;
    opt.flags = NVRM_VRAM_OPTIONAL_IMPORT;
    assert(fb.grantSurface(&opt));
    assert(((NvKmsKapiMemory *)opt.handle)->type == NVKMS_KAPI_ALLOCATION_TYPE_OFFSCREEN);
    release(opt);
    // Required (non-optional) wire does not silently fall back to OFFSCREEN
    NVRMVramRequest req = {};
    req.size = 2 * MB;
    assert(!fb.grantSurface(&req));
    failScanout = false;

    // 6. Release all 64 surfaces; verify zero leaks and stale cookie rejection
    for (auto &r : held) {
        NVRMVramRequest copy = r;
        release(r);
        assert(!fb.vramRelease(&copy));
    }
    assert(gVramMappedBytes == 0);
    assert(gVramBar1MappedBytes == 0);
    assert(gVramHoles.n == 0);
    assert(curMapped == 0);
    for (auto &b : blocks) assert(!b.active && !b.mapped);

    // 7. Toggle debug.nvrmfb_vram_unmapped_bar1=0 -> legacy BAR1-mapped + spare mode still works!
    gVramUnmappedBar1 = 0;
    NVRMVramRequest legacy = {};
    legacy.size = 65536;
    legacy.flags = NVRM_VRAM_OPTIONAL_IMPORT;
    assert(fb.grantSurface(&legacy));
    assert(legacy.kva != nullptr && legacy.phys != 0);
    assert((legacy.flags & NVRM_VRAM_UNMAPPED_BAR1) == 0);
    assert((legacy.flags & NVRM_VRAM_SMALL_BAR) != 0);
    assert(gVramBar1MappedBytes > 0);
    release(legacy);
    fb.fStopping = true;
    while (fb.fSpareCount) release(fb.fSpare[--fb.fSpareCount]);
    assert(gVramMappedBytes == 0 && gVramBar1MappedBytes == 0 && gVramHoles.n == 0);
    for (auto &b : blocks) assert(!b.active && !b.mapped);
    return 0;
}
'''

with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / "test"
    subprocess.run(["clang++", "-std=c++17", "-I", fb, "-x", "c++", "-", "-o", binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print("PASS: BAR1-free VRAM allocation (64x1440p=900MiB with 0B persistent BAR1, transient zero-fill, modeset resilience, OFFSCREEN fallback, legacy toggle)")
