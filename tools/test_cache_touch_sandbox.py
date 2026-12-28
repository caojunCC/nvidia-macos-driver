#!/usr/bin/env python3
"""Verify nvmtl_cache_touch stops calling utimes after sandbox EPERM/EACCES."""
import pathlib
import subprocess
import tempfile

root = pathlib.Path(__file__).resolve().parents[1]
src = (root / "plugin/NVMTLLibraryLoad.m").read_text()
start = src.index("static void nvmtl_cache_touch(")
end = src.index("\n}\n", start) + 3
fn = src[start:end]

fixture = r'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <errno.h>
#include <os/lock.h>
#include <stdatomic.h>

static int utimes_calls = 0;
static int mock_errno = 0;
static int utimes_mock(const char *path, const struct timeval *tv) {
    (void)path; (void)tv;
    ++utimes_calls;
    if (mock_errno) { errno = mock_errno; return -1; }
    return 0;
}
#define utimes utimes_mock
static void nvmtl_cache_io(dispatch_block_t work) { work(); }
''' + fn + r'''
int main(void) {
    @autoreleasepool {
        // Normal files touch once per unique path
        nvmtl_cache_touch(@"/tmp/a.spv");
        nvmtl_cache_touch(@"/tmp/a.spv");
        assert(utimes_calls == 1);

        // Non-permission failure (ENOENT) does not disable future touches
        mock_errno = ENOENT;
        nvmtl_cache_touch(@"/tmp/b.spv");
        assert(utimes_calls == 2);

        // Sandbox EPERM disables further utimes calls for the process
        mock_errno = EPERM;
        nvmtl_cache_touch(@"/tmp/c.spv");
        assert(utimes_calls == 3);
        for (int i = 0; i < 100; ++i) {
            nvmtl_cache_touch([NSString stringWithFormat:@"/tmp/d%d.spv", i]);
        }
        assert(utimes_calls == 3);
    }
    return 0;
}
'''

with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / "test"
    subprocess.run(["xcrun", "clang", "-fobjc-arc", "-framework", "Foundation",
                    "-x", "objective-c", "-", "-o", binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print("PASS: nvmtl_cache_touch stops utimes after sandbox EPERM (100 follow-ups -> 0 calls)")
