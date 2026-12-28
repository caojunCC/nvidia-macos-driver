"""Run the actual pending-write logic with deterministic time and overlapping writes."""
from pathlib import Path
import subprocess
import tempfile

source = (Path(__file__).resolve().parents[1] / 'kexts/NVRM/accel/nvrm-accel.cpp').read_text()
start = source.index('static int gSurfGpuOn =')
end = source.index('// Unlocked page-off wait.', start)
fixture = r'''
#include <cassert>
#include <cstdint>
using SInt64 = int64_t;
using IOLock = int;
static int lock, sleeps;
static bool replaceWrite;
static uint64_t now;
enum { kMillisecondScale, THREAD_UNINT };
static IOLock *IOLockAlloc() { return &lock; }
static void IOLockFree(IOLock *) {}
static void IOLockLock(IOLock *) { assert(!lock); lock = 1; }
static void IOLockUnlock(IOLock *) { assert(lock); lock = 0; }
static void IOLockWakeup(IOLock *, void *, bool) {}
static bool OSCompareAndSwapPtr(void *, void *p, void *volatile *dest) { *dest = p; return true; }
static void OSAddAtomic64(int n, SInt64 *v) { *v += n; }
static uint64_t mach_absolute_time() { return now; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *out) { *out = t; }
static void clock_interval_to_deadline(unsigned ms, int, uint64_t *out) { *out = now + ms * 1000000; }
static void nvSurfMark(unsigned, bool);
static void IOLockSleepDeadline(IOLock *l, void *, uint64_t deadline, int) {
    ++sleeps;
    IOLockUnlock(l);
    if (replaceWrite) nvSurfMark(7, true);
    now = deadline;
    IOLockLock(l);
}
''' + source[start:end] + r'''
int main() {
    nvSurfMark(7, true);
    assert(!nvSurfWaitReady(7) && nvSurfIsPending(7));
    assert(!nvSurfWaitReady(7) && sleeps == 1);
    assert(nvSurfWaitReady(8));
    nvSurfMark(7, false);
    assert(nvSurfWaitReady(7));
    nvSurfMark(7, true);
    replaceWrite = true;
    assert(!nvSurfWaitReady(7) && sleeps == 2);
    replaceWrite = false;
    assert(!nvSurfWaitReady(7) && sleeps == 3);
    nvSurfMark(7, false);
    assert(nvSurfWaitReady(7) && gCntSurfTimeouts == 3);
}
'''
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / 'test'
    subprocess.run(['clang++', '-std=c++17', '-x', 'c++', '-', '-o', binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], timeout=5, check=True)
print('PASS: timeout, second reader, producer release and overlapping writes')
