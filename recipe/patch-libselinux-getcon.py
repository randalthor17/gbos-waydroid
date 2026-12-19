#!/usr/bin/env python3
# Host kernels with NO active LSM (NixOS default): reading /proc/self/attr/current fails with EINVAL, so libselinux's
# getcon() / getpidcon() fail. Android 17's keystore2 calls them in check_keystore_permission and returns an error for every
# call; system_server then dies in LockSettingsService ("Failed to initialize Keystore super keys").
# With AppArmor active the file simply reads "unconfined" and nothing is needed, which is why the project never hit it.
#
# Patch (on top of libselinux-gb.so, the output of patch-libselinux-base.py + patch-libselinux-ctx.py):
#   getcon(char **con)               -> *con = strdup("u:r:system_server:s0"); return 0
#   getpidcon(pid_t pid, char **con) -> same
# The value is irrelevant: SELinux is reported disabled in this libselinux (is_selinux_enabled -> 0) and nothing enforces it.
# The string is a real malloc'd copy, so freecon() works. Usage: patch-libselinux-getcon.py IN OUT
import hashlib, struct, sys
src, dst = sys.argv[1], sys.argv[2]
b = bytearray(open(src, "rb").read())
# Input: libselinux-gb.so (base + ctx patches), optionally already carrying gbos-overlay.sh's getprevcon patch, so the file is
# identified by the original bytes of the two functions rather than by one md5.
assert len(b) == 151920, "unexpected libselinux size"
assert b[0x17140:0x17150].hex() == "554889e54156534883ec104889fb6448" and b[0x176b0:0x176c0].hex() == "554889e54156534883ec1064488b0425", "getcon/getpidcon are not the expected code"
STRDUP_PLT = 0x1bab0                                 # same PLT slot patch-libselinux-ctx.py uses
GETCON, GETCON_LEN = 0x17140, 149
GETPIDCON, GETPIDCON_LEN = 0x176b0, 137
CTX = b"u:r:system_server:s0\0"

def stub(fn, take_second):
    """push <con**>; lea rdi,[rip+str]; call strdup; pop <con**>; mov [reg],rax; xor eax,eax; ret ; then the string"""
    pushreg, popreg, mov = (b"\x56", b"\x5e", b"\x48\x89\x06") if take_second else (b"\x57", b"\x5f", b"\x48\x89\x07")
    str_off = fn + 32
    out = pushreg                                    # push rsi / push rdi   (also aligns the stack for the call)
    lea_at = fn + len(out)
    out += b"\x48\x8d\x3d" + struct.pack("<i", str_off - (lea_at + 7))        # lea rdi,[rip+str]
    call_at = fn + len(out)
    out += b"\xe8" + struct.pack("<i", STRDUP_PLT - (call_at + 5))            # call strdup@plt
    out += popreg + mov + b"\x31\xc0\xc3"                                     # pop; mov [reg],rax; xor eax,eax; ret
    assert len(out) <= 32, len(out)
    return out.ljust(32, b"\xcc") + CTX

for fn, ln, second in ((GETCON, GETCON_LEN, False), (GETPIDCON, GETPIDCON_LEN, True)):
    s = stub(fn, second)
    assert len(s) <= ln, "stub does not fit"
    b[fn:fn + len(s)] = s
open(dst, "wb").write(b)
print("patched getcon @ %#x and getpidcon @ %#x" % (GETCON, GETPIDCON))
