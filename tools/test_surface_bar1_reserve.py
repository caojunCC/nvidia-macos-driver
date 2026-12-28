#!/usr/bin/env python3
"""Exercise the Metal import decision against NVRMFB's actual size classes."""
import pathlib
import subprocess
import tempfile

root = pathlib.Path(__file__).resolve().parents[1]
source = (root / "plugin/NVMTLDevice.m").read_text()
start = source.index("static bool nvmtl_surface_needs_copy(")
end = source.index("\n}", start) + 2
fixture = r'''
#include <assert.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "nvrm-vram-class.h"

static uint64_t budget = 218169344, mapped;
static const char *unavailable;
static int fail_errno;
static int sysctl_calls;
static int sysctlbyname(const char *name, void *out, size_t *size, void *input, size_t length)
{
    ++sysctl_calls;
    assert(*size == sizeof(uint64_t) && !input && !length);
    if (unavailable && !strcmp(name, unavailable)) { errno = fail_errno; return -1; }
    if (!strcmp(name, "debug.nvrmfb_vram_budget_bytes")) *(uint64_t *)out = budget;
    else {
        assert(!strcmp(name, "debug.nvrmfb_vram_mapped_bytes"));
        *(uint64_t *)out = mapped;
    }
    return 0;
}
''' + source[start:end] + r'''
int main(void)
{
    for (int ws = 0; ws <= 1; ++ws) {
        const uint64_t reserve = (ws ? 16ull : 32ull) << 20;
        for (uint64_t size = 1; size < (40ull << 20); size += 65536) {
            uint64_t charge = nvrmVramSizeClass((size + 65535) & ~65535ull);
            mapped = budget - reserve - charge - (charge == 524288 ? 16ull << 20 : 0);
            assert(!nvmtl_surface_needs_copy(size, ws));
            mapped++;
            assert(nvmtl_surface_needs_copy(size, ws));
        }
        // Replay an icon burst followed by a 2560x1440 compositor target.
        mapped = budget - reserve - (16ull << 20);
        for (int i = 0; i < 32; ++i) {
            if (!nvmtl_surface_needs_copy(128 * 64 * 4, ws)) mapped += 524288;
        }
        assert(!nvmtl_surface_needs_copy(2560 * 1440 * 4, ws));
        assert(nvmtl_surface_needs_copy(524288, ws));
        assert(!nvmtl_surface_needs_copy(524289, ws));
        mapped = 206045184;
        assert(nvmtl_surface_needs_copy(2560 * 1440 * 4, ws));
        assert(nvmtl_surface_needs_copy(128 * 64 * 4, ws));
        mapped = budget + 1;
        assert(nvmtl_surface_needs_copy(1, ws));
        mapped = 0;
        assert(nvmtl_surface_needs_copy(UINT64_MAX, ws));
    }
    mapped = budget;
    unavailable = "debug.nvrmfb_vram_mapped_bytes";
    assert(!nvmtl_surface_needs_copy(1, false));
    unavailable = "debug.nvrmfb_vram_budget_bytes";
    assert(!nvmtl_surface_needs_copy(1, false));
    unavailable = NULL;
    budget = 64ull << 20;
    mapped = (40ull << 20) - 524288;
    assert(!nvmtl_surface_needs_copy(1, true));
    mapped++;
    assert(nvmtl_surface_needs_copy(1, true));
    budget = 2ull << 30;
    mapped = budget;
    assert(!nvmtl_surface_needs_copy(1, false));
    int calls_after_large = sysctl_calls;
    assert(!nvmtl_surface_needs_copy(1, false));
    assert(sysctl_calls == calls_after_large);
}
'''
with tempfile.TemporaryDirectory() as temp:
    binary = pathlib.Path(temp) / "check"
    subprocess.run(["cc", "-std=c11", "-I", root / "kexts/NVRMFB/fb",
                    "-x", "c", "-", "-o", binary], input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print("PASS: application and compositor reserves, size classes, unavailable counters, large BAR")
