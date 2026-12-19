#!/usr/bin/env python3
"""vnni_compat.py: run the Googlebook userland on CPUs that have AVX512-VNNI but not AVX-VNNI (AMD Zen 4 / Zen 5-era parts
before AVX-VNNI, Intel server parts), without a kernel module and without a per-instruction trap.

The image is built for a CPU with AVX-VNNI and uses the VEX-encoded dot-product instructions (vpdpbusd, vpdpbusds, vpdpwssd,
vpdpwssds) in boot-critical code (linker64, init, surfaceflinger, libhwui ...). Those four opcodes have an EVEX encoding that
AVX512_VNNI + AVX512VL CPUs do execute, with the same result. The VEX form is 5 bytes and the EVEX form 6, so it cannot be
rewritten in place; but 5 bytes is exactly a `jmp rel32`. Every site becomes a jump to a trampoline (EVEX instruction,
`jmp` back) kept in a new PT_LOAD that is made from the file's PT_NOTE. Static, offline, full speed.

Sites are found by walking every function listed in .eh_frame instruction by instruction with Capstone, so only real,
instruction-aligned sites are touched (a raw byte scan finds false positives). Candidates in code without unwind info are
reported and left alone.

Libraries that contain BoringCrypto's FIPS self-check (libcrypto) refuse to load once their code changed. Their stored hash
is recomputed the way BoringSSL's own build does: load the patched copy under bionic, read the hash the module reports, write
it over the stored one. The result is no longer the validated binary; its own check is satisfied, not disabled.

  vnni_compat.py needed                       exit 0 if this CPU needs and can use the patch (prints why)
  vnni_compat.py find FILE                    list the sites in one ELF
  vnni_compat.py tree ROOT [--work DIR] [--dry-run]
        ROOT is the merged system-as-root tree (system, system_ext, product). Patches ELF files in place (keeping owner, mode and
        xattrs), and stages the VNNI-bearing files of every APEX under ROOT/system/etc/vnni-gb/ with an init .rc that bind-mounts
        them over the APEX copies (the same mechanism recipe/netbpfload.rc uses).

Needs python3 `capstone` and `elftools` (Debian: python3-capstone python3-pyelftools), erofs-utils (fsck.erofs), unzip, and a C
compiler (the bionic harness for the FIPS rehash).
"""
import argparse
import multiprocessing as mp
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

VNNI_OPS = (0x50, 0x51, 0x52, 0x53)
PREFILTER = re.compile(rb"\xc4[\x00-\xff][\x00-\xff][\x50-\x53][\x00-\xff]", re.S)
FIPS_MARK = b"FIPS integrity test"


def die(msg):
    print("vnni_compat: " + msg, file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------- the CPU
def cpu_flags():
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("flags"):
                    return set(line.split(":", 1)[1].split())
    except OSError:
        pass
    return None


def cpu_verdict(flags=None):
    """(needed, possible, why). needed: no avx_vnni. possible: the EVEX forms exist (avx512_vnni and avx512vl)."""
    flags = cpu_flags() if flags is None else flags
    if flags is None:
        return False, False, "cannot read /proc/cpuinfo"
    if "avx_vnni" in flags:
        return False, True, "the CPU has AVX-VNNI"
    if {"avx512_vnni", "avx512vl"} <= flags:
        return True, True, "no AVX-VNNI, but AVX512_VNNI + AVX512VL execute the same operation (EVEX encoding)"
    return True, False, "neither AVX-VNNI nor AVX512_VNNI+AVX512VL: the instructions would have to be emulated (kernel/gbos-vexemu.py)"


# ---------------------------------------------------------------- site finding
def _imports():
    try:
        import capstone
        from elftools.elf.elffile import ELFFile
    except ImportError as e:
        die("missing python module (%s). Debian/Ubuntu: sudo apt install python3-capstone python3-pyelftools; NixOS: nix develop" % e.name)
    return capstone, ELFFile


def vnni_len(code, i):
    """Length of a VEX3 VNNI instruction at code[i:], or 0."""
    if i + 6 > len(code) or code[i] != 0xC4:
        return 0
    b1, b2, op = code[i + 1], code[i + 2], code[i + 3]
    if (b1 & 0x1F) != 2 or (b2 & 3) != 1 or op not in VNNI_OPS:
        return 0
    modrm = code[i + 4]
    mod, rm = modrm >> 6, modrm & 7
    n = 5
    if mod != 3 and rm == 4:
        n += 1
        if mod == 0 and i + 5 < len(code) and (code[i + 5] & 7) == 5:
            n += 4
    if mod == 1:
        n += 1
    elif mod == 2:
        n += 4
    elif mod == 0 and rm == 5:
        n += 4
    return n


def to_evex(ins):
    b1, b2, op, modrm = ins[1], ins[2], ins[3], ins[4]
    L = (b2 >> 2) & 1
    head = bytes([0x62, (b1 & 0xE0) | 0x12, (b2 & 0xFB) | 0x04, 0x28 if L else 0x08, op])
    mod, rm = modrm >> 6, modrm & 7
    rest = ins[5:]
    if mod in (3, 2, 0):                         # reg, disp32, none, RIP-relative (rebased by the caller)
        return head + bytes([modrm]) + rest
    sib = 1 if rm == 4 else 0                    # disp8 form: EVEX scales disp8 by the vector length
    d8 = struct.unpack("b", rest[sib:sib + 1])[0]
    n = 32 if L else 16
    if d8 % n == 0:
        return head + bytes([modrm]) + rest[:sib] + struct.pack("b", d8 // n)
    return head + bytes([(modrm & 0x3F) | 0x80]) + rest[:sib] + struct.pack("<i", d8)


def find_sites(data):
    """-> (sites [(vaddr, fileoff, length)], info). data is the whole ELF file."""
    capstone, ELFFile = _imports()
    import io
    elf = ELFFile(io.BytesIO(data))
    loads = [(s["p_vaddr"], s["p_offset"], s["p_filesz"], s["p_flags"]) for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]

    def v2o(v):
        for va, off, fsz, fl in loads:
            if va <= v < va + fsz:
                return off + v - va, va + fsz - v, fl
        return None

    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    ranges = set()
    try:
        for e in elf.get_dwarf_info().EH_CFI_entries():
            if type(e).__name__ == "FDE":
                ranges.add((e["initial_location"], e["initial_location"] + e["address_range"]))
    except Exception:
        pass
    sites = {}
    bad = 0
    covered = []
    for start, end in sorted(ranges):
        r = v2o(start)
        if not r or not (r[2] & 1):
            continue
        pc, ok = start, True
        while pc < end:
            o, room, _ = v2o(pc)
            ins = next(md.disasm(data[o:o + min(15, room)], pc, 1), None)
            if ins is not None:
                pc += ins.size
                continue
            n = vnni_len(data, o)
            if n:
                sites[pc] = (pc, o, n)
                pc += n
                continue
            ok = False
            break
        covered.append((start, pc))
        bad += not ok
    # byte-pattern candidates in executable segments that no verified walk reached
    unverified = []
    for va, off, fsz, fl in loads:
        if not fl & 1:
            continue
        for m in PREFILTER.finditer(data, off, off + fsz):
            i = m.start()
            if (data[i + 1] & 0x1F) == 2 and (data[i + 2] & 3) == 1 and vnni_len(data, i):
                v = va + i - off
                if v not in sites and not any(s <= v < e for s, e in covered):
                    unverified.append(v)
    # Code without unwind info (e.g. libcrypto_httpengine.so): a linear sweep over the executable segments. A candidate is accepted only
    # when the sweep reaches it on an instruction boundary after at least CLEAN_RUN consecutively decoded instructions (so a misaligned
    # or data byte pattern is not taken for code).
    CLEAN_RUN = 12
    still = []
    if unverified:
        want = set(unverified)
        for va, off, fsz, fl in loads:
            if not fl & 1:
                continue
            pc, end, run = va, va + fsz, 0
            while pc < end:
                o = off + pc - va
                ins = next(md.disasm(data[o:o + min(15, end - pc)], pc, 1), None)
                if ins is not None:
                    pc += ins.size
                    run += 1
                    continue
                n = vnni_len(data, o)
                if n:
                    if pc in want and run >= CLEAN_RUN:
                        sites[pc] = (pc, o, n)
                        want.discard(pc)
                    pc += n
                    run += 1
                    continue
                pc += 1
                run = 0
        still = sorted(want)
    else:
        still = []
    return sorted(sites.values()), {"functions": len(ranges), "undecodable_functions": bad, "unverified": still}


# ---------------------------------------------------------------- patching
def patch_bytes(data):
    """-> (new_bytes or None, n_sites, info)."""
    sites, info = find_sites(data)
    if not sites:
        return None, 0, info
    b = bytearray(data)
    phoff, = struct.unpack_from("<Q", b, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", b, 0x36)
    ph = [(phoff + i * phentsize,) + struct.unpack_from("<IIQQQQQQ", b, phoff + i * phentsize) for i in range(phnum)]
    loads = [p for p in ph if p[1] == 1]
    note = next((p for p in ph if p[1] == 4), None)
    if note is None:
        raise RuntimeError("no PT_NOTE to turn into the trampoline segment")
    page = max(0x1000, max(p[8] for p in loads))                # largest alignment (Android uses 16 KiB)
    newva = (max(p[4] + p[7] for p in loads) + page - 1) & ~(page - 1)
    newoff = (len(b) + page - 1) & ~(page - 1)
    tramp = bytearray()
    for va, off, n in sites:
        ins = bytes(b[off:off + n])
        ev = to_evex(ins)
        t_va, ret_va = newva + len(tramp), va + n
        if (ins[4] >> 6) == 0 and (ins[4] & 7) == 5:           # RIP-relative: same target from the new address
            d, = struct.unpack("<i", ev[-4:])
            nd = d + (ret_va - (t_va + len(ev)))
            if not -2**31 <= nd < 2**31:
                raise RuntimeError("RIP-relative displacement out of range")
            ev = ev[:-4] + struct.pack("<i", nd)
        tramp += ev
        tramp += b"\xe9" + struct.pack("<i", ret_va - (newva + len(tramp) + 5))     # rel32 counts from the END of the jmp
        b[off:off + 5] = b"\xe9" + struct.pack("<i", t_va - (va + 5))
        for k in range(5, n):
            b[off + k] = 0x90
    b += b"\x00" * (newoff - len(b)) + tramp
    struct.pack_into("<IIQQQQQQ", b, note[0], 1, 5, newoff, newva, newva, len(tramp), len(tramp), page)
    return bytes(b), len(sites), info


# ---------------------------------------------------------------- FIPS self-check (BoringCrypto in libcrypto)
HARNESS_C = r"""
/* Runs under bionic: dlopen(argv[1]). Loading runs the library's constructors, i.e. BoringCrypto's integrity test. */
extern void *dlopen(const char *, int);
extern char *dlerror(void);
static long sc3(long n, long a, long b, long c) { long r; __asm__ volatile("syscall" : "=a"(r) : "0"(n), "D"(a), "S"(b), "d"(c) : "rcx", "r11", "memory"); return r; }
void real_start(long *sp) {
  long argc = sp[0];
  char **argv = (char **)(sp + 1);
  /* when the linker is run directly (linker64 harness LIB) the program may see the linker as argv[0]: take the LAST argument */
  void *h = argc >= 2 ? dlopen(argv[argc - 1], 1) : 0;      /* RTLD_LAZY: only the load-time self-check matters, not every import */
  if (!h) { char *e = dlerror(); long n = 0; while (e && e[n]) n++; sc3(1, 2, (long)"dlopen failed: ", 15); if (n) sc3(1, 2, (long)e, n); sc3(1, 2, (long)"\n", 1); sc3(231, 3, 0, 0); }
  sc3(1, 1, (long)"loaded\n", 7);
  sc3(231, 0, 0, 0);
}
__asm__(".globl _start\n_start:\n mov %rsp,%rdi\n and $-16,%rsp\n call real_start\n");
"""


class Bionic:
    """Android's own dynamic linker and libc from the image's runtime APEX, runnable on a plain Linux host."""

    def __init__(self, root, work):
        work = os.path.abspath(work)
        root = os.path.abspath(root)
        self.dir = os.path.join(work, "bionic-rt")
        apex = os.path.join(root, "system/apex/com.android.runtime.apex")
        if not os.path.exists(apex):
            raise RuntimeError("no runtime APEX at %s" % apex)
        extract_apex(apex, self.dir)
        self.linker = os.path.join(self.dir, "bin/linker64")
        self.libdirs = [os.path.join(self.dir, "lib64/bionic"), os.path.join(root, "system/lib64")]
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            raise RuntimeError("no C compiler for the bionic harness")
        src = os.path.join(work, "bionic_dlopen.c")
        open(src, "w").write(HARNESS_C)
        self.harness = os.path.join(work, "bionic_dlopen")
        r = subprocess.run([cc, "-O1", "-nostdlib", "-fno-stack-protector", "-o", self.harness, src,
                            "-Wl,--dynamic-linker=" + self.linker, "-Wl,--allow-shlib-undefined", "-Wl,--no-as-needed",
                            self.libdirs[0] + "/libc.so", self.libdirs[0] + "/libdl.so"], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("cannot build the bionic harness: " + r.stderr[-300:])

    def _stub(self, name):
        stubs = os.path.join(self.dir, "stubs")
        os.makedirs(stubs, exist_ok=True)
        src = os.path.join(stubs, name + ".c")
        open(src, "w").write("/* empty stand-in for a library that lives in another APEX */\n")
        cc = shutil.which("cc") or shutil.which("gcc")
        subprocess.run([cc, "-shared", "-nostdlib", "-o", os.path.join(stubs, name), src], check=True, capture_output=True)
        return stubs

    def load(self, lib):
        """Load `lib` under bionic. A dependency that lives in another APEX is replaced by an empty stub (the integrity check
        only needs the load to succeed): retried until nothing more is reported missing."""
        stubs = os.path.join(self.dir, "stubs")
        # the library's own dependencies other than the core ones come from other APEXes with long dependency chains: stand-ins
        _cs, ELFFile = _imports()
        with open(lib, "rb") as f:
            dyn = ELFFile(f).get_section_by_name(".dynamic")
            needed = [t.needed for t in dyn.iter_tags() if t.entry.d_tag == "DT_NEEDED"] if dyn else []
        for n in needed:
            if n not in ("libc.so", "libm.so", "libdl.so", "libc++.so", "libcrypto.so", "libssl.so", "liblog.so") \
               and not os.path.exists(os.path.join(stubs, n)):
                self._stub(n)
        for _ in range(12):
            dirs = ([stubs] if os.path.isdir(stubs) else []) + self.libdirs
            env = dict(os.environ, LD_LIBRARY_PATH=":".join(dirs))
            r = subprocess.run([self.linker, self.harness, os.path.abspath(lib)], capture_output=True, text=True, env=env)
            out = r.stdout + r.stderr
            m = re.search(r'library "([^"]+)" not found', out)
            if r.returncode != 0 and m and not os.path.exists(os.path.join(stubs, m.group(1))):
                self._stub(m.group(1))
                continue
            return r.returncode, out
        return r.returncode, out


def rehash_fips(path, bionic, log):
    for it in range(4):
        rc, out = bionic.load(path)
        m = re.search(r"Expected:\s+([0-9a-f]{64})\s+Calculated:\s+([0-9a-f]{64})", out)
        if not m:
            if rc == 0 and "loaded" in out:
                return True
            log("   FIPS rehash: load failed without the integrity message (rc=%d): %s" % (rc, out.strip()[-200:]))
            return False
        old, new = bytes.fromhex(m.group(1)), bytes.fromhex(m.group(2))
        b = bytearray(open(path, "rb").read())
        if b.count(old) != 1:
            log("   FIPS rehash: the stored hash occurs %d times in the file (need exactly 1)" % b.count(old))
            return False
        i = b.find(old)
        b[i:i + 32] = new
        with open(path, "r+b") as f:
            f.write(b)
    return False


# ---------------------------------------------------------------- APEX handling
class NotErofs(Exception):
    pass


def extract_apex(apex_file, dest):
    """Unpack an .apex (zip with apex_payload.img = erofs) into dest (no root needed)."""
    os.makedirs(dest, exist_ok=True)
    img = os.path.join(dest + ".payload.img")
    with open(img, "wb") as out:
        r = subprocess.run(["unzip", "-p", apex_file, "apex_payload.img"], stdout=out, stderr=subprocess.PIPE)
    if r.returncode:
        raise RuntimeError("cannot unpack %s: %s" % (apex_file, r.stderr.decode(errors="replace").strip()))
    r = subprocess.run(["fsck.erofs", "--extract=" + dest, img], capture_output=True, text=True)
    os.unlink(img)
    if not os.path.exists(os.path.join(dest, "apex_manifest.pb")):
        out = r.stdout + r.stderr
        if "valid erofs superblock" in out:
            raise NotErofs(os.path.basename(apex_file))      # e.g. the CTS shim APEX: an ext4 payload that holds no code
        raise RuntimeError("fsck.erofs could not extract %s: %s" % (apex_file, out[-200:]))


def apex_name(extracted):
    b = open(os.path.join(extracted, "apex_manifest.pb"), "rb").read()
    if b[:1] != b"\x0a":
        raise RuntimeError("unexpected apex_manifest.pb")
    n = b[1]                                                      # name < 128 bytes: one-byte length
    return b[2:2 + n].decode()


# ---------------------------------------------------------------- scanning
def is_candidate(path):
    try:
        if os.path.islink(path) or os.path.getsize(path) < 4096:
            return None
        with open(path, "rb") as f:
            if f.read(4) != b"\x7fELF":
                return None
            f.seek(0)
            data = f.read()
    except OSError:
        return None
    if data[4] != 2 or struct.unpack_from("<H", data, 18)[0] != 62:
        return None
    for m in PREFILTER.finditer(data):
        if (data[m.start() + 1] & 0x1F) == 2 and (data[m.start() + 2] & 3) == 1:
            return data
    return None


def _scan_one(path):
    data = is_candidate(path)
    if data is None:
        return None
    try:
        new, n, info = patch_bytes(data)
    except Exception as e:                                          # keep going; reported below
        return (path, 0, None, {"error": repr(e)})
    return (path, n, new, info)


def walk(root, skip=()):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if os.path.join(dp, d) not in skip]
        for f in fn:
            yield os.path.join(dp, f)


def patch_tree(root, work, dry_run=False, log=print):
    needed, possible, why = cpu_verdict()
    log("CPU: " + why)
    if not possible:
        die("this CPU cannot run the EVEX forms; use kernel/gbos-vexemu.py instead")
    root = os.path.abspath(root)
    stats = {"files": 0, "sites": 0, "apex_files": 0, "apex_sites": 0, "fips": 0, "unverified": 0, "errors": 0}
    fips_todo = []
    # 1. the system-as-root tree
    skip = {os.path.join(root, "system/etc/vnni-gb")}
    with mp.Pool(min(8, os.cpu_count() or 2)) as pool:
        results = list(pool.imap_unordered(_scan_one, [p for p in walk(root, skip) if not p.endswith(".apex")], chunksize=4))
    for r in sorted(x for x in results if x):
        path, n, new, info = r
        rel = os.path.relpath(path, root)
        if "error" in info:
            log("  ERROR %s: %s" % (rel, info["error"]))
            stats["errors"] += 1
            continue
        if info["unverified"]:
            stats["unverified"] += len(info["unverified"])
            log("  note: %s has %d VNNI-looking byte patterns in code without unwind info; left alone" % (rel, len(info["unverified"])))
        if not n:
            continue
        stats["files"] += 1
        stats["sites"] += n
        log("  patch %-60s %4d sites" % (rel, n))
        if not dry_run:
            with open(path, "r+b") as f:                            # same inode: owner, mode and xattrs stay
                f.seek(0)
                f.write(new)
                f.truncate()
            if FIPS_MARK in new:
                fips_todo.append(path)
    # 2. the APEXes: patched copies are staged and bind-mounted over the APEX contents at boot
    binds = []
    stage_root = os.path.join(root, "system/etc/vnni-gb")
    apex_dir = os.path.join(root, "system/apex")
    fips_apex = []
    for name in sorted(os.listdir(apex_dir)) if os.path.isdir(apex_dir) else []:
        if not name.endswith(".apex"):
            continue
        ex = os.path.join(work, "apex", name[:-5])
        try:
            extract_apex(os.path.join(apex_dir, name), ex)
            aname = apex_name(ex)
        except NotErofs:
            log("  note: %s has a non-erofs payload (a test stub); skipped" % name)
            continue
        except Exception as e:
            log("  ERROR %s: %s" % (name, e))
            stats["errors"] += 1
            continue
        with mp.Pool(min(8, os.cpu_count() or 2)) as pool:
            res = list(pool.imap_unordered(_scan_one, list(walk(ex)), chunksize=4))
        for r in sorted(x for x in res if x):
            path, n, new, info = r
            rel = os.path.relpath(path, ex)
            if "error" in info:
                log("  ERROR %s:%s: %s" % (aname, rel, info["error"]))
                stats["errors"] += 1
                continue
            if info["unverified"]:
                stats["unverified"] += len(info["unverified"])
                log("  note: %s:%s has %d unverified VNNI-looking patterns; left alone" % (aname, rel, len(info["unverified"])))
            if not n:
                continue
            stats["apex_files"] += 1
            stats["apex_sites"] += n
            dest = os.path.join(stage_root, aname, rel)
            log("  patch apex %-52s %4d sites" % (aname + ":" + rel, n))
            binds.append(("/system/etc/vnni-gb/%s/%s" % (aname, rel), "/apex/%s/%s" % (aname, rel)))
            if not dry_run:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(new)
                # a bind mount shows the source file's own mode: keep the original's execute bits (linker64 etc.)
                os.chmod(dest, (os.stat(path).st_mode & 0o755) | 0o444)
                if FIPS_MARK in new:
                    fips_apex.append(dest)
    # 3. BoringCrypto's stored hash
    if (fips_todo or fips_apex) and not dry_run:
        bionic = Bionic(root, work)
        for p in fips_todo + fips_apex:
            ok = rehash_fips(p, bionic, log)
            log("  FIPS hash %s: %s" % (os.path.relpath(p, root), "recomputed" if ok else "FAILED"))
            stats["fips" if ok else "errors"] += 1
    # 4. init: bind the patched APEX files over the mounted ones, at the point the project already uses for its own APEX patches
    if binds and not dry_run:
        rc = os.path.join(root, "system/etc/init/vnni-compat.rc")
        with open(rc, "w") as f:
            f.write("# Generated by installer/vnni_compat.py: AVX-VNNI (VEX) sites rewritten for CPUs with AVX512_VNNI only.\n"
                    "# Patched copies of APEX files are bound over the mounted APEX contents, as recipe/netbpfload.rc does for its own.\n\n"
                    "on load-bpf-programs\n")
            for src, dst in binds:
                f.write("    mount none %s %s bind\n" % (src, dst))
        os.chmod(rc, 0o644)
        log("  wrote system/etc/init/vnni-compat.rc (%d bind mounts)" % len(binds))
    log("done: %(files)d files / %(sites)d sites in the tree, %(apex_files)d files / %(apex_sites)d sites in APEXes, "
        "%(fips)d FIPS hashes recomputed, %(unverified)d unverified candidates left alone, %(errors)d errors" % stats)
    return 1 if stats["errors"] else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("needed")
    f = sub.add_parser("find")
    f.add_argument("file")
    t = sub.add_parser("tree")
    t.add_argument("root")
    t.add_argument("--work", help="scratch directory (default: a temporary one next to ROOT)")
    t.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.cmd == "needed":
        needed, possible, why = cpu_verdict()
        print(("needed and possible: " if needed and possible else "needed but NOT possible: " if needed else "not needed: ") + why)
        return 0 if needed and possible else 1
    if a.cmd == "find":
        data = open(a.file, "rb").read()
        sites, info = find_sites(data)
        print("%d sites; %d functions, %d undecodable, %d unverified byte patterns" %
              (len(sites), info["functions"], info["undecodable_functions"], len(info["unverified"])))
        return 0
    work = a.work or tempfile.mkdtemp(prefix="vnni-", dir=os.path.dirname(os.path.abspath(a.root)))
    os.makedirs(work, exist_ok=True)
    try:
        return patch_tree(a.root, work, a.dry_run)
    finally:
        if not a.work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
