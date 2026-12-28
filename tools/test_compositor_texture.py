#!/usr/bin/env python3
"""Exercise the compositor's weak promotion at the original ARC optimization level."""
import pathlib
import subprocess
import tempfile

source = (pathlib.Path(__file__).resolve().parents[1] / "plugin/NVMTLObjects.m").read_text()
start = source.index("static os_unfair_lock nvmtl_ws_texture_lock")
lookup = source[start:source.index("// Synthesize the public getter", start)]
start = source.index("- (instancetype)init {", source.index("@implementation NVMTLTexture\n"))
init = source[start:source.index("\n}", start) + 2]
start = source.index("- (void)dealloc {", start)
dealloc = source[start:source.index("    // the heap slot", start)] + "}\n"
start = source.index("- (void)setFragmentTexture:")
bind = source[start:source.index("    if (!nt)", start)]
test = r'''
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/message.h>
#import <os/lock.h>
#include <assert.h>
static bool nvmtl_is_window_server(void) { return true; }
@interface NVMTLTexture : NSObject
@end
''' + lookup + '@implementation NVMTLTexture\n' + init + dealloc + r'''
@end
@interface Encoder : NSObject
@property(nonatomic, strong) NVMTLTexture *bound;
@end
@implementation Encoder
''' + bind + r'''
    self.bound = nt;
}
@end
static void submit(Encoder *encoder, uintptr_t address) {
    ((void (*)(id, SEL, uintptr_t, NSUInteger))objc_msgSend)(
        encoder, @selector(setFragmentTexture:atIndex:), address, 0);
}
int main(void) {
    @autoreleasepool {
        Encoder *encoder = [Encoder new];
        __weak NVMTLTexture *weak;
        uintptr_t old;
        @autoreleasepool {
            NVMTLTexture *t = [NVMTLTexture new];
            old = (uintptr_t)(__bridge void *)t;
            weak = t;
            submit(encoder, old);
            assert(encoder.bound == t);
            submit(encoder, 0xdf950025eb20ULL);
            assert(!encoder.bound);
            submit(encoder, 0x11dfff8535ca4f1ULL);
            assert(!encoder.bound);
        }
        assert(!weak);
        submit(encoder, old);
        assert(!encoder.bound);
        submit(encoder, 0);
        assert(!encoder.bound);
        dispatch_apply(10000, DISPATCH_APPLY_AUTO, ^(size_t i) {
            @autoreleasepool {
                NVMTLTexture *t = [NVMTLTexture new];
                assert(nvmtl_fragment_texture((__bridge void *)t) == t);
            }
        });
        assert(nvmtl_ws_textures.count == 0);
    }
}
'''
with tempfile.TemporaryDirectory() as directory:
    binary = pathlib.Path(directory) / "check"
    subprocess.run(["clang", "-fobjc-arc", "-O1", "-framework", "Foundation",
                    "-x", "objective-c", "-", "-o", binary], input=test, text=True, check=True)
    subprocess.run([binary], check=True, timeout=20)
print("PASS: both crash addresses, expired and live textures, nil, concurrent lifetime")
