#!/usr/bin/env python3
"""GBOS installer driver (bring your own image).

    gbos-install.py check [--json]                         preflight: tools, session, disk, kernel options, add-ons; prints one install command for missing packages
    gbos-install.py addons  [--tree KERNEL_TREE] --out DIR --build   build the kernel add-on modules THIS machine needs (no root); --json for front-ends
    gbos-install.py fetch   --downloads DIR                download + verify every pinned input (resumable)
    gbos-install.py prepare --downloads DIR --work DIR     extract, patch and assemble the build folder
                            [--prebuilt DIR | --ndk DIR]

`prepare` leaves DIR ready for the recipe scripts (gbos-image.sh, gbos-overlay.sh), which run as root and are started
separately so nothing is changed on the host without you asking for it.

Nothing downloaded or derived is ever written inside this repository. Scratch data goes under --work (disk),
never /tmp: on many systems /tmp is RAM-backed and a multi-GB extraction would exhaust memory.

Python 3.8+, standard library only. External tools: erofs-utils, unzip, patchelf, e2fsprogs, make, gcc.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOCK = os.path.join(ROOT, "sources.lock")

CORE = ["googlebook_recovery", "waydroid_atv_system", "waydroid_atv_vendor", "chromium_webview"]
TOOLS = ["tool_aapt2", "tool_apksig", "tool_r8", "tool_android_all", "tool_smali", "tool_baksmali"]
NVIDIA = ["waydroid_nvidia_host", "waydroid_nvidia_guest"]
# GNOME Integration (phone link without GBOS): only what builds GBOS Cast and the phone helper. No Googlebook image.
GNOME_TOOLS = ["tool_aapt2", "tool_apksig", "tool_r8", "tool_android_all"]

# Rough scratch need in GiB (downloads ~9.6, extracted partitions ~8, donor tree ~3, headroom).
NEED_DOWNLOAD_GIB, NEED_WORK_GIB = 10, 25

# CONFIG option, required?, what breaks without it. 'y' or 'm' both count.
KERNEL = [
    ("ANDROID_BINDER_IPC", True, "Android IPC (binder)"),
    ("ANDROID_BINDERFS", True, "Android IPC (binderfs)"),
    ("MAC80211_HWSIM", True, "virtual Wi-Fi"),
    ("INPUT_UINPUT", True, "keyboard / mouse / touch bridge"),
    ("TUN", True, "container networking"),
    ("VETH", True, "container networking"),
    ("BRIDGE", True, "container networking"),
    ("NF_TABLES", True, "container firewall rules"),
    ("DUMMY", False, "virtual network devices"),
    ("IPVLAN", False, "LAN presence (phone and PC on the same network)"),
    ("BT_HCIVHCI", False, "virtual Bluetooth adapter"),
    # Android's netd talks to the LEGACY iptables tables, not nftables. Kernels since 6.12 put them behind *_LEGACY
    # switches, and a trimmed custom config can have the base module but none of the tables.
    ("NETFILTER_XTABLES_LEGACY", True, "legacy iptables core (netd)"),
    ("IP_NF_IPTABLES_LEGACY", True, "legacy iptables, IPv4 (netd)"),
    ("IP6_NF_IPTABLES_LEGACY", True, "legacy iptables, IPv6 (netd)"),
    ("IP_NF_FILTER", True, "iptables filter table, IPv4 (netd)"),
    ("IP_NF_NAT", True, "iptables nat table, IPv4 (netd)"),
    ("IP_NF_MANGLE", True, "iptables mangle table, IPv4 (netd)"),
    ("IP_NF_RAW", True, "iptables raw table, IPv4 (netd)"),
    ("IP6_NF_FILTER", True, "iptables filter table, IPv6 (netd)"),
    ("IP6_NF_NAT", True, "iptables nat table, IPv6 (netd)"),
    ("IP6_NF_MANGLE", True, "iptables mangle table, IPv6 (netd)"),
    ("IP6_NF_RAW", True, "iptables raw table, IPv6 (netd)"),
    ("EROFS_FS", True, "mounting the Googlebook system image"),
    ("BLK_DEV_LOOP", True, "mounting images"),
    ("BPF_SYSCALL", True, "Android networking (eBPF)"),
    ("CGROUP_BPF", True, "Android networking (eBPF)"),
    ("PSI", True, "memory-pressure monitor"),
    ("USERFAULTFD", True, "Android runtime"),
    ("SYSVIPC", True, "shared memory"),
    ("MEMFD_CREATE", False, "shared memory (the syscall is always present on current kernels)"),
]


# ---------------------------------------------------------------- helpers
def die(msg):
    sys.exit("error: " + msg)


_QUIET = False      # set by `check --json`: the text goes away, only the JSON is printed


def say(msg):
    if not _QUIET:
        print(msg, flush=True)


def find_tool(name):
    for d in os.environ.get("PATH", "").split(os.pathsep) + ["/sbin", "/usr/sbin"]:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def run(cmd, cwd=None, quiet=False):
    """Run a command at low CPU and I/O priority so the desktop stays usable."""
    prefix = ["nice", "-n", "10"]
    if shutil.which("ionice"):
        prefix = ["ionice", "-c3"] + prefix
    r = subprocess.run(prefix + cmd, cwd=cwd, stdout=subprocess.PIPE if quiet else None,
                       stderr=subprocess.STDOUT if quiet else None, text=True)
    if r.returncode != 0:
        die("command failed (%d): %s%s" % (r.returncode, " ".join(cmd), ("\n" + r.stdout) if quiet and r.stdout else ""))
    return r


def parse_lock():
    entries = {}
    with open(LOCK) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 5:
                die("malformed line in sources.lock: %r" % line)
            name, url, size, sha, note = parts[0], parts[1], int(parts[2]), parts[3], parts[4]
            entries[name] = dict(name=name, url=url, size=size, sha=sha, note=note, file=os.path.basename(url))
    return entries


def sha256_file(path, progress=None):
    h = hashlib.sha256()
    done = 0
    t0 = time.time()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(8 << 20), b""):
            h.update(blk)
            done += len(blk)
            if progress and time.time() - t0 > 2:
                t0 = time.time()
                sys.stderr.write("\r  hashing %s  %5.1f GiB" % (progress, done / 2**30))
                sys.stderr.flush()
    if progress:
        sys.stderr.write("\r" + " " * 60 + "\r")
    return h.hexdigest()


def verified(path, entry):
    """True if PATH matches the pinned size and sha256. A sidecar remembers a past success for the same
    size+mtime so a 7.8 GB file is not re-hashed on every run."""
    if not os.path.isfile(path) or os.path.getsize(path) != entry["size"]:
        return False
    st = os.stat(path)
    side = path + ".verified"
    try:
        with open(side) as f:
            j = json.load(f)
        if j.get("sha256") == entry["sha"] and j.get("size") == st.st_size and j.get("mtime_ns") == st.st_mtime_ns:
            return True
    except (OSError, ValueError):
        pass
    if sha256_file(path, entry["file"]) != entry["sha"]:
        return False
    try:
        with open(side, "w") as f:
            json.dump({"sha256": entry["sha"], "size": st.st_size, "mtime_ns": st.st_mtime_ns}, f)
    except OSError:
        pass
    return True


# ---------------------------------------------------------------- check
def kernel_options():
    """Return {OPTION: 'y'|'m'|None} for the running kernel, or None if its config is unavailable."""
    cands = ["/proc/config.gz", "/boot/config-" + os.uname().release]
    for c in cands:
        if os.path.exists(c):
            op = gzip.open if c.endswith(".gz") else open
            try:
                with op(c, "rt") as f:
                    out = {}
                    for line in f:
                        if line.startswith("CONFIG_") and "=" in line:
                            k, v = line.strip().split("=", 1)
                            out[k[7:]] = v
                    return out
            except OSError:
                continue
    return None


# CPU instruction sets the Googlebook userland needs. The image is compiled for a recent CPU baseline and uses these
# unconditionally in boot-critical binaries (disassembled: linker64 24 GFNI / 38 VAES / 16 AVX-VNNI, init 27/38/14,
# surfaceflinger 44 GFNI / 28 VNNI, libcrypto 81 GFNI / 1215 VAES / 128 SHA-NI). On a CPU without them Android's very
# first process dies with SIGILL after ~0.3 s. The flag names are those of /proc/cpuinfo. Present on the machine this
# was developed on (Intel Core i5-13420H, 13th gen); absent on an Intel Core i5-8200Y (8th gen), where it fails.
CPU_NEED = [
    ("gfni", "Galois-field instructions (linker64, init, surfaceflinger, libcrypto ...)"),
    ("vaes", "256-bit AES (linker64, init, libcrypto)"),
    ("vpclmulqdq", "256-bit carry-less multiply"),
    ("avx_vnni", "AVX-VNNI dot products (linker64, init, surfaceflinger, libhwui)"),
    ("sha_ni", "SHA extensions (libcrypto)"),
    ("avx2", "AVX2"), ("bmi2", "BMI2"), ("fma", "FMA"), ("aes", "AES-NI"), ("pclmulqdq", "PCLMULQDQ"), ("adx", "ADX"),
]


def vnni_compat_applies(flags):
    """No AVX-VNNI, but AVX512_VNNI + AVX512VL (AMD Zen 4, Intel server parts): installer/vnni_compat.py rewrites the VEX-encoded
    dot-product instructions in the image to their EVEX twins at build time, so nothing has to be emulated."""
    return flags is not None and "avx_vnni" not in flags and {"avx512_vnni", "avx512vl"} <= flags


def vnni_compat_modules_missing():
    import importlib.util
    return [m for m, pkg in (("capstone", "python3-capstone"), ("elftools", "python3-pyelftools")) if importlib.util.find_spec(m) is None]


def cpu_flags():
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("flags"):
                    return set(line.split(":", 1)[1].split())
    except OSError:
        pass
    return None


BOOL_OPTIONS = {"ANDROID_BINDER_IPC", "ANDROID_BINDERFS", "BPF_SYSCALL", "CGROUP_BPF", "PSI", "USERFAULTFD", "SYSVIPC",
                "MEMFD_CREATE", "NETFILTER_XTABLES_LEGACY"}      # yes/no options; everything else is a tristate (m by default)


def cmd_kernel_fragment(a):
    """Print the kernel config fragment with every option GBOS needs. Merge it into your own kernel's .config
    (scripts/kconfig/merge_config.sh), run `make olddefconfig`, rebuild, install, reboot."""
    have = {}
    if a.base:
        try:
            with open(a.base) as f:
                for line in f:
                    if line.startswith("CONFIG_") and "=" in line:
                        k, v = line.strip().split("=", 1)
                        have[k[7:]] = v
        except OSError as e:
            die("cannot read --base %s: %s" % (a.base, e))
    say("# GBOS kernel requirements (generated by `gbos-install.py kernel-fragment`; the same list `check` tests).")
    if a.base:
        say("# Only what %s lacks: options it already has as y or m are left alone (a fragment must never downgrade =y to =m)." % os.path.basename(a.base))
    n = 0
    for name, required, why in KERNEL:
        if not (required or a.all) or have.get(name) in ("y", "m"):
            continue
        n += 1
        say("CONFIG_%s=%s    # %s%s" % (name, "y" if name in BOOL_OPTIONS or a.builtin else "m", why, "" if required else " (optional)"))
    if a.base and not n:
        say("# nothing to add: %s already satisfies every option" % os.path.basename(a.base))
    return 0


# ---------------------------------------------------------------- kernel add-ons
# Three loadable-module add-ons let GBOS run on a kernel/CPU it was not built for, without rebuilding the kernel. They were
# needed on a second machine (a Pixel Slate); see docs/UNSUPPORTED-HARDWARE.md. Each is detected from what the running kernel
# reports, so `check` can say which apply and `addons` can build exactly those.
KERNEL_DIR = os.path.join(ROOT, "kernel")
CPU_EMULATED = ("gfni", "vaes", "vpclmulqdq", "avx_vnni", "sha_ni")
LEGACY_NET = ["NETFILTER_XTABLES_LEGACY", "IP_NF_IPTABLES_LEGACY", "IP6_NF_IPTABLES_LEGACY", "IP_NF_FILTER", "IP_NF_NAT", "IP_NF_MANGLE",
              "IP_NF_RAW", "IP6_NF_FILTER", "IP6_NF_NAT", "IP6_NF_MANGLE", "IP6_NF_RAW"]


def module_loaded(name):
    return os.path.isdir("/sys/module/" + name)


def module_available(name):
    """True if a kernel module (or built-in) by this name exists for the RUNNING kernel: already loaded, or present in
    its module tree. No root needed. Lets a distro that ships a feature as modules satisfy a requirement whose CONFIG_*
    symbol it does not expose (e.g. Debian provides working legacy iptables with no CONFIG_NETFILTER_XTABLES_LEGACY)."""
    if module_loaded(name):
        return True
    modinfo = find_tool("modinfo")       # usually /usr/sbin, which is not on a normal user's PATH on Debian
    if not modinfo:
        return False
    try:
        r = subprocess.run([modinfo, "-F", "filename", name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return False
    return r.returncode == 0 and r.stdout.strip() != ""


# legacy-netfilter CONFIG option -> the kernel module that proves it is actually present
LEGACY_NET_MODULE = {"NETFILTER_XTABLES_LEGACY": "x_tables", "IP_NF_IPTABLES_LEGACY": "ip_tables", "IP6_NF_IPTABLES_LEGACY": "ip6_tables",
                     "IP_NF_FILTER": "iptable_filter", "IP_NF_NAT": "iptable_nat", "IP_NF_MANGLE": "iptable_mangle", "IP_NF_RAW": "iptable_raw",
                     "IP6_NF_FILTER": "ip6table_filter", "IP6_NF_NAT": "ip6table_nat", "IP6_NF_MANGLE": "ip6table_mangle", "IP6_NF_RAW": "ip6table_raw"}


def legacy_net_ok(name, opts):
    """Satisfied if the CONFIG is y/m, or the matching module simply exists on this kernel (Debian and other distros
    provide working legacy iptables without the CONFIG_NETFILTER_XTABLES_LEGACY symbol the config check keys on)."""
    if opts.get(name) in ("y", "m"):
        return True
    mod = LEGACY_NET_MODULE.get(name)
    return bool(mod) and module_available(mod)


def binderfs_available():
    """True if binderfs is registered now: the loaded binder module provides it whatever the kernel's CONFIG says. This
    is the ground truth for 'Waydroid's binder layer works here' (a binder DKMS module supplies binderfs with no
    CONFIG_ANDROID_BINDERFS in the running kernel's own config)."""
    try:
        with open("/proc/filesystems") as f:
            return any(line.rstrip().split("\t")[-1] in ("binder", "binderfs") for line in f)
    except OSError:
        return False


def lsm_list():
    try:
        with open("/sys/kernel/security/lsm") as f:
            return f.read().strip().split(",")
    except OSError:
        return None


def kallsyms_has(name):
    """True/False whether the running kernel has this symbol (names are visible without root; addresses are not). None = cannot tell."""
    try:
        with open("/proc/kallsyms") as f:
            for line in f:
                if line.rstrip().endswith(" " + name):
                    return True
        return False
    except OSError:
        return None


def addons_plan(opts):
    """[(key, script, why, prerequisites_problem)] for the add-ons this machine needs and does not have yet."""
    plan = []
    flags = cpu_flags()
    if flags is not None:
        miss = [f for f in CPU_EMULATED if f not in flags and not (f == "avx_vnni" and vnni_compat_applies(flags))]
        if miss and not module_loaded("gbos_vexemu"):
            prob = ""
            if opts is not None:
                if opts.get("MODULES") != "y":
                    prob = "the kernel has no module support"
                elif opts.get("PREEMPT_RCU") != "y":
                    prob = "the module needs CONFIG_PREEMPT_RCU (it sleeps on user page faults inside the trap handler)"
                elif opts.get("MODULE_SIG_FORCE") == "y":
                    prob = "the kernel only loads signed modules"
            plan.append(("vexemu", "gbos-vexemu.py", "this CPU lacks %s; Android's first process dies with SIGILL without emulation" % ", ".join(miss), prob))
    lsm = lsm_list()
    if lsm is not None and "apparmor" in lsm and "selinux" not in lsm and not module_loaded("gbos_secctx"):
        fixed = kallsyms_has("apparmor_cred_getsecid")
        if fixed is False:
            prob = ""
            if opts is not None and opts.get("KPROBES") != "y":
                prob = "the module needs CONFIG_KPROBES; apply kernel/patches/apparmor-cred-getsecid.patch and rebuild instead"
            plan.append(("secctx", "gbos-secctx.py", "AppArmor is the only security module and this kernel cannot give binder a caller security context; "
                         "Android's odsign then aborts in a loop and boot never gets past the boot animation", prob))
    if opts is not None:
        addon_dir = "/lib/modules/%s/updates/gbos-netfilter" % os.uname().release
        if not os.path.isdir(addon_dir) and any(not legacy_net_ok(n, opts) for n in LEGACY_NET):
            prob = "x_tables is built into this kernel, so only a rebuild works (kernel-fragment)" if opts.get("NETFILTER_XTABLES") == "y" else ""
            plan.append(("netfilter", "gbos-netfilter-legacy.py", "the legacy iptables tables Android's netd needs are missing from this kernel", prob))
    return plan


def _out(cmd):
    """stdout of a command, or None if it failed or does not exist. No root needed for anything this is used for."""
    exe = find_tool(cmd[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe] + cmd[1:], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def apt_has(pkg):
    out = _out(["apt-cache", "policy", pkg]) or ""
    m = re.search(r"Candidate:\s*(\S+)", out)
    return bool(m) and m.group(1) != "(none)"


def headers_packages(pm, release):
    """(packages, owner, note): the distro packages that provide the build files of kernel `release`, chosen from the
    package that owns that kernel. owner None = no package owns it (a self-built kernel: there is nothing to install,
    its own build tree is what the add-ons need). On Debian/Ubuntu the version-pinned package is for the kernel running
    now, and the flavour metapackage (linux-headers-amd64, linux-headers-generic ...) makes headers follow kernel updates."""
    if pm == "apt":
        owner = _out(["dpkg-query", "-S", "/boot/vmlinuz-" + release])
        if not owner:
            return [], None, ""
        pkgs, note = [], ""
        exact = "linux-headers-" + release
        if apt_has(exact):
            pkgs.append(exact)
        else:
            note = ("%s is no longer offered by your package sources (this kernel is older than the newest one): update, "
                    "reboot into the newest kernel, then run this again" % exact)
        metas = _out(["dpkg-query", "-W", "-f", "${Package} ${Status}\n", "linux-image-*"]) or ""
        for line in metas.splitlines():
            name = line.split()[0]
            if line.endswith("install ok installed") and not re.search(r"\d\.\d", name):
                hdr = name.replace("linux-image-", "linux-headers-", 1)
                if hdr not in pkgs and apt_has(hdr):
                    pkgs.append(hdr)
        return pkgs, owner.split(":")[0], note
    if pm in ("dnf", "zypper"):
        owner = _out(["rpm", "-qf", "--qf", "%{NAME}", "/lib/modules/%s/vmlinuz" % release])
        if not owner:
            return [], None, ""
        base = owner[:-5] if owner.endswith("-core") else owner           # kernel-core -> kernel, kernel-rt-core -> kernel-rt
        if pm == "dnf":
            return [base + "-devel-" + release], owner, ""
        return [base + "-devel"], owner, ""                               # openSUSE: kernel-default -> kernel-default-devel
    if pm == "pacman":
        owner = _out(["pacman", "-Qqo", "/usr/lib/modules/%s/vmlinuz" % release])
        if not owner:
            return [], None, ""
        return [owner + "-headers"], owner, ""                            # linux -> linux-headers, linux-lts -> linux-lts-headers
    return [], None, ""


def secure_boot_state():
    """True/False from the firmware's SecureBoot variable (readable without root), None if not an EFI boot / unknown."""
    try:
        with open("/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c", "rb") as f:
            data = f.read()
        return len(data) >= 5 and data[4] == 1
    except OSError:
        return None


def module_load_blocker(opts):
    """Why this kernel would refuse the (unsigned) add-on modules, or '' if it accepts them."""
    if opts is not None and opts.get("MODULES") != "y":
        return "this kernel has no loadable module support"
    if opts is not None and opts.get("MODULE_SIG_FORCE") == "y":
        return "this kernel only loads signed modules (CONFIG_MODULE_SIG_FORCE)"
    try:
        if open("/sys/module/module/parameters/sig_enforce").read().strip() == "Y":
            return "this kernel only loads signed modules (module.sig_enforce)"
    except OSError:
        pass
    try:
        lock = re.search(r"\[(\w+)\]", open("/sys/kernel/security/lockdown").read())
        if lock and lock.group(1) != "none":
            return ("kernel lockdown is on (%s)%s, which refuses unsigned modules" %
                    (lock.group(1), ", switched on by Secure Boot" if secure_boot_state() else ""))
    except OSError:
        pass
    return ""


def kernel_build_info(pm=None, release=None):
    """Everything the add-on step needs to know before building: where the running kernel's build files are, what to
    install if they are missing, and whether the kernel would load an unsigned module at all."""
    release = release or os.uname().release
    build = "/lib/modules/%s/build" % release
    tree = os.path.realpath(build) if os.path.exists(os.path.join(build, "Makefile")) else None
    have = lambda *f: tree is not None and all(os.path.exists(os.path.join(tree, x)) for x in f)
    pkgs, owner, note = headers_packages(pm, release)
    opts = kernel_options() if release == os.uname().release else None
    return {"release": release, "tree": tree,
            "tree_usable": have(".config", "Module.symvers", "include/generated/utsrelease.h"),
            "tree_full": have("net/netfilter/x_tables.c"),   # the netfilter add-on rebuilds x_tables from source
            "distro_kernel": owner is not None, "kernel_package": owner,
            "headers_packages": pkgs, "headers_note": note or None,
            "headers_install": PKG_INSTALL.get(pm, "sudo apt install") + " " + " ".join(pkgs) if pkgs else None,
            "secure_boot": secure_boot_state(), "load_blocker": module_load_blocker(opts) or None}


def cmd_addons(a):
    """Build the kernel add-on modules this machine needs (the build is unprivileged); print the root commands to install them."""
    opts = kernel_options()
    plan = addons_plan(opts)
    if a.json:
        info = kernel_build_info(package_manager())
        info["needed"] = [{"key": k, "script": "kernel/" + s, "why": w, "cannot_build": p or None} for k, s, w, p in plan]
        print(json.dumps(info, indent=2))
        return 0
    if not plan:
        say("nothing to add: this machine's CPU, security modules and netfilter tables need no GBOS kernel add-on "
            "(or they are already installed and loaded).")
        return 0
    say("add-ons this machine needs (%s):" % os.uname().release)
    for key, script, why, prob in plan:
        say("  %-10s %s" % (key, why))
        if prob:
            say("             CANNOT be built as a module here: %s" % prob)
    todo = [p for p in plan if not p[3]]
    info = kernel_build_info(package_manager())
    if info["load_blocker"]:
        say("")
        say("these add-ons are unsigned modules, and %s: they would not load. See kernel/README.md, \"Secure Boot\"." % info["load_blocker"])
    tree = a.tree or info["tree"]
    if not tree:
        say("")
        if info["headers_install"]:
            say("the build files of your running kernel are not installed. Install them (this also keeps them up to date with kernel updates):")
            say("    " + info["headers_install"])
        elif info["distro_kernel"]:
            say("the build files of your running kernel are not installed%s." % (": " + info["headers_note"] if info["headers_note"] else ""))
        else:
            say("no package owns this kernel (self-built?): pass --tree, the folder it was built in.")
    if not a.build:
        say("")
        say("to build them (no root needed; --tree defaults to /lib/modules/%s/build):" % info["release"])
        say("    gbos-install.py addons --out ~/gbos/addons --build")
        return 0
    if not tree or not a.out:
        die("--build needs --out, and --tree when /lib/modules/%s/build is missing" % info["release"])
    a.tree = tree
    out = os.path.abspath(a.out)
    if out.startswith(ROOT + os.sep):
        die("--out must be outside the repository")
    built = []
    for key, script, why, prob in todo:
        dest = os.path.join(out, key)
        cmd = [sys.executable, os.path.join(KERNEL_DIR, script), "build", "--tree", os.path.abspath(a.tree), "--out", dest]
        if a.allow_other:
            cmd.append("--allow-other")
        say("")
        say("== building %s" % key)
        r = subprocess.run(cmd)
        if r.returncode == 0:
            built.append((key, script, dest))
        else:
            say("   %s did not build (see the messages above)" % key)
    if built:
        say("")
        say("built and self-verified. Install them with root (each verifies again against the running kernel and refuses a mismatch):")
        for key, script, dest in built:
            say("    sudo %s install --out %s%s" % (os.path.join(KERNEL_DIR, script), dest,
                                                     "      # then REBOOT: x_tables is in use" if key == "netfilter" else ""))
        say("")
        say("then run `gbos-install.py check` again. Order does not matter, except that the netfilter add-on needs its reboot before Waydroid starts.")
    return 0 if len(built) == len(todo) and not [p for p in plan if p[3]] else 1


# ---------------------------------------------------------------- check: structured report + install hints
# Every line `check` prints is also recorded as an item, so `check --json` can feed a front-end (a future GUI) the same
# result the text shows. status: ok | warn | fail | info.
class Report:
    def __init__(self):
        self.items = []

    def add(self, section, name, status, detail="", **extra):
        it = {"section": section, "name": name, "status": status, "detail": detail}
        it.update({k: v for k, v in extra.items() if v is not None})
        self.items.append(it)


# Host tools, by logical name -> package per package manager. None = part of the base system there / nothing to install.
PKG = {
    "apt":    {"erofs": "erofs-utils", "unzip": "unzip", "patchelf": "patchelf", "e2fsprogs": "e2fsprogs", "make": "make", "gcc": "gcc",
               "jdk": "default-jdk-headless", "adb": "adb", "venv": "python3-venv", "curl": "curl", "xz": "xz-utils"},
    "dnf":    {"erofs": "erofs-utils", "unzip": "unzip", "patchelf": "patchelf", "e2fsprogs": "e2fsprogs", "make": "make", "gcc": "gcc",
               "jdk": "java-21-openjdk-devel", "adb": "android-tools", "venv": None, "curl": "curl", "xz": "xz"},
    "pacman": {"erofs": "erofs-utils", "unzip": "unzip", "patchelf": "patchelf", "e2fsprogs": "e2fsprogs", "make": "make", "gcc": "gcc",
               "jdk": "jdk-openjdk", "adb": "android-tools", "venv": None, "curl": "curl", "xz": "xz"},
    "zypper": {"erofs": "erofs-utils", "unzip": "unzip", "patchelf": "patchelf", "e2fsprogs": "e2fsprogs", "make": "make", "gcc": "gcc",
               "jdk": "java-21-openjdk-devel", "adb": "android-tools", "venv": None, "curl": "curl", "xz": "xz"},
}
PKG["nix"] = {"erofs": "erofs-utils", "unzip": "unzip", "patchelf": "patchelf", "e2fsprogs": "e2fsprogs", "make": "gnumake", "gcc": "gcc",
              "jdk": "jdk21_headless", "adb": "android-tools", "venv": None, "curl": "curl", "xz": "xz"}
# On NixOS nothing is installed system-wide for this: the repository's flake provides every tool (`nix develop`), so the
# "install command" is a nix invocation, and PKG_INSTALL["nix"] is the prefix `nix shell` takes (see install_command()).
PKG_INSTALL = {"apt": "sudo apt install", "dnf": "sudo dnf install", "pacman": "sudo pacman -S --needed", "zypper": "sudo zypper install",
               "nix": "nix shell"}
# nixpkgs attribute for each PHONEHUB_LIBS probe (the Debian package column is the human text on apt systems).
NIX_LIBS = {"gi:Gtk:4.0": "gtk4", "gi:Adw:1": "libadwaita", "gi:Gst:1.0": "gst_all_1.gstreamer",
            "gst:gtk4paintablesink": "gst_all_1.gst-plugins-rs", "gst:h264parse": "gst_all_1.gst-plugins-bad",
            "gst:avdec_h264": "gst_all_1.gst-libav", "gst:videoconvert": "gst_all_1.gst-plugins-base",
            "cmd:openssl": "openssl", "cmd:notify-send": "libnotify", "cmd:zenity": "zenity",
            "xdgdata:gvfs/mounts/dav.mount": "gvfs", "py:qrcode": "python3Packages.qrcode"}


def install_command(pm, pkgs):
    """The one line shown to the user for installing `pkgs` (Debian-style names, or nixpkgs attributes when pm == "nix")."""
    if pm == "nix":
        flake = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return ("nix develop %s    # the flake's dev shell provides everything below; or: nix shell %s"
                % (flake, " ".join("nixpkgs#" + p for p in pkgs)))
    return "%s %s" % (PKG_INSTALL.get(pm, "sudo apt install"), " ".join(pkgs))

# (command, logical package, needed for). "build" = needed to build/install GBOS at all; "phonehub" = only the Phone Hub part.
HOST_TOOLS = [("fsck.erofs", "erofs", "build"), ("dump.erofs", "erofs", "build"), ("unzip", "unzip", "build"),
              ("patchelf", "patchelf", "build"), ("debugfs", "e2fsprogs", "build"), ("e2fsck", "e2fsprogs", "build"),
              ("resize2fs", "e2fsprogs", "build"), ("make", "make", "build"), ("gcc", "gcc", "build"),
              ("javac", "jdk", "build"), ("keytool", "jdk", "build"),
              ("adb", "adb", "phonehub"), ("curl", "curl", "phonehub"), ("xz", "xz", "phonehub")]


# What the Phone Hub's own windows and services need beyond commands on PATH: (name, Debian package, probe).
# The probes run under host_python() (/usr/bin/python3 where it exists), the interpreter the services use.
PHONEHUB_LIBS = [
    ("GTK 4 for Python", "python3-gi gir1.2-gtk-4.0", "gi:Gtk:4.0"),
    ("libadwaita", "gir1.2-adw-1", "gi:Adw:1"),
    ("GStreamer for Python", "gir1.2-gstreamer-1.0", "gi:Gst:1.0"),
    ("video: GTK 4 sink", "gstreamer1.0-gtk4", "gst:gtk4paintablesink"),
    ("video: H.264 parser", "gstreamer1.0-plugins-bad", "gst:h264parse"),
    ("video: H.264 decoder", "gstreamer1.0-libav", "gst:avdec_h264"),
    ("video: base elements", "gstreamer1.0-plugins-base", "gst:videoconvert"),
    ("openssl (phone files)", "openssl", "cmd:openssl"),
    ("notify-send (notices)", "libnotify-bin", "cmd:notify-send"),
    ("zenity (reply box)", "zenity", "cmd:zenity"),
    ("WebDAV in Files", "gvfs-backends", "xdgdata:gvfs/mounts/dav.mount"),
    ("QR code (phone pairing)", "python3-qrcode", "py:qrcode"),
]
_GI_PROBE = """
import sys
def ok(p):
    kind, _, rest = p.partition(":")
    try:
        import gi
        if kind == "gi":
            name, ver = rest.split(":")
            gi.require_version(name, ver)
            import importlib
            importlib.import_module("gi.repository." + name)
        else:
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst
            Gst.init(None)
            return Gst.ElementFactory.find(rest) is not None
        return True
    except Exception:
        return False
for p in sys.argv[1:]:
    print(p, int(ok(p)))
"""


def host_python():
    """The interpreter the Phone Hub services run under. Debian-family systems: /usr/bin/python3. Elsewhere (NixOS has no
    /usr/bin) the python3 on PATH, so the dev shell's Python (with PyGObject and friends) is the one probed. GBOS_PYTHON overrides."""
    return os.environ.get("GBOS_PYTHON") or ("/usr/bin/python3" if os.path.exists("/usr/bin/python3") else (shutil.which("python3") or sys.executable))


def xdg_data_file(rel):
    """Path of `rel` under the first XDG data dir that has it (NixOS puts gvfs under /run/current-system/sw/share, not /usr/share), or None."""
    dirs = [d for d in os.environ.get("XDG_DATA_DIRS", "").split(":") if d] + ["/usr/local/share", "/usr/share",
                                                                             "/run/current-system/sw/share"]
    for d in dirs:
        f = os.path.join(d, rel)
        if os.path.exists(f):
            return f
    return None


def phonehub_libs():
    """[(name, debian_package, present)] for PHONEHUB_LIBS; present is None if it could not be probed."""
    probes = [p for _n, _p, p in PHONEHUB_LIBS if p.startswith(("gi:", "gst:"))]
    found = {}
    out = _out([host_python(), "-c", _GI_PROBE] + probes)
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) == 2:
            found[parts[0]] = parts[1] == "1"
    res = []
    nix = package_manager() == "nix"
    for name, pkg, probe in PHONEHUB_LIBS:
        if nix:
            pkg = NIX_LIBS.get(probe, pkg)
        kind, _, rest = probe.partition(":")
        if kind == "cmd":
            ok = find_tool(rest) is not None
        elif kind == "file":
            ok = os.path.exists(rest)
        elif kind == "xdgdata":
            ok = xdg_data_file(rest) is not None
        elif kind == "py":
            r = _out([host_python(), "-c", "import %s; print('yes')" % rest])
            ok = (r or "").strip() == "yes"
        else:
            ok = found.get(probe)
        res.append((name, pkg, ok))
    return res


def package_manager():
    for pm, exe in (("apt", "apt-get"), ("dnf", "dnf"), ("pacman", "pacman"), ("zypper", "zypper")):
        if find_tool(exe):
            return pm
    if os.path.exists("/etc/NIXOS") or find_tool("nix"):
        return "nix"
    return None


def pkg_name(pm, logical):
    """The package that provides `logical` here; falls back to the Debian name when the package manager is unknown."""
    return PKG.get(pm or "apt", PKG["apt"]).get(logical, logical)


def has_venv():
    """python3 -m venv works only with ensurepip (Debian/Ubuntu split it into python3-venv). host/install-host.sh needs it."""
    import importlib.util
    return importlib.util.find_spec("venv") is not None and importlib.util.find_spec("ensurepip") is not None


def session_type():
    """(type, how it was found). Under sudo the user's session variables are usually gone, so this can be unknown."""
    t = os.environ.get("XDG_SESSION_TYPE")
    if t:
        return t, "XDG_SESSION_TYPE"
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland", "WAYLAND_DISPLAY"
    if os.environ.get("DISPLAY"):
        return "x11", "DISPLAY"
    return None, ""


def cmd_check(a):
    global _QUIET
    if a.json:
        _QUIET = True
    if getattr(a, "gnome", False):
        return check_gnome(a)
    rep = Report()
    bad = 0
    pm = package_manager()
    missing_pkgs = {}           # package -> "build" | "phonehub"

    say("machine:")
    import platform
    arch = platform.machine()
    if arch in ("x86_64", "AMD64"):
        say("  cpu architecture   %s  ok" % arch)
        rep.add("machine", "cpu architecture", "ok", arch)
    else:
        say("  cpu architecture   %s  FAIL: the Googlebook image is x86-64 Android and cannot run on this CPU" % arch)
        rep.add("machine", "cpu architecture", "fail", "%s: the Googlebook image is x86-64 Android and cannot run on this CPU" % arch)
        bad += 1
    flags = cpu_flags()
    if flags is None:
        say("  cpu features       unknown (cannot read /proc/cpuinfo)")
        rep.add("machine", "cpu features", "warn", "unknown (cannot read /proc/cpuinfo)")
    else:
        missing = [(f, why) for f, why in CPU_NEED if f not in flags]
        via_patch = [m for m in missing if m[0] == "avx_vnni" and vnni_compat_applies(flags)]
        missing = [m for m in missing if m not in via_patch]
        if via_patch:
            mods = vnni_compat_modules_missing()
            if mods:
                say("  avx_vnni           missing, but this CPU has AVX512_VNNI: the build can rewrite those instructions (installer/vnni_compat.py)")
                say("                     FAIL: python module(s) %s missing (Debian/Ubuntu: sudo apt install python3-capstone python3-pyelftools; NixOS: nix develop)"
                    % ", ".join(mods))
                rep.add("machine", "avx_vnni (compat patch)", "fail", "python module(s) missing: " + ", ".join(mods))
                bad += 1
            else:
                say("  avx_vnni           missing, handled: this CPU has AVX512_VNNI, so the image build rewrites those instructions (installer/vnni_compat.py)")
                rep.add("machine", "avx_vnni (compat patch)", "ok", "no AVX-VNNI; AVX512_VNNI+VL present, instructions are rewritten at build time")
        if not missing:
            say("  cpu features       ok (%s)" % " ".join(f for f, _ in CPU_NEED[:5]))
            rep.add("machine", "cpu features", "ok", " ".join(f for f, _ in CPU_NEED[:5]))
        elif os.path.isdir("/sys/module/gbos_vexemu"):
            say("  cpu features       emulated: this CPU lacks %s; the gbos_vexemu module is loaded (slow, see kernel/README.md)"
                % ", ".join(f for f, _ in missing))
            rep.add("machine", "cpu features", "warn", "emulated by gbos_vexemu (slow)", missing=[f for f, _ in missing])
        else:
            level = "WARNING (--ignore-cpu)" if a.ignore_cpu else "FAIL"
            say("  cpu features       %s: this CPU lacks %s" % (level, ", ".join(f for f, _ in missing)))
            say("                     The Googlebook image is built for a recent CPU and uses these instructions in its first")
            say("                     boot processes; without them Android dies within a second (SIGILL) and nothing is visible.")
            say("                     Intel 12th gen (Alder Lake) or newer is what it has been run on. See docs/HARDWARE.md.")
            say("                     Otherwise the instructions can be emulated by a loadable module, no kernel rebuild:")
            say("                     kernel/gbos-vexemu.py (slow; QEMU-tested, see kernel/README.md).")
            rep.add("machine", "cpu features", "warn" if a.ignore_cpu else "fail",
                    "this CPU lacks instructions the image uses in its first boot processes (SIGILL)",
                    missing=[f for f, _ in missing], fix="kernel/gbos-vexemu.py (CPU emulation module, slow); see docs/HARDWARE.md")
            if not a.ignore_cpu:
                bad += 1
    try:
        with open("/proc/meminfo") as f:
            kb = int(next(l for l in f if l.startswith("MemTotal:")).split()[1])
        gib = kb / 2**20
        if gib >= 7:
            say("  memory             %.1f GiB  ok (developed on 7.6)" % gib)
            rep.add("machine", "memory", "ok", "%.1f GiB" % gib)
        else:
            say("  memory             %.1f GiB  WARNING: developed on 7.6 GiB, which was already tight; Android's memory "
                "killer will be aggressive and Phone Hub may be unusable" % gib)
            rep.add("machine", "memory", "warn", "%.1f GiB: developed on 7.6 GiB, which was already tight" % gib)
    except (OSError, StopIteration, ValueError):
        say("  memory             unknown")
        rep.add("machine", "memory", "warn", "unknown")
    kvm = os.path.exists("/dev/kvm")
    say("  /dev/kvm           %s" % ("present" if kvm else "absent (only the Linux Terminal VM needs it)"))
    rep.add("machine", "/dev/kvm", "ok" if kvm else "info", "present" if kvm else "absent (only the Linux Terminal VM needs it)")
    st, how = session_type()
    if st == "wayland":
        say("  session            wayland  ok")
        rep.add("machine", "session", "ok", "wayland (%s)" % how)
    elif st:
        say("  session            %s  WARNING: Waydroid draws into a Wayland window; log in to a Wayland session to run it" % st)
        rep.add("machine", "session", "warn", "%s: Waydroid needs a Wayland session" % st)
    else:
        say("  session            unknown (no session variables; normal under sudo or ssh). Waydroid needs a Wayland session.")
        rep.add("machine", "session", "info", "unknown (no session variables; normal under sudo or ssh)")

    say("tools:")
    for t, logical, use in HOST_TOOLS:
        p = find_tool(t)
        pkg = pkg_name(pm, logical)
        if p:
            say("  %-10s %s" % (t, p))
            rep.add("tools", t, "ok", p)
            continue
        hint = "%s, needed for the Phone Hub part" % pkg if use == "phonehub" else pkg
        say("  %-10s MISSING  (package: %s)" % (t, hint))
        rep.add("tools", t, "warn" if use == "phonehub" else "fail", "missing", package=pkg, needed_for=use)
        missing_pkgs.setdefault(pkg, use)
        if use == "build":
            bad += 1
    # python3-venv: host/install-host.sh builds the Phone Hub's Python environment with it (and then installs frida etc. itself)
    if has_venv():
        say("  %-10s ok" % "venv")
        rep.add("tools", "python3 venv", "ok", sys.executable)
    else:
        vp = pkg_name(pm, "venv") or "python3-venv"
        say("  %-10s MISSING  (package: %s, needed for the Phone Hub part)" % ("venv", vp))
        rep.add("tools", "python3 venv", "warn", "missing: python3 -m venv cannot create environments", package=vp, needed_for="phonehub")
        missing_pkgs.setdefault(vp, "phonehub")
    say("phone windows and services (only needed for the Phone Hub part):")
    for name, deb, ok in phonehub_libs():
        if ok:
            say("  %-24s ok" % name)
            rep.add("tools", name, "ok", "present")
            continue
        state = "MISSING" if ok is False else "unknown"
        say("  %-24s %s  (%s: %s)" % (name, state, "nixpkgs attribute" if pm == "nix" else "Debian/Ubuntu package", deb))
        rep.add("tools", name, "warn", state.lower(), package=deb, needed_for="phonehub")
        # package names are only known for apt and nix; elsewhere they are reported, not put in the install command
        if ok is False and pm in ("apt", None):
            for one in deb.split():
                missing_pkgs.setdefault(one, "phonehub")
        elif ok is False and pm == "nix":
            missing_pkgs.setdefault(deb, "phonehub")
    # Waydroid is a prerequisite: installing the package is not enough, it has to be set up and working, so it is never
    # part of the install command below.
    wp = find_tool("waydroid")
    if wp:
        say("  %-10s %s" % ("waydroid", wp))
        rep.add("tools", "waydroid", "ok", wp)
    else:
        say("  %-10s MISSING  (prerequisite: install and set up Waydroid first, https://docs.waydro.id)" % "waydroid")
        rep.add("tools", "waydroid", "fail", "missing: a working Waydroid is a prerequisite", fix="https://docs.waydro.id")
        bad += 1

    for d, gib in [(a.downloads, NEED_DOWNLOAD_GIB), (a.work, NEED_WORK_GIB)]:
        if d:
            probe = d
            while probe and not os.path.exists(probe):
                probe = os.path.dirname(probe)
            free = shutil.disk_usage(probe or "/").free / 2**30
            ok = free >= gib
            say("disk: %s has %.0f GiB free (need about %d)%s" % (d, free, gib, "" if ok else "  TOO LITTLE"))
            rep.add("disk", d, "ok" if ok else "fail", "%.0f GiB free (need about %d)" % (free, gib), free_gib=round(free, 1), need_gib=gib)
            bad += 0 if ok else 1
    for d in (a.downloads, a.work):
        if d:
            probe = d
            while probe and not os.path.exists(probe):
                probe = os.path.dirname(probe)
            r = subprocess.run(["findmnt", "-no", "FSTYPE", "-T", probe or "/"], stdout=subprocess.PIPE, text=True)
            if r.stdout.strip() in ("tmpfs", "ramfs"):
                say("  %s is on %s, i.e. RAM. Pick a directory on disk." % (d, r.stdout.strip()))
                rep.add("disk", d, "fail", "on %s, i.e. RAM. Pick a directory on disk." % r.stdout.strip())
                bad += 1

    say("kernel %s:" % os.uname().release)
    opts = kernel_options()
    if opts is None:
        say("  cannot read /proc/config.gz or /boot/config-*; cannot verify (install the kernel config or load the 'configs' module)")
        rep.add("kernel", "config", "warn", "cannot read /proc/config.gz or /boot/config-*; cannot verify")
    else:
        # A legacy iptables table can come from the GBOS module add-on, or simply exist as a distro module even when the
        # CONFIG_* symbol is absent (Debian), or from the config.
        addon_dir = "/lib/modules/%s/updates/gbos-netfilter" % os.uname().release
        satisfied = set()
        for name, required, why in KERNEL:
            v = opts.get(name)
            ok = v in ("y", "m")
            if not ok and name == "ANDROID_BINDERFS" and binderfs_available():
                v, ok = "runtime", True      # a binder DKMS module provides binderfs without the config symbol
            if not ok and name in LEGACY_NET_MODULE:
                mod = LEGACY_NET_MODULE[name]
                if os.path.isfile(os.path.join(addon_dir, mod + ".ko")):
                    v, ok, why = "add-on", True, why + " (from the module add-on)"
                elif module_available(mod):
                    v, ok, why = "module", True, why + " (module present on this kernel)"
            if ok:
                satisfied.add(name)
            tag = "ok" if ok else ("MISSING" if required else "missing (optional)")
            say("  %-18s %-3s %s  %s" % (name, v or "-", tag, why))
            rep.add("kernel", name, "ok" if ok else ("fail" if required else "info"), why, value=v, required=required)
            if required and not ok:
                bad += 1
        say("  note: options set to 'm' need their module to load (modprobe binder_linux, mac80211_hwsim, uinput ...).")
        binder_ok = opts.get("ANDROID_BINDER_IPC") in ("y", "m")
        binderfs_ok = opts.get("ANDROID_BINDERFS") in ("y", "m") or binderfs_available()
        if not (binder_ok and binderfs_ok):
            say("")
            say("  binder / binderfs is what WAYDROID ITSELF needs, and is NOT something GBOS installs. If Waydroid already")
            say("  runs on this machine you are set. If not, get Waydroid working first (a kernel with CONFIG_ANDROID_BINDERFS,")
            say("  or the binder DKMS module a Waydroid-on-Debian/Ubuntu setup normally adds); GBOS only swaps the Googlebook")
            say("  Android image onto a Waydroid that already works.")
            rep.add("kernel", "binder", "fail", "binder/binderfs is Waydroid's own prerequisite, not installed by GBOS: get Waydroid working first",
                    fix="https://docs.waydro.id")
        legacy = [n for n, req, _ in KERNEL if req and ("IPTABLES_LEGACY" in n or n.startswith(("IP_NF_", "IP6_NF_")) or n == "NETFILTER_XTABLES_LEGACY")
                  and n not in satisfied]
        if legacy:
            say("")
            say("  The legacy iptables tables Android's netd needs are missing from this kernel (%d options). Either:" % len(legacy))
            say("    a) rebuild the kernel:  gbos-install.py kernel-fragment --base <your .config>   (prints exactly what to add), or")
            say("    b) keep your kernel and add them as modules:  kernel/gbos-netfilter-legacy.py build --tree <the tree it was built in>")
            say("       (see kernel/README.md; works when x_tables is a module and you still have the build tree)")
    say("")
    say("kernel add-ons (loadable modules; no kernel rebuild):")
    plan = addons_plan(opts)
    lsm = lsm_list()
    say("  security modules   %s" % (",".join(lsm) if lsm else "unknown"))
    rep.add("addons", "security modules", "info", ",".join(lsm) if lsm else "unknown")
    if lsm is not None and "apparmor" in lsm and "selinux" not in lsm:
        if module_loaded("gbos_secctx"):
            say("  binder context     ok: AppArmor-only kernel, gbos_secctx module loaded")
            rep.add("addons", "binder context", "ok", "AppArmor-only kernel, gbos_secctx module loaded")
        elif kallsyms_has("apparmor_cred_getsecid"):
            say("  binder context     ok: this kernel has the AppArmor cred_getsecid fix")
            rep.add("addons", "binder context", "ok", "this kernel has the AppArmor cred_getsecid fix")
        else:
            say("  binder context     WARNING: AppArmor is the only security module and the kernel lacks the cred_getsecid fix,")
            say("                     so binder cannot attach a caller security context: Android 17's odsign aborts in a loop and the")
            say("                     boot stops at the boot animation. Fix: kernel/gbos-secctx.py (module) or kernel/patches/")
            say("                     apparmor-cred-getsecid.patch (kernel rebuild). See docs/FIX-CATALOG.md entry 23.")
            rep.add("addons", "binder context", "warn", "AppArmor-only kernel without the cred_getsecid fix: boot stops at the boot animation",
                    fix="kernel/gbos-secctx.py")
    elif lsm is not None:
        say("  binder context     ok: SELinux is active, which provides it")
        rep.add("addons", "binder context", "ok", "SELinux is active, which provides it")
    if plan:
        say("  needed here:       %s" % ", ".join(p[0] for p in plan))
        say("                     build them in one go:  gbos-install.py addons --tree <your kernel's build tree> --out ~/gbos/addons --build")
    elif opts is not None:
        say("  needed here:       none (or already installed)")
    for key, script, why, prob in plan:
        rep.add("addons", key, "warn", why, script="kernel/" + script, cannot_build=prob or None)
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", "")) if os.environ.get("SUDO_USER") else os.path.expanduser("~")
    wd = os.path.join(home, ".local/share/waydroid/data")
    if os.path.isdir(wd):
        say("  waydroid data      %s exists: gbos-image.sh will MOVE it aside (data.before-gbos-<time>, not deleted); the new Android must start on clean"
            % wd)
        say("                     data, or it keeps the old Android's user layout and shows only a bare wallpaper (docs/FIX-CATALOG.md entry 25).")
        rep.add("waydroid", "existing data", "info", "%s exists: gbos-image.sh moves it aside (not deleted)" % wd, path=wd)
    say("")
    say("optional hybrid-GPU mode (Intel desktop + NVIDIA Vulkan): not part of the normal install; to see whether this")
    say("machine could use it, run  gpu/gbos-gpu detect")

    # One command for every missing package. Printed, never run: installing system packages is left to you.
    build_pkgs = sorted(p for p, u in missing_pkgs.items() if u == "build")
    ph_pkgs = sorted(p for p, u in missing_pkgs.items() if u == "phonehub")
    install = None
    if missing_pkgs:
        install = install_command(pm, build_pkgs + ph_pkgs)
        say("")
        say("install the missing packages%s:" % ("" if pm else " (package manager not recognised; these are the Debian/Ubuntu names)"))
        say("    " + install)
        if build_pkgs and ph_pkgs:
            say("    (%s only needed for the Phone Hub part)" % ", ".join(ph_pkgs))
    say("")
    say("RESULT: %s" % ("ready" if not bad else "%d problem(s) above" % bad))
    if a.json:
        _QUIET = False
        out = {"schema": 1, "result": "ready" if not bad else "problems", "problems": bad,
               "kernel": os.uname().release, "package_manager": pm,
               "missing_packages": {"build": build_pkgs, "phonehub": ph_pkgs}, "install_command": install,
               "addons_needed": [{"key": k, "script": "kernel/" + s, "why": w, "cannot_build": p or None} for k, s, w, p in plan],
               "kernel_build": kernel_build_info(pm) if plan else None,
               "checks": rep.items}
        print(json.dumps(out, indent=2))
    return 1 if bad else 0


def check_gnome(a):
    """`check --gnome`: what a GNOME Integration install needs. No Waydroid, kernel add-ons or CPU instruction sets:
    Android runs only on the phone."""
    global _QUIET
    rep = Report()
    bad = 0
    pm = package_manager()
    missing_pkgs = {}
    say("GNOME Integration (the phone link without GBOS):")
    desk = os.environ.get("XDG_CURRENT_DESKTOP", "")
    if "GNOME" in desk.upper():
        say("  %-24s ok (%s)" % ("desktop", desk))
        rep.add("machine", "desktop", "ok", desk)
    else:
        say("  %-24s %s: the top-bar extension is GNOME only; phone windows and notifications still work"
            % ("desktop", desk or "unknown"))
        rep.add("machine", "desktop", "warn", "%s: the top-bar extension needs GNOME" % (desk or "unknown"))
    say("tools:")
    for t, logical, use in [("javac", "jdk", "build"), ("keytool", "jdk", "build"), ("java", "jdk", "build"),
                            ("adb", "adb", "build"), ("curl", "curl", "build")]:
        p = find_tool(t)
        pkg = pkg_name(pm, logical)
        if p:
            say("  %-24s %s" % (t, p))
            rep.add("tools", t, "ok", p)
            continue
        say("  %-24s MISSING  (package: %s)" % (t, pkg))
        rep.add("tools", t, "fail", "missing", package=pkg, needed_for="gnome")
        missing_pkgs.setdefault(pkg, "gnome")
        bad += 1
    say("phone windows and services:")
    for name, deb, ok in phonehub_libs():
        if ok:
            say("  %-24s ok" % name)
            rep.add("tools", name, "ok", "present")
            continue
        state = "MISSING" if ok is False else "unknown"
        say("  %-24s %s  (%s: %s)" % (name, state, "nixpkgs attribute" if pm == "nix" else "Debian/Ubuntu package", deb))
        rep.add("tools", name, "fail" if ok is False else "warn", state.lower(), package=deb, needed_for="gnome")
        if ok is False:
            bad += 1
            if pm in ("apt", None):
                for one in deb.split():
                    missing_pkgs.setdefault(one, "gnome")
            elif pm == "nix":
                missing_pkgs.setdefault(deb, "gnome")
    nm = find_tool("nmcli")
    say("  %-24s %s" % ("NetworkManager", "ok" if nm else "absent (the trusted-networks firewall needs it; optional)"))
    rep.add("tools", "NetworkManager", "ok" if nm else "info", "present" if nm else "absent: firewall option unavailable")
    install = None
    if missing_pkgs:
        install = install_command(pm, sorted(missing_pkgs))
        say("")
        say("install the missing packages:")
        say("    " + install)
    say("")
    say("RESULT: %s" % ("ready" if not bad else "%d problem(s) above" % bad))
    if a.json:
        _QUIET = False
        print(json.dumps({"schema": 1, "mode": "gnome", "kernel": os.uname().release, "result": "ready" if not bad else "problems", "problems": bad,
                          "package_manager": pm, "missing_packages": {"build": [], "phonehub": sorted(missing_pkgs)},
                          "install_command": install, "addons_needed": [], "kernel_build": None,
                          "checks": rep.items}, indent=2))
    return 1 if bad else 0


# ---------------------------------------------------------------- fetch
def download(entry, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, entry["file"])
    if verified(dest, entry):
        say("have   %-34s ok" % entry["file"])
        return dest
    part = dest + ".part"
    for attempt in range(1, 9):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > entry["size"]:
            os.unlink(part)
            have = 0
        if have < entry["size"]:
            req = urllib.request.Request(entry["url"], headers={"User-Agent": "gbos-installer"})
            if have:
                req.add_header("Range", "bytes=%d-" % have)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    if have and r.status != 206:
                        have = 0                              # server ignored Range: start over
                    mode = "ab" if have else "wb"
                    t0, b0 = time.time(), have
                    with open(part, mode) as f:
                        while True:
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            f.write(chunk)
                            have += len(chunk)
                            if time.time() - t0 > 1:
                                rate = (have - b0) / (time.time() - t0) / 2**20
                                sys.stderr.write("\r  %-34s %5.1f%% of %.2f GiB  %.1f MiB/s " % (
                                    entry["file"], 100.0 * have / entry["size"], entry["size"] / 2**30, rate))
                                sys.stderr.flush()
                                t0, b0 = time.time(), have
                    sys.stderr.write("\r" + " " * 78 + "\r")
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                wait = min(60, 2 ** attempt)
                say("  %s: %s; retry %d/8 in %ds" % (entry["file"], e, attempt, wait))
                time.sleep(wait)
                continue
        if os.path.getsize(part) == entry["size"]:
            break
    if not os.path.exists(part) or os.path.getsize(part) != entry["size"]:
        die("%s: download incomplete; run fetch again to resume" % entry["file"])
    got = sha256_file(part, entry["file"])
    if got != entry["sha"]:
        os.unlink(part)
        die("%s: sha256 %s does not match the pinned %s. The file was deleted; the source may have changed." %
            (entry["file"], got, entry["sha"]))
    os.replace(part, dest)
    verified(dest, entry)                                     # writes the sidecar
    say("fetched %-34s ok" % entry["file"])
    return dest


def cmd_fetch(a):
    lock = parse_lock()
    if getattr(a, "gnome", False):
        names = list(GNOME_TOOLS)
    else:
        names = CORE + TOOLS + (NVIDIA if a.with_nvidia else []) + (["android_ndk_r27c"] if a.with_ndk else [])
    for n in names:
        if n not in lock:
            die("sources.lock has no entry %r" % n)
        if lock[n]["sha"] == "TODO":
            die("sources.lock entry %r has no pinned hash yet" % n)
    for n in names:
        if trimmed(a.downloads, lock[n]):
            if not getattr(a, "restore_trimmed", False):
                say("skip   %-34s (removed by Free up space after it was extracted)" % lock[n]["file"])
                continue
            os.unlink(os.path.join(a.downloads, lock[n]["file"] + ".trimmed"))
        download(lock[n], a.downloads)
    say("all inputs present and verified")
    return 0


# ---------------------------------------------------------------- prepare
# Downloads that "Free up space" may delete once Prepare has extracted them: input -> (the stage that extracts it,
# its outputs in the work folder). Updates re-run Prepare, which then skips these stages; the extracted copies stay.
TRIMMABLE = {
    "googlebook_recovery": ("recovery", ["system_a.img", "system_ext_a.img", "product_a.img"]),
    "waydroid_atv_system": ("atv-system", ["atv16/system.img"]),
    "waydroid_atv_vendor": ("atv-vendor", ["vendor.img"]),
    "chromium_webview": ("webview", ["wv_test/chrome-android-desktop/apks/SystemWebView.apk"]),
}
INSTALLED_SYSTEM_IMG = "/etc/waydroid-extra/images/system.img"


def trimmed(downloads, entry):
    """True if Free up space deleted this download after it was extracted, and the pin has not changed since."""
    try:
        with open(os.path.join(downloads, entry["file"] + ".trimmed")) as f:
            return json.load(f).get("sha256") == entry["sha"]
    except (OSError, ValueError):
        return False


def need_file(path, entry, downloads):
    """Before a stage reads a download: one that Free up space removed is needed again (its extracted copy is gone)."""
    if not os.path.isfile(path):
        die("%s was removed by Free up space after it was extracted, and it is needed again (the extracted copy is "
            "missing). Run the Download step, or: gbos-install.py fetch --downloads %s --restore-trimmed"
            % (entry["file"], downloads))
    return path


def have_file(downloads, lock, name):
    e = lock[name]
    p = os.path.join(downloads, e["file"])
    if not verified(p, e) and trimmed(downloads, e):
        return p                    # gone on purpose; need_file() stops a stage that would read it
    if not verified(p, e):
        die("%s is missing or does not match sources.lock; run: gbos-install.py fetch --downloads %s" % (e["file"], downloads))
    return p


class Stamps:
    """Marks finished stages so a re-run resumes instead of redoing hours of extraction."""

    def __init__(self, work):
        self.dir = os.path.join(work, ".gbos-stamps")
        os.makedirs(self.dir, exist_ok=True)

    def done(self, stage, key, outputs):
        try:
            with open(os.path.join(self.dir, stage)) as f:
                return f.read() == key and all(os.path.exists(o) for o in outputs)
        except OSError:
            return False

    def mark(self, stage, key):
        with open(os.path.join(self.dir, stage), "w") as f:
            f.write(key)


def unzip_member(zpath, member, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    with zipfile.ZipFile(zpath) as z, z.open(member) as src, open(tmp, "wb") as out:
        shutil.copyfileobj(src, out, 8 << 20)
    os.replace(tmp, dest)


def cat_erofs(image, path, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as out:
        r = subprocess.run(["dump.erofs", "--cat", "--path=" + path, image], stdout=out, stderr=subprocess.PIPE)
    if r.returncode != 0 or os.path.getsize(dest) == 0:
        die("could not read %s from %s: %s" % (path, image, r.stderr.decode(errors="replace").strip()))


def copy_tree(src, dst):
    """Copy files of SRC into DST (dirs merged), never following links out of the tree."""
    for dp, dns, fns in os.walk(src):
        rel = os.path.relpath(dp, src)
        out = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(out, exist_ok=True)
        for fn in fns:
            shutil.copy2(os.path.join(dp, fn), os.path.join(out, fn))


NATIVE_NDK = ["input-bridge", "vpd-stub"]
NATIVE_NDK_OPT = {"libgb-sf-waydroid.so": "multi-window shim unavailable", "libgb-hwc-waydroid.so": "multi-window shim unavailable",
                  "libnative_bridge_vdso.so": "ARM apps will crash"}      # name: what is lost without it
NATIVE_HOST = {"unlock-signin": "unlock-signin", "eval-js": "eval-js",
               "gb-dhcpd": "fakeap/gb-dhcpd", "gb-portrelay": "portrelay/gb-portrelay",
               "gb-zygote-stub": "gb-zygote-stub"}


PREBUILT_LOCK = os.path.join(ROOT, "prebuilt.sha256")


def load_prebuilt_lock():
    """{name: {sha, size, note}} from prebuilt.sha256 (written by tools/make-release.sh), or {} if absent."""
    out = {}
    try:
        with open(PREBUILT_LOCK) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    sha, size, name, *note = line.split(None, 3)
                    out[name] = {"sha": sha, "size": int(size), "note": note[0] if note else ""}
    except OSError:
        pass
    return out


def check_prebuilt(path, name, pre, strict):
    """Compare a binary with the checksum the repository publishes for it."""
    if name not in pre:
        if strict:
            die("prebuilt.sha256 has no entry for %s; refusing an unverified binary" % name)
        return
    got = sha256_file(path)
    if got == pre[name]["sha"]:
        say("ok     %-18s matches the published checksum" % name)
    elif strict:
        die("%s (%s) does not match prebuilt.sha256 (%s). Rebuild it with --ndk, or fetch the release asset again." % (
            path, got[:16], pre[name]["sha"][:16]))
    else:
        say("note   %-18s differs from the published asset (%s vs %s): a different NDK, or a different source?" % (
            name, got[:12], pre[name]["sha"][:12]))


def cmd_fetch_prebuilt(a):
    """Download the prebuilt Android binaries from a release and verify them against prebuilt.sha256."""
    pre = load_prebuilt_lock()
    if not pre:
        die("prebuilt.sha256 is missing or empty; this checkout does not name any release assets")
    base = a.url.rstrip("/")
    for name, e in pre.items():
        if name == "vulkan.hybrid64.so" and not a.with_gpu_shim:
            continue
        download(dict(file=name, url=base + "/" + name, size=e["size"], sha=e["sha"]), a.dest)
    say("prebuilt binaries verified in %s" % a.dest)
    say("use them with:  gbos-install.py prepare --downloads D --work W --prebuilt %s" % a.dest)
    return 0


def stage_native(a, W):
    out = os.path.join(W, ".native")
    pre = load_prebuilt_lock()
    if a.ndk == "auto":
        zpath = have_file(os.path.abspath(a.downloads), parse_lock(), "android_ndk_r27c")
        tc = os.path.join(W, ".toolchain")
        a.ndk = os.path.join(tc, "android-ndk-r27c")
        if not os.path.isdir(a.ndk):
            say("unpack the NDK")
            os.makedirs(tc, exist_ok=True)
            run(["unzip", "-q", zpath, "-d", tc])
    if not shutil.which("make") or not shutil.which("gcc"):
        die("make and gcc are needed to build the native helpers")
    if a.prebuilt:
        # Only the Android binaries need the NDK; the host helpers are plain C and build with gcc.
        staged_ndk = list(NATIVE_NDK)
        for n in NATIVE_NDK:
            p = os.path.join(a.prebuilt, n)
            if not os.path.isfile(p):
                die("--prebuilt %s lacks %s" % (a.prebuilt, n))
            check_prebuilt(p, n, pre, strict=True)
        for n in NATIVE_NDK_OPT:
            p = os.path.join(a.prebuilt, n)
            if os.path.isfile(p):
                check_prebuilt(p, n, pre, strict=True)
                staged_ndk.append(n)
            else:
                say("note   %-18s not in prebuilt dir: skipped (%s)" % (n, NATIVE_NDK_OPT[n]))
        run(["make", "-C", os.path.join(ROOT, "native"), "OUT=" + out, "host"])
        ndk_src = a.prebuilt
    elif a.ndk:
        run(["make", "-C", os.path.join(ROOT, "native"), "OUT=" + out, "NDK=" + a.ndk, "all"])
        ndk_src = out
        staged_ndk = NATIVE_NDK + list(NATIVE_NDK_OPT)
        for n in staged_ndk:
            check_prebuilt(os.path.join(out, n), n, pre, strict=False)
    else:
        die("input-bridge and vpd-stub run on Android and need either the NDK (--ndk DIR|auto) or the prebuilt "
            "release assets (--prebuilt DIR, from `gbos-install.py fetch-prebuilt`).")
    for n in staged_ndk:
        dst = os.path.join(W, n)
        shutil.copy2(os.path.join(ndk_src, n), dst)
        os.chmod(dst, 0o644 if n.endswith(".so") else 0o755)
    for n, rel in NATIVE_HOST.items():
        os.makedirs(os.path.dirname(os.path.join(W, rel)), exist_ok=True)
        dst = os.path.join(W, rel)
        shutil.copy2(os.path.join(out, n), dst)
        os.chmod(dst, 0o755)


# App build order matters: svc_stub_apk creates the signing key that the others sign with.
APPS = ["svc_stub_apk", "audioctl_app", "bthal_app", "ethcfg_app", "fakewifi_app", "lan_wifi_overlay", "gbshared_app",
        "dbexec_app", "userrestrict_app", "wallset_app", "waydroid_platform", "continuity_bridge", "gb_helpers"]
APPS_PHONE_HUB = ["gbcast_app", "gbhub_widget", "touch_injector"]
# GNOME Integration: svc_stub_apk first, only for the signing key and signer it makes (its own APK is not used)
GNOME_APPS = ["svc_stub_apk", "gbcast_app", "touch_injector"]
APK_OUT = {"svc_stub_apk": "serviceability-stub.apk", "audioctl_app": "audioctl.apk", "bthal_app": "bthal.apk",
           "ethcfg_app": "ethcfg.apk", "fakewifi_app": "fakewifi.apk", "lan_wifi_overlay": "lan-wifi-overlay.apk",
           "gbshared_app": "gbshared.apk",
           "dbexec_app": "dbexec.apk", "userrestrict_app": "userrestrict.apk", "wallset_app": "wallset.apk",
           "waydroid_platform": "waydroid-platform.jar", "continuity_bridge": "gb-continuity.jar",
           "gb_helpers": "gb-helpers.jar"}


# Apps whose build also compiles other apps' sources (see their build.sh).
APP_SOURCE_DEPS = {"gb_helpers": ["waydroid_platform", "continuity_bridge", "ethcfg_app"]}


def newest_source(W, app):
    """mtime of the newest source file of APP (and of the apps its build compiles), ignoring build output."""
    newest = 0.0
    for d in [app] + APP_SOURCE_DEPS.get(app, []):
        for dp, dns, fns in os.walk(os.path.join(W, d)):
            dns[:] = [x for x in dns if x != "build"]
            for fn in fns:
                newest = max(newest, os.path.getmtime(os.path.join(dp, fn)))
    return newest


def stage_smali(W, D, lock):
    """The two jars the services.jar patch needs, put in the work folder's tool directory; returns that directory.
    Needed before the patched files are derived, which is earlier than the apps' toolchain is laid out."""
    tools = os.path.join(W, "svc_analysis", "tools")
    os.makedirs(tools, exist_ok=True)
    for name, jar_name in (("tool_smali", "smali-2.5.2.jar"), ("tool_baksmali", "baksmali-2.5.2.jar")):
        dst = os.path.join(tools, jar_name)
        if not os.path.exists(dst):
            shutil.copyfile(have_file(D, lock, name), dst)
    return tools


def stage_apps(a, W, D, lock, st, apps=None, framework_res_from=None):
    """Lay out the toolchain where the apps' build.sh expect it and build + sign the system apps.
    apps: the list to build (default: the GBOS set, plus Phone Hub's with --phone-hub). framework_res_from: a file to
    link the apps' resources against instead of the user's own image's framework-res.apk."""
    if not shutil.which("javac") or not shutil.which("keytool"):
        die("a JDK (javac, keytool) is needed to build the apps: install default-jdk-headless")
    tools = os.path.join(W, "svc_analysis", "tools")
    sp = os.path.join(W, "storprobe")
    os.makedirs(tools, exist_ok=True)
    os.makedirs(sp, exist_ok=True)
    jar = lambda n: have_file(D, lock, n)
    # aapt2 is inside its Maven jar
    aapt2 = os.path.join(tools, "aapt2")
    if not os.path.exists(aapt2):
        with zipfile.ZipFile(jar("tool_aapt2")) as z, z.open("aapt2") as src, open(aapt2, "wb") as out:
            shutil.copyfileobj(src, out)
        os.chmod(aapt2, 0o755)
    for name, dst in [("tool_apksig", os.path.join(tools, "apksig-8.13.2.jar")),
                      ("tool_r8", os.path.join(sp, "r8-8.5.35.jar")),
                      ("tool_android_all", os.path.join(sp, "android-all-16-robolectric-13921718.jar"))]:
        if not os.path.exists(dst):
            shutil.copyfile(jar(name), dst)
    # framework-res.apk comes from the user's own image, not from a download
    fr = os.path.join(tools, "framework-res.apk")
    # Which one the apps were linked against: a GNOME Integration work folder later used for full GBOS must relink
    # against the image's own resources, so a change of source rebuilds every app.
    fr_src = os.path.join(tools, "framework-res.source")
    want = "android-all" if framework_res_from else "image"
    try:
        had = open(fr_src).read().strip()
    except OSError:
        had = "image" if os.path.exists(fr) else ""
    relink = os.path.exists(fr) and had != want
    if relink:
        say("framework resources change (%s -> %s): rebuilding the apps" % (had, want))
        os.unlink(fr)
    if not os.path.exists(fr):
        if framework_res_from:
            shutil.copyfile(framework_res_from, fr)
        else:
            cat_erofs(os.path.join(W, "system_a.img"), "/system/framework/framework-res.apk", fr)
        with open(fr_src, "w") as f:
            f.write(want + "\n")
    todo = apps if apps is not None else list(APPS) + (APPS_PHONE_HUB if getattr(a, "phone_hub", False) else [])
    for app in todo:
        d = os.path.join(W, app)
        out = APK_OUT.get(app)
        built = os.path.join(d, "build", out) if out else None
        # Skip only a build that is newer than its sources (an update brings newer sources: rebuild those apps).
        if not relink and built and os.path.exists(built) and os.path.getmtime(built) >= newest_source(W, app):
            say("skip   %s (built, up to date)" % app)
            continue
        say("build  %s" % app)
        run(["bash", "build.sh"], cwd=d, quiet=True)
        if out and not os.path.exists(os.path.join(d, "build", out)):
            die("%s did not produce build/%s" % (app, out))
    key = os.path.join(W, "svc_stub_apk", "stub.p12")
    say("signing key: %s  (keep it: apps you rebuild later must be signed with the same key)" % key)


def cmd_prepare(a):
    if getattr(a, "gnome", False):
        return prepare_gnome(a)
    for t in ("fsck.erofs", "dump.erofs", "unzip", "patchelf"):
        if not find_tool(t):
            die("%s not found; run: gbos-install.py check" % t)
    if not find_tool("debugfs"):
        die("debugfs (e2fsprogs) not found; run: gbos-install.py check")
    lock = parse_lock()
    W = os.path.abspath(a.work)
    D = os.path.abspath(a.downloads)
    os.makedirs(W, exist_ok=True)
    st = Stamps(W)

    rec = have_file(D, lock, "googlebook_recovery")
    atv_sys = have_file(D, lock, "waydroid_atv_system")
    atv_ven = have_file(D, lock, "waydroid_atv_vendor")
    wv = have_file(D, lock, "chromium_webview")
    say("inputs verified")

    # 1) the Googlebook partitions
    parts = ["system_a", "system_ext_a", "product_a"]
    outs = [os.path.join(W, p + ".img") for p in parts]
    key = lock["googlebook_recovery"]["sha"]
    if st.done("recovery", key, outs):
        say("skip   recovery partitions (already extracted)")
    else:
        say("extract recovery partitions (one pass over the 19 GB disk image; several minutes)")
        need_file(rec, lock["googlebook_recovery"], D)
        run([sys.executable, os.path.join(HERE, "extract_recovery.py"), rec, "--extract"] + parts + ["--out", W])
        st.mark("recovery", key)
    import gbos_update
    with open(os.path.join(W, "gbos-base.id"), "w") as f:      # which images this folder builds, and its patches fit
        f.write(gbos_update.base_id(key, lock["waydroid_atv_vendor"]["sha"]) + "\n")

    # 2) the Android 16 donor, Lineage vendor image and the upstream WebView
    atv16 = os.path.join(W, "atv16", "system.img")
    key = lock["waydroid_atv_system"]["sha"]
    if st.done("atv-system", key, [atv16]):
        say("skip   ATV system.img")
    else:
        say("unpack ATV Android 16 system.img")
        unzip_member(need_file(atv_sys, lock["waydroid_atv_system"], D), "system.img", atv16)
        st.mark("atv-system", key)
    ven = os.path.join(W, "vendor.img")
    key = lock["waydroid_atv_vendor"]["sha"]
    if st.done("atv-vendor", key, [ven]):
        say("skip   vendor.img")
    else:
        say("unpack Lineage vendor.img")
        unzip_member(need_file(atv_ven, lock["waydroid_atv_vendor"], D), "vendor.img", ven)
        st.mark("atv-vendor", key)
    wvapk = os.path.join(W, "wv_test", "chrome-android-desktop", "apks", "SystemWebView.apk")
    key = lock["chromium_webview"]["sha"]
    if st.done("webview", key, [wvapk]):
        say("skip   SystemWebView.apk")
    else:
        say("unpack SystemWebView.apk")
        unzip_member(need_file(wv, lock["chromium_webview"], D), "chrome-android-desktop/apks/SystemWebView.apk", wvapk)
        st.mark("webview", key)

    # 3) recipe, app sources and native helpers into the flat work folder the scripts expect
    say("copy recipe and app sources")
    copy_tree(os.path.join(ROOT, "recipe"), W)
    shutil.copy2(os.path.join(ROOT, "installer", "vnni_compat.py"), os.path.join(W, "vnni_compat.py"))   # used by build-system-img.sh
    shutil.copy2(os.path.join(ROOT, "host", "phonehub", "set-main-user.py"), os.path.join(W, "set-main-user.py"))   # used by gb-first-user.sh
    copy_tree(os.path.join(ROOT, "android"), W)
    copy_tree(os.path.join(ROOT, "assets", "lock_prompt"), os.path.join(W, "assets", "lock_prompt"))
    stage_native(a, W)
    for tool in ("gbos-backup.py", "gbos-doctor.py"):          # next to gbos-image.sh, so the destructive step can use them
        shutil.copy2(os.path.join(HERE, tool), os.path.join(W, tool))
        os.chmod(os.path.join(W, tool), 0o755)

    # 4) patched libraries and binaries derived from the user's own system_a
    if not shutil.which("java"):
        die("java is needed to patch services.jar: install default-jdk-headless")
    tools = stage_smali(W, D, lock)
    run([sys.executable, os.path.join(HERE, "derive_patched.py"), "--system-a", os.path.join(W, "system_a.img"),
         "--out", W, "--recipe", os.path.join(ROOT, "recipe"), "--tools", tools])
    # gbos-overlay.sh applies its own in-line patch on top of libselinux-gb.so (see recipe/PATCHES.md)
    shutil.copyfile(os.path.join(W, "libselinux-gb.so"), os.path.join(W, "libselinux.orig.so"))

    # 5) the Waydroid task HAL, taken from the same ATV image
    dt = os.path.join(W, "donor-task")
    for img_path, name in [("/system/bin/hw/vendor.waydroid.task@1.0-service", "vendor.waydroid.task@1.0-service"),
                           ("/system/etc/init/vendor.waydroid.task@1.0-service.rc", "vendor.waydroid.task@1.0-service.rc"),
                           ("/system/system_ext/lib64/vendor.waydroid.task@1.0.so", "vendor.waydroid.task@1.0.so"),
                           ("/system/system_ext/lib64/vendor.waydroid.display@1.0.so", "vendor.waydroid.display@1.0.so")]:
        cat_erofs(atv16, img_path, os.path.join(dt, name))
    run([sys.executable, os.path.join(ROOT, "recipe", "patch-waydroid-task.py"),
         os.path.join(dt, "vendor.waydroid.task@1.0-service")])

    # 6) the library closure of the donor binaries
    if os.path.isdir(os.path.join(W, "donor-a16", "lib")) and st.done("donor", "1", [os.path.join(W, "donor-a16")]):
        say("skip   donor-a16")
    else:
        say("build donor-a16 (extracts the ATV image; a few GB on disk)")
        run(["bash", "prep-donor.sh"], cwd=W)
        st.mark("donor", "1")

    # 7) the system apps
    stage_apps(a, W, D, lock, st)

    say("")
    say("work folder ready: %s" % W)
    import gbos_update
    if gbos_update.base_image_differs():
        say("GBOS is installed here from an older base image. To move it to this one and keep your data:")
        say("    cd %s && sudo ./gbos-image.sh upgrade" % W)
    elif os.path.exists("/etc/waydroid-extra/images/system.img"):
        say("GBOS is already installed here, from this base image. To apply what changed:")
        say("    stop GBOS, then  cd %s && sudo ./gbos-overlay.sh" % W)
    else:
        say("next, from that folder:")
        say("    sudo ./gbos-image.sh install")
        say("    sudo ./gbos-overlay.sh")
        say("then the host services:")
        say("    host/install-host.sh phonehub --work %s" % W)
        say("    sudo host/install-host.sh system lan wifi firewall")
    return 0


def prepare_gnome(a):
    """`prepare --gnome`: build only GBOS Cast (the phone app) and the phone helper, for a GNOME Integration install.
    Needs no Googlebook image: the apps' resources link against the framework resources inside the pinned
    android-all jar (also used to compile them). The signing key is made here, in the work folder; keep it."""
    lock = parse_lock()
    W = os.path.abspath(a.work)
    D = os.path.abspath(a.downloads)
    os.makedirs(W, exist_ok=True)
    st = Stamps(W)
    for n in GNOME_TOOLS:
        have_file(D, lock, n)
    say("inputs verified")
    for app in GNOME_APPS:
        copy_tree(os.path.join(ROOT, "android", app), os.path.join(W, app))
    copy_tree(os.path.join(ROOT, "assets", "lock_prompt"), os.path.join(W, "assets", "lock_prompt"))
    stage_apps(a, W, D, lock, st, apps=GNOME_APPS, framework_res_from=have_file(D, lock, "tool_android_all"))
    say("")
    say("work folder ready: %s" % W)
    say("next:  host/install-host.sh integration --work %s" % W)
    say("       host/install-host.sh gnome-extension")
    say("       sudo host/install-host.sh system firewall      (optional, recommended)")
    say("then set up the phone:  host/phonehub/gb-phone-setup.sh --connect IP:PORT --work %s" % W)
    return 0


# ---------------------------------------------------------------- optional: hybrid GPU stage directory
# sha256 of the patched waydroid-init that results from patch-waydroid-init-vulkan.py on the pinned vendor image
WAYDROID_INIT_PATCHED_SHA256 = "5aeda6b29fe44eaebde001a32b1e2a05aa56011dc24fb8fcd9e4ce6bb96c5efe"


def cmd_gpu_prepare(a):
    """Assemble the directory `gbos-gpu enable --stage-dir` installs from. Entirely optional: nothing else needs it."""
    for t in ("zstd", "tar", "debugfs"):
        if not find_tool(t):
            die("%s not found (needed to unpack the optional GPU module's inputs)" % t)
    lock = parse_lock()
    W = os.path.abspath(a.work)
    D = os.path.abspath(a.downloads)
    vendor = os.path.join(W, "vendor.img")
    if not os.path.isfile(vendor):
        die("%s is missing: run `gbos-install.py prepare` first (it unpacks the vendor image)" % vendor)
    host_tar = have_file(D, lock, "waydroid_nvidia_host")
    guest_tar = have_file(D, lock, "waydroid_nvidia_guest")
    stage = os.path.join(W, "gpu-stage")
    work = os.path.join(W, ".gpu-extract")
    for sub in ("host", "guest/lib64", "guest/lib", "guest/vendor/bin", work):
        os.makedirs(os.path.join(stage, sub) if not sub.startswith(W) else sub, exist_ok=True)

    def untar(tarball, dest):
        os.makedirs(dest, exist_ok=True)
        with open(tarball, "rb") as src:                 # via stdin: zstd refuses to open symlinks itself
            p1 = subprocess.Popen(["zstd", "-dc"], stdin=src, stdout=subprocess.PIPE)
            r = subprocess.run(["tar", "-xf", "-", "-C", dest], stdin=p1.stdout)
            p1.stdout.close()
            if p1.wait() != 0 or r.returncode != 0:
                die("could not unpack %s" % tarball)

    hx, gx = os.path.join(work, "host"), os.path.join(work, "guest")
    untar(host_tar, hx)
    untar(guest_tar, gx)
    for n in ("virgl_test_server", "virgl_render_server", "libvirglrenderer.so.1"):
        shutil.copyfile(os.path.join(hx, n), os.path.join(stage, "host", n))
    # the upstream Venus guest driver; the shim (built below) takes the name vulkan.virtio.so and loads this one
    shutil.copyfile(os.path.join(gx, "vendor/lib64/hw/vulkan.virtio.so"), os.path.join(stage, "guest/lib64/vulkan.pastel.so"))
    shutil.copyfile(os.path.join(gx, "vendor/lib/hw/vulkan.virtio.so"), os.path.join(stage, "guest/lib/vulkan.virtio.so"))

    # the routing shim: our own code. A prebuilt (the tested binary, a release asset) or built from source with the NDK.
    shim = os.path.join(stage, "guest/lib64/vulkan.virtio.so")
    if a.prebuilt_shim:
        check_prebuilt(a.prebuilt_shim, "vulkan.hybrid64.so", load_prebuilt_lock(), strict=True)
        shutil.copyfile(a.prebuilt_shim, shim)
    else:
        if not a.ndk:
            die("the Vulkan shim needs either --prebuilt-shim FILE (release asset) or --ndk DIR|auto to build it")
        if a.ndk == "auto":
            a.downloads = D
            tc = os.path.join(W, ".toolchain", "android-ndk-r27c")
            if not os.path.isdir(tc):
                zpath = have_file(D, lock, "android_ndk_r27c")
                os.makedirs(os.path.dirname(tc), exist_ok=True)
                run(["unzip", "-q", zpath, "-d", os.path.dirname(tc)])
            a.ndk = tc
        out = os.path.join(W, ".native")
        run(["make", "-C", os.path.join(ROOT, "native"), "OUT=" + out, "NDK=" + a.ndk, "gpu-shim"])
        shutil.copyfile(os.path.join(out, "vulkan.hybrid64.so"), shim)

    # waydroid-init: from the user's own vendor image, with the one-byte property rename
    stock = os.path.join(work, "waydroid-init.stock")
    r = subprocess.run([find_tool("debugfs"), "-R", "dump /bin/waydroid-init " + stock, vendor],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if not os.path.isfile(stock) or os.path.getsize(stock) == 0:
        die("could not read /bin/waydroid-init from %s" % vendor)
    patched = os.path.join(stage, "guest/vendor/bin/waydroid-init")
    run([sys.executable, os.path.join(ROOT, "gpu", "patch-waydroid-init-vulkan.py"), stock, patched])
    got = sha256_file(patched)
    if got != WAYDROID_INIT_PATCHED_SHA256:
        die("patched waydroid-init is %s, expected %s: this vendor image is not the supported build" % (got, WAYDROID_INIT_PATCHED_SHA256))

    shutil.copyfile(os.path.join(ROOT, "gpu", "run-venus-daemon.sh"), os.path.join(stage, "run-venus-daemon.sh"))
    shutil.copyfile(os.path.join(ROOT, "gpu", "units", "gbos-venus.service"), os.path.join(stage, "gbos-venus.service"))
    shutil.rmtree(work)
    say("")
    say("GPU stage directory ready: %s" % stage)
    say("check this machine:  %s detect" % os.path.join(ROOT, "gpu", "gbos-gpu"))
    say("then, only if it says 'supported':  sudo %s enable --stage-dir %s --user $USER" % (os.path.join(ROOT, "gpu", "gbos-gpu"), stage))
    return 0


# ---------------------------------------------------------------- free up space
def trim_candidates(D, W):
    """(items, skipped): what Free up space would delete, and what it leaves with the reason."""
    lock = parse_lock()
    st = Stamps(W) if os.path.isdir(W) else None
    items, skipped = [], []
    for name, (stage, outs) in TRIMMABLE.items():
        if name not in lock:
            continue
        e = lock[name]
        p = os.path.join(D, e["file"])
        if not os.path.lexists(p):
            continue                                    # never downloaded here, or already freed
        if st is None or not st.done(stage, e["sha"], [os.path.join(W, o) for o in outs]):
            skipped.append({"path": p, "why": "not extracted yet (Prepare has not used it)"})
        elif os.path.islink(p):
            skipped.append({"path": p, "why": "a link to %s, which is not in the downloads folder: delete that "
                                              "file yourself if you want its space" % os.path.realpath(p)})
        else:
            items.append({"path": p, "bytes": os.path.getsize(p), "name": name, "what": e["file"]})
    img = os.path.join(W, "system.img")
    if os.path.isfile(img):
        if os.path.isfile(INSTALLED_SYSTEM_IMG) and os.path.getsize(INSTALLED_SYSTEM_IMG) == os.path.getsize(img):
            items.append({"path": img, "bytes": os.path.getsize(img), "name": None,
                          "what": "the built system.img (Waydroid has its own copy; Build and reset builds it again)"})
        else:
            skipped.append({"path": img, "why": "not installed in Waydroid yet (run Build and reset first)"})
    return items, skipped


def cmd_trim(a):
    D, W = os.path.abspath(a.downloads), os.path.abspath(a.work)
    items, skipped = trim_candidates(D, W)
    total = sum(i["bytes"] for i in items)
    if a.json:
        print(json.dumps({"items": items, "skipped": skipped, "bytes": total}))
        if a.dry_run:
            return 0
    elif a.dry_run or not items:
        for i in items:
            say("would delete %-60s %6.1f GB" % (i["path"], i["bytes"] / 2**30))
        for s_ in skipped:
            say("keeps        %s: %s" % (s_["path"], s_["why"]))
        say("frees %.1f GB" % (total / 2**30) if items else "nothing to free")
        return 0
    lock = parse_lock()
    for i in items:
        if i["name"]:
            e = lock[i["name"]]
            with open(i["path"] + ".trimmed", "w") as f:
                json.dump({"sha256": e["sha"], "size": e["size"], "file": e["file"],
                           "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, f)
            for side in (i["path"] + ".verified",):
                if os.path.exists(side):
                    os.unlink(side)
        os.unlink(i["path"])
        if not a.json:
            say("deleted %s (%.1f GB)" % (i["path"], i["bytes"] / 2**30))
    if not a.json:
        say("freed %.1f GB. Updates keep working: they use the extracted copies in %s." % (total / 2**30, W))
    return 0


# ---------------------------------------------------------------- main
def main():
    if len(sys.argv) > 1 and sys.argv[1] == "update":       # its own small command set: see installer/gbos_update.py
        sys.path.insert(0, HERE)
        import gbos_update
        return gbos_update.main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "uninstall":    # see installer/gbos_uninstall.py
        sys.path.insert(0, HERE)
        import gbos_uninstall
        return gbos_uninstall.main(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("update", help="update an installed GBOS from a newer copy of this repository "
                                  "(update [status|pull|plan|apply|record]; see installer/gbos_update.py)")
    sub.add_parser("uninstall", help="remove GBOS in stages: 1 back to the phone link, 2 also the phone link, 3 also "
                                     "the downloads and builds (uninstall [status|plan|run] ...; see "
                                     "installer/gbos_uninstall.py)")
    c = sub.add_parser("check", help="preflight")
    c.add_argument("--downloads")
    c.add_argument("--gnome", action="store_true", help="GNOME Integration: only the phone link, without GBOS (see host/install-host.sh integration)")
    c.add_argument("--work")
    c.add_argument("--ignore-cpu", action="store_true", help="only warn about missing CPU instruction sets (you are emulating them)")
    c.add_argument("--json", action="store_true", help="print the result as JSON (for scripts and front-ends) instead of text")
    f = sub.add_parser("fetch", help="download and verify the pinned inputs")
    f.add_argument("--downloads", required=True)
    f.add_argument("--gnome", action="store_true", help="GNOME Integration: only the phone link, without GBOS (see host/install-host.sh integration)")
    f.add_argument("--with-nvidia", action="store_true", help="also fetch the inputs of the OPTIONAL hybrid-GPU module (host + guest archives)")
    f.add_argument("--with-ndk", action="store_true", help="also fetch the Android NDK (to build the native helpers; see prepare --ndk auto)")
    f.add_argument("--restore-trimmed", action="store_true", help="download again what Free up space deleted")
    t = sub.add_parser("trim", help="free up space: delete the downloads Prepare has extracted, and the built "
                                    "system.img once Waydroid has its own copy (updates keep working)")
    t.add_argument("--downloads", required=True)
    t.add_argument("--work", required=True)
    t.add_argument("--dry-run", action="store_true", help="only list what it would delete")
    t.add_argument("--json", action="store_true")
    p = sub.add_parser("prepare", help="extract, patch and assemble the build folder")
    p.add_argument("--downloads", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--gnome", action="store_true", help="GNOME Integration: only the phone link, without GBOS (see host/install-host.sh integration)")
    p.add_argument("--phone-hub", action="store_true", help="also build the Phone Hub apps")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--prebuilt", help="directory with the prebuilt Android binaries (input-bridge, vpd-stub, multi-window shims) from `fetch-prebuilt`")
    g.add_argument("--ndk", help="Android NDK r27c directory, or 'auto' to unpack the one fetched with --with-ndk")
    ad = sub.add_parser("addons", help="build the kernel add-on modules this machine needs (CPU emulation, binder security context, legacy iptables)")
    ad.add_argument("--tree", help="the tree (or linux-headers) the RUNNING kernel was built from (default: /lib/modules/RELEASE/build)")
    ad.add_argument("--out", help="where to put the builds (outside the repository)")
    ad.add_argument("--build", action="store_true", help="build them (default: only say which are needed)")
    ad.add_argument("--allow-other", action="store_true", help="build for a kernel that is not the one running here")
    ad.add_argument("--json", action="store_true", help="print what is needed, where the build files are, what to install, and whether modules would load (for the GUI)")
    kf = sub.add_parser("kernel-fragment", help="print the kernel config options GBOS needs, for building your own kernel")
    kf.add_argument("--all", action="store_true", help="include the optional ones (ipvlan, virtual Bluetooth, ...)")
    kf.add_argument("--base", help="your current .config: print only the options it is missing")
    kf.add_argument("--builtin", action="store_true", help="build everything in (=y) instead of as modules")
    fp = sub.add_parser("fetch-prebuilt", help="download the prebuilt Android binaries of a release and verify them")
    fp.add_argument("--url", required=True, help="release download URL, e.g. https://github.com/OWNER/REPO/releases/download/vX")
    fp.add_argument("--dest", required=True)
    fp.add_argument("--with-gpu-shim", action="store_true", help="also fetch the optional hybrid-GPU Vulkan shim")
    gp = sub.add_parser("gpu-prepare", help="OPTIONAL: assemble the hybrid-GPU module's install directory")
    gp.add_argument("--downloads", required=True)
    gp.add_argument("--work", required=True)
    gp.add_argument("--prebuilt-shim", help="the prebuilt Vulkan shim (release asset)")
    gp.add_argument("--ndk", help="NDK r27c directory or 'auto', to build the shim from source")
    a = ap.parse_args()
    for d in ("downloads", "work"):
        if getattr(a, d, None) and os.path.abspath(getattr(a, d)).startswith(ROOT + os.sep):
            die("--%s must be outside the repository" % d)
    return {"check": cmd_check, "fetch": cmd_fetch, "prepare": cmd_prepare, "trim": cmd_trim, "gpu-prepare": cmd_gpu_prepare, "fetch-prebuilt": cmd_fetch_prebuilt,
            "kernel-fragment": cmd_kernel_fragment, "addons": cmd_addons}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
