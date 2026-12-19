#!/usr/bin/env python3
"""Regression test for installer/vnni_compat.py. Needs only a C compiler, capstone and pyelftools; no Android image.

Builds a program with 264 VEX AVX-VNNI instruction forms, rewrites it with vnni_compat.patch_bytes, runs it and requires every
form to produce the scalar reference result. Skipped (exit 77) on a CPU without AVX512_VNNI+AVX512VL, which cannot run the EVEX
forms. On a CPU with native AVX-VNNI the unpatched program passes too; the point there is that the patched one still does."""
import os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "installer"))
import vnni_compat as V

needed, possible, why = V.cpu_verdict()
flags = V.cpu_flags() or set()
if not {"avx512_vnni", "avx512vl"} <= flags and "avx_vnni" not in flags:
    print("skip: " + why); sys.exit(77)
cc = shutil.which("cc") or shutil.which("gcc") or sys.exit("no C compiler")
d = tempfile.mkdtemp(prefix="vnni-test-")
try:
    subprocess.run([sys.executable, os.path.join(HERE, "vnni_forms_gen.py")], cwd=d, check=True, stdout=subprocess.DEVNULL)
    subprocess.run([cc, "-O1", "-fPIC", "-o", "forms", "forms.c"], cwd=d, check=True)
    data = open(os.path.join(d, "forms"), "rb").read()
    new, n, info = V.patch_bytes(data)
    assert new is not None and n == 264, "expected 264 sites, found %s" % n
    assert not info["unverified"], "unverified candidates: %s" % info["unverified"]
    open(os.path.join(d, "forms_p"), "wb").write(new)
    os.chmod(os.path.join(d, "forms_p"), 0o755)
    out = subprocess.run([os.path.join(d, "forms_p")], capture_output=True, text=True).stdout.strip().splitlines()[-1]
    print("patched:", out)
    if "pass=1056 sigill/segv=0 wrong=0" not in out:
        sys.exit("FAIL")
    print("OK: 264 forms x 4 data rounds correct after patching (%d sites rewritten)" % n)
finally:
    shutil.rmtree(d, ignore_errors=True)
