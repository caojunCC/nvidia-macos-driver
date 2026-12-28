#!/usr/bin/env python3
"""Replay optional imports followed by a required display wire on a small BAR."""
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parents[1]
fb = root / "kexts/NVRMFB"
src = (fb / "fb/nvrm-fb.cpp").read_text()
start = src.index("static inline uint64_t nvrmGrantLimit(")
limit = src[start:src.index("\n}", start) + 2]
start = src.index("    if (!r->size", src.index("bool NVRMNVDAFramebuffer::vramGrant("))
admit = src[start:src.index("        // A full 256 MB", start)]
fixture = r'''
#include <cassert>
#include <cstdint>
#include "nvrm_vram_abi.h"
#include "fb/nvrm-vram-class.h"
using SInt64 = int64_t;
using NvU64 = uint64_t;
constexpr uint64_t MB = 1ull << 20;
static SInt64 gVramBudgetBytes, gVramMappedBytes, gVramParkedBytes, gVramDisplayBytes;
static int gVramUnmappedBar1 = 0;
static uint64_t fVramBytes = 22ull << 30;
static uint64_t nvrmUnmappedVramBudget(uint64_t) { return 4ull << 30; }
static uint64_t nvrmSurfaceBudget(uint64_t, SInt64) { return 218169344; }
static SInt64 OSAddAtomic64(SInt64 amount, SInt64 *counter) {
    return __atomic_fetch_add(counter, amount, __ATOMIC_RELAXED);
}
''' + limit + r'''
static bool grant(NVRMVramRequest *r, uint64_t fBarLen = 256 * MB) {
''' + admit + r'''
        return false;
    }
    return true;
}
int main() {
    const uint64_t total = 218169344;
    NVRMVramRequest frame = {}, optional = {};
    frame.size = 2560 * 1440 * 4;
    optional.flags = NVRM_VRAM_OPTIONAL_IMPORT;
    optional.size = 16384;
    gVramParkedBytes = 2 * MB;
    gVramMappedBytes = total - 18 * MB - 524288;
    assert(grant(&optional));
    assert(optional.flags & NVRM_VRAM_SMALL_BAR);
    for (int i = 0; i < 1000; ++i) assert(!grant(&optional));
    assert(gVramMappedBytes == total - 18 * MB);
    assert(gVramBudgetBytes == total);
    assert(grant(&frame));
    assert(!grant(&frame));
    assert(gVramMappedBytes + gVramParkedBytes == total);
    gVramMappedBytes -= 16 * MB;
    assert(grant(&optional, 8ull << 30));
    assert(!(optional.flags & NVRM_VRAM_SMALL_BAR));
    assert(nvrmGrantLimit(48 * MB, NVRM_VRAM_OPTIONAL_IMPORT | NVRM_VRAM_SMALL_BAR) == 36 * MB);
    optional.size = UINT64_MAX;
    assert(!grant(&optional));
}
'''
with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / "test"
    subprocess.run(["clang++", "-std=c++17", "-I", fb, "-x", "c++", "-", "-o", binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print("PASS: 1000 optional refusals preserve accounting and the next 1440p display wire")
