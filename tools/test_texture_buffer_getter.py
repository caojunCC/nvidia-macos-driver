import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parents[1]
text = (root / "plugin/NVMTLObjects.m").read_text()
fails = 0


def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += 0 if ok else 1


header = (root / "plugin/NVMTLObjects.h").read_text()
impl = text.index("@implementation NVMTLTexture\n")
check("the public getter is synthesized directly over the strong backing buffer",
      "@property(nonatomic, strong, readonly) NVMTLBuffer *buffer;" in header
      and "@synthesize buffer = _backBuf;" in text[impl:impl + 200]
      and "- (id<MTLBuffer>)buffer {" not in text[impl:])
check("both view constructors inherit the owner's backing buffer, offset and stride",
      text.count("nvmtl_set_view_owner(v, _parent ?: self);") == 2
      and all(f"view->{field} = owner->{field};" in text for field in ("_backBuf", "_backOff", "_backBPR")))
track = text[text.index("static void nvmtl_purge_track(id r, MTLPurgeableState s) {"):]
track = track[:track.index("\n}\n") + 3]
pool = track.find("@autoreleasepool {")
check("purge tracking drains the weak table's temporaries in a local pool",
      0 <= pool < track.index("os_unfair_lock_lock(&gPurgeLock);"))
unlock = "os_unfair_lock_unlock(&gPurgeLock);"
check("the pool ends after the purge lock is released, so a dealloc it triggers can track purges again",
      pool >= 0 and re.fullmatch(r"\s*\}\s*\}\s*", track[track.index(unlock) + len(unlock):]) is not None)

print("FAILED" if fails else "all ok")
sys.exit(1 if fails else 0)
