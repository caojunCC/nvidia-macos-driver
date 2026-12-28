#!/usr/bin/env python3
"""Run-time plug and unplug can be noticed by polling (nvfbhotplugpoll=<seconds>, off by default), for GPUs that deliver no display-change event.

Issue 327: a GTX 1660 Ti laptop with mini-DP and HDMI on the GPU never sees a display added or removed while running. The poll re-arms a
thread call that kicks the same scan the event runs. Period validation is compiled from nvrm-fb-safety.h; the wiring is checked in
nvrm-fb.cpp. The control is rel-29, where only the event starts the scan."""
import pathlib, subprocess, tempfile
root = pathlib.Path(__file__).resolve().parents[1]
src = (root / 'kexts/NVRMFB/fb/nvrm-fb.cpp').read_text()
for need in ['PE_parse_boot_argn("nvfbhotplugpoll"', 'void NVRMNVDAFramebuffer::hotplugPollFire', 'thread_call_enter_delayed(gHotplugPoll, d)', 'hotplugKick();']:
    assert need in src, need
fixture = '#include <cassert>\n#include <cstdio>\n#include "nvrm-fb-safety.h"\nint main(){ assert(!nvrmHotplugPollValid(0) && nvrmHotplugPollValid(1) && nvrmHotplugPollValid(60) && !nvrmHotplugPollValid(61)); puts("PASS: poll period 1..60 s, wiring present"); }\n'
with tempfile.TemporaryDirectory() as d:
    d = pathlib.Path(d); (d/'t.cpp').write_text(fixture)
    subprocess.run(['clang++','-std=c++17','-Wall','-Werror',f'-I{root}/kexts/NVRMFB/fb',str(d/'t.cpp'),'-o',str(d/'t')],check=True)
    subprocess.run([str(d/'t')],check=True)

# Exercise the timer callback with a disconnected head and a missed reconnect.
start = src.index('void NVRMNVDAFramebuffer::hotplugPollFire(')
end = src.index('\n}', start) + 2
assert 'if (nnotify && gHotplugPoll && !gHotplugPollSec)' in src
fixture = r'''
#include <cassert>
#include <cstdint>
using thread_call_param_t = void *;
struct NVRMDisplayGate { bool valid() { return true; } };
static unsigned kicks, delay, gHotplugPollSec;
static bool ready = true;
static int kSecondScale = 1, gHotplugPoll = 1;
static void hotplugKick() { ++kicks; }
static void clock_interval_to_deadline(unsigned s, int, uint64_t *d) { *d = s; }
static void thread_call_enter_delayed(int, uint64_t d) { delay = d; }
struct NVRMNVDAFramebuffer {
    bool fStopping = false, fDpyLost = false;
    bool rmGpuReady() { return ready; }
    static void hotplugPollFire(void *, void *);
};
static NVRMNVDAFramebuffer primary, other, *gFB = &primary, *gFBs[] = {gFB, nullptr, &other};
''' + src[start:end] + r'''
int main() {
    auto poll = [] { delay = 0; NVRMNVDAFramebuffer::hotplugPollFire(nullptr, nullptr); };
    poll(); assert(!kicks && !delay);
    other.fDpyLost = true;
    poll(); assert(kicks == 1 && delay == 10);
    ready = false;
    poll(); assert(kicks == 1 && delay == 10);
    ready = true;
    poll(); assert(kicks == 2 && delay == 10);
    other.fStopping = true;
    poll(); assert(kicks == 2 && !delay);
    other.fStopping = other.fDpyLost = false;
    poll(); assert(kicks == 2 && !delay);
    gHotplugPollSec = 7;
    poll(); assert(kicks == 3 && delay == 7);
}
'''
with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / 'poll'
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Werror', '-x', 'c++', '-', '-o', binary],
                   input=fixture, text=True, check=True)
    subprocess.run([binary], check=True)
print('PASS: disconnected head, GPU standby, reconnect, stop and explicit polling')
