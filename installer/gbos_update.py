"""Updating an installed GBOS from a newer checkout of this repository.

    gbos-install.py update                 fetch, pull and apply (asks for sudo for the root parts)
    gbos-install.py update status [--json] what is new upstream and what updating would run, without changing anything
    gbos-install.py update pull            git pull --ff-only (as you, never root)
    gbos-install.py update plan [--json]   the steps for what changed since the last install or update
    gbos-install.py update apply           run those steps, then record this version as installed
    gbos-install.py update record          record this version as installed (the installer does this after Host services)
    gbos-install.py update phone [--app-changed]   bring GBOS Cast and the phone helper up to this PC's build, if older
    gbos-install.py update upgrade-info   (JSON) whether GBOS has a new base image to move to, or an upgrade to finish or decide on
    gbos-install.py update upgrade-steps  (JSON) the steps of that move, for the installer to run
    gbos-install.py update health [--wait N]   (JSON) whether GBOS is up, on the network, on real Bluetooth, linked to the phone

The work happens in the same steps a fresh install runs, so an update is a re-run of only the steps the changed files
feed: Prepare rebuilds what changed (it skips what is up to date), Host services reinstalls the scripts and restarts the
services, the GNOME extension is copied again, the root services are reinstalled, and on a full GBOS install the
overlay is baked again. When the phone app (GBOS Cast) or the phone helper changed, the phone step installs them
over Wireless debugging, but only if the phone really has an older copy; with Wireless debugging off it asks for it
(the GUI offers Try again) instead of failing the update, and a skipped phone update stays pending for the next one.
Build and reset is never run by itself (it moves Android's data aside): it is listed as a thing to do by hand.

A new base image (sources.lock pins another Googlebook build than the installed system image is from) is not part of an
Update either. Update brings the installer and the host services, and the installer's Update page then offers the move as
its own step: download, Prepare, `gbos-image.sh upgrade`, a health check, and Keep it or Go back.

The installed version is kept in ~/.config/gbos/installed.json. An install from before the updater has no record: its
first update runs every step that applies to the install type.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONF_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "gbos")
INSTALLER_CFG = os.path.join(CONF_DIR, "installer.json")       # the installer GUI's choices (work folder, mode, ...)
INSTALLED = os.path.join(CONF_DIR, "installed.json")
PHONE_APP_SHA = os.path.join(CONF_DIR, "phone-app.sha256")     # the GBOS Cast build last installed on the phone
PHONE_PENDING = os.path.join(CONF_DIR, "phone-pending")         # a phone update that could not reach the phone yet
NEED_PHONE = 5                                                  # `update phone`: Wireless debugging is off
EXT_UUID = "gbos-phonehub@thewraith420"
APP_ID = "io.github.thewraith420.GbosInstaller"                 # the installer's app id and launcher name
SYSTEM_UNITS = {"lan": "gb-lan.service", "wifi": "gb-wifi-host.service", "bt": "gb-bt-bridge.service",
                "share": "gb-share.service", "firewall": "gb-firewall.service"}


def say(msg=""):
    print(msg, flush=True)


def git(*args, check=True):
    r = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def is_git():
    return os.path.isdir(os.path.join(ROOT, ".git"))


def config():
    """The installer's saved choices, with the same defaults as the GUI."""
    home = os.path.expanduser("~")
    cfg = {"downloads": os.path.join(home, "gbos", "dl"), "work": os.path.join(home, "gbos", "work"),
           "source": "prebuilt", "phone_hub": True, "bluetooth": False, "gnome_extension": True, "firewall": True,
           "shared_folder": True,
           "mode": None}
    try:
        with open(INSTALLER_CFG) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    if cfg.get("mode") not in ("full", "gnome"):
        cfg["mode"] = "gnome" if integration_env() else "full"
    return cfg


def save_mode(mode):
    """Set the install type in the installer's settings (the uninstaller's stage 1 turns full into gnome)."""
    try:
        with open(INSTALLER_CFG) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg["mode"] = mode
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = INSTALLER_CFG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, INSTALLER_CFG)


def integration_env():
    env = os.path.join(CONF_DIR, "gbos.env")
    try:
        with open(env) as f:
            return any(l.strip() == "GB_INTEGRATION_ONLY=1" for l in f)
    except OSError:
        return False


def installed_commit():
    try:
        with open(INSTALLED) as f:
            return json.load(f).get("commit")
    except (OSError, ValueError):
        return None


def record(commit=None):
    commit = commit or git("rev-parse", "HEAD")
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = INSTALLED + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"commit": commit, "version": version(), "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, f, indent=2)
        f.write("\n")
    os.replace(tmp, INSTALLED)
    return commit


def version():
    try:
        with open(os.path.join(ROOT, "VERSION")) as f:
            return f.read().strip()
    except OSError:
        return "unknown"


def release_url():
    """Where the prebuilt binaries of this version are: the GitHub release of the repository this was cloned from."""
    try:
        url = git("remote", "get-url", "origin")
    except RuntimeError:
        return None
    m = re.match(r"(?:https://github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?$", url)
    return "https://github.com/%s/releases/download/v%s" % (m.group(1), version()) if m else None


def changed_files(base, head):
    """Files changed between base and head, or None when base is unknown (every step then applies)."""
    if not base:
        return None
    if subprocess.run(["git", "-C", ROOT, "merge-base", "--is-ancestor", base, head], capture_output=True).returncode:
        return None                 # history was rewritten or the record is from another clone
    out = git("diff", "--name-only", base, head)
    return [l for l in out.splitlines() if l]


def _read(path):
    try:
        with open(os.path.join(ROOT, path)) as f:
            return f.read()
    except OSError:
        return ""


def ext_installed():
    root = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "gnome-shell", "extensions")
    return os.path.isdir(os.path.join(root, EXT_UUID))


def system_parts():
    return [p for p, u in SYSTEM_UNITS.items() if os.path.exists(os.path.join("/etc/systemd/system", u))]


def phonehub_installed():
    return os.path.isdir(os.path.expanduser("~/.local/share/gbos/phonehub"))


PHONE_BUILDS = (("gbcast_app", "gbcast_app/build/gbcast.apk"), ("touch_injector", "touch_injector/build/gb-touch.jar"))
PH_DIR = os.path.expanduser("~/.local/share/gbos/phonehub")
EXT_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                       "gnome-shell", "extensions", EXT_UUID)


def differs(src, dst, skip_top=()):
    """Files of `src` whose copy under `dst` is missing or different (what an install would change)."""
    import filecmp
    out = []
    for d, dirs, files in os.walk(src):
        dirs[:] = [x for x in dirs if x not in ("__pycache__", ".venv") and not (d == src and x in skip_top)]
        for f in files:
            s = os.path.join(d, f)
            if f.endswith(".pyc") or os.path.islink(s):
                continue
            rel = os.path.relpath(s, src)
            try:
                if not filecmp.cmp(s, os.path.join(dst, rel), shallow=False):
                    out.append(rel)
            except OSError:
                out.append(rel)
    return out


def differs_file(a, b):
    import filecmp
    try:
        return not filecmp.cmp(a, b, shallow=False)
    except OSError:
        return True


def _newest(path):
    newest = 0
    for d, dirs, files in os.walk(path):
        dirs[:] = [x for x in dirs if x != "build"]
        for f in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(d, f)))
            except OSError:
                pass
    return newest


def prebuilt_missing(folder):
    """Names in prebuilt.sha256 that `folder` lacks or holds a different build of. FOUND 2026-12-07: an install whose
    prebuilt binaries were never fetched into the downloads folder failed in Prepare (lacks input-bridge)."""
    out = []
    for line in _read("prebuilt.sha256").splitlines():
        f = line.split()
        if len(f) < 3 or line.startswith("#"):
            continue
        path = os.path.join(folder, f[2])
        if not os.path.isfile(path) or _sha256(path) != f[0]:
            out.append(f[2])
    return out


def stale_phone_builds(W):
    """Phone apps whose build in the work folder is missing or older than their source here. FOUND 2026-12-07: a
    work folder last prepared days before held helper v41 while the source was v51, and git history (the installed
    record) could not tell, so the phone update had nothing new to push."""
    return [app for app, built in PHONE_BUILDS
            if not os.path.isfile(os.path.join(W, built))
            or os.path.getmtime(os.path.join(W, built)) < _newest(os.path.join(ROOT, "android", app))]


NOT_INSTALLED = ("GBOS is not installed on this PC (nothing of it was found), so there is nothing to update. The new "
                 "version was pulled; install it with the install steps.")


def installed_anything():
    """Any part of GBOS on this PC: the phone link, the extension, a root service, or the GBOS image in Waydroid.
    FOUND 2026-12-07: after an uninstall left the installer's settings behind, Update with no record offered to run
    every step, which would have baked GBOS's overlay into the stock Android the uninstall had just restored."""
    return bool(phonehub_installed() or ext_installed() or system_parts() or
                os.path.exists("/etc/waydroid-extra/images/system.img") or
                os.path.exists("/var/lib/waydroid/overlay/system/bin/input-bridge"))


INSTALLED_IMAGE = "/etc/waydroid-extra/images/system.img"
UNMARKED_BASE = "3c4dc7f636f29a1207e71d001fd2864aa20ce8354faecd2ef1ae47582b977f6c"   # images from before the .base mark
# The vendor image every install had before the mark recorded one. An id without a vendor part means this one.
FIRST_VENDOR = "28dfbd0e423dff6d5c7d2e34e15011fbaf4865da769d9923b84656d87e9f4d3c"


def base_id(recovery_sha, vendor_sha):
    """What gbos-base.id and system.img.base say for a GBOS made from these two images."""
    return recovery_sha if vendor_sha == FIRST_VENDOR else "%s+%s" % (recovery_sha, vendor_sha)


def _pin(text, name):
    """(size in bytes, sha256) that a sources.lock pins for `name`, or None."""
    m = re.search(r"^%s\s*\|[^|]*\|\s*(\d+)\s*\|\s*([0-9a-f]{64})" % re.escape(name), text, re.M)
    return (int(m.group(1)), m.group(2)) if m else None


def _installed_id(image):
    return _read(image + ".base").strip() or UNMARKED_BASE


def base_image_differs(image=INSTALLED_IMAGE, ref=None):
    """True when the installed system or vendor image is from another build than sources.lock pins (this copy's, or
    the one at git `ref`). The overlay holds files that only fit those builds, so it must not be baked until GBOS has
    been upgraded too."""
    if not os.path.exists(image):
        return False
    text = _read("sources.lock")
    if ref:
        try:
            text = git("show", "%s:sources.lock" % ref)
        except RuntimeError:
            pass
    rec = _pin(text, "googlebook_recovery")
    if not rec:
        return False
    ven = _pin(text, "waydroid_atv_vendor")
    return _installed_id(image) != base_id(rec[1], ven[1] if ven else FIRST_VENDOR)


def upgrade_download(image=INSTALLED_IMAGE):
    """Bytes of new images an upgrade downloads: only the ones that changed."""
    text, have = _read("sources.lock"), _installed_id(image).split("+")
    have_of = {"googlebook_recovery": have[0], "waydroid_atv_vendor": have[1] if len(have) > 1 else FIRST_VENDOR}
    total = 0
    for name, sha in have_of.items():
        pin = _pin(text, name)
        if pin and pin[1] != sha:
            total += pin[0]
    return total


NEW_BASE = ("A new version of GBOS itself is ready for this PC. Close this window, open GBOS Experience again and press "
            "Upgrade GBOS on the Update page. Nothing about GBOS changes until you do.")
UPGRADE_STATE = "/var/lib/gbos-upgrade.state"           # both written by recipe/gbos-image.sh, as root
UPGRADE_SAVED = "/var/lib/gbos-previous"


def upgrade_info():
    """{"state": ...}: none, available (a newer base to move to), interrupted (an upgrade was cut off: finish it or go
    back), going-back (a rollback was cut off), decide (upgraded, the previous GBOS still saved: keep or go back)."""
    cfg = config()
    state = "none"
    if cfg["mode"] == "full":
        saved = os.path.isdir(UPGRADE_SAVED)
        where = _read(UPGRADE_STATE).strip()
        if saved and where == "rolling-back":
            state = "going-back"
        elif saved and where == "upgrading":
            state = "interrupted"
        elif saved:
            state = "decide"
        elif base_image_differs():
            state = "available"
        if _out(["pgrep", "-f", r"gbos-image\.sh (upgrade|rollback)"]).strip():
            state = "running"                   # also after the window that started it was closed
    res = {"schema": 1, "state": state, "work": cfg["work"]}
    if state in ("available", "interrupted"):
        res["download"] = upgrade_download()
        probe = cfg["work"]
        while probe and not os.path.exists(probe):
            probe = os.path.dirname(probe)
        res["free"] = shutil.disk_usage(probe or "/").free
    return res


def upgrade_steps():
    """What Upgrade GBOS runs, in order. Every step can be run again, so a cut-off upgrade finishes with the same list."""
    cfg = config()
    W, D = cfg["work"], cfg["downloads"]
    me = [sys.executable, os.path.join(HERE, "gbos-install.py")]
    prebuilt = cfg["source"] == "prebuilt"
    steps = [{"id": "fetch", "title": "Download the new GBOS",
              "argv": me + ["fetch", "--downloads", D] + ([] if prebuilt else ["--with-ndk"])}]
    url = release_url()
    if prebuilt and url and prebuilt_missing(os.path.join(D, "prebuilt")):
        steps.append({"id": "prebuilt", "title": "Download the prebuilt binaries",
                      "argv": me + ["fetch-prebuilt", "--url", url, "--dest", os.path.join(D, "prebuilt")]})
    argv = me + ["prepare", "--downloads", D, "--work", W]
    argv += ["--prebuilt", os.path.join(D, "prebuilt")] if prebuilt else ["--ndk", "auto"]
    if cfg["phone_hub"]:
        argv.append("--phone-hub")
    steps.append({"id": "prepare", "title": "Prepare it for this PC", "argv": argv})
    steps.append({"id": "upgrade", "title": "Save the current GBOS, install the new one and start it", "root": True,
                  "ok": [0, 3],                 # 3: all in place, GBOS was slow to come up; the health check waits more
                  "argv": ["bash", "-c", 'cd "$1" && BOOT_WAIT=600 ./gbos-image.sh upgrade', "upgrade", W]})
    if cfg["phone_hub"] and phonehub_installed():
        steps.append({"id": "phonehub", "title": "Update the phone-link services",
                      "argv": [os.path.join(ROOT, "host", "install-host.sh"), "phonehub", "--work", W]})
        steps.append({"id": "phone", "kind": "phone", "title": "Update the phone (only what is older)",
                      "argv": me + ["update", "phone"]})
    return {"schema": 1, "steps": steps}


def _out(argv, timeout=10):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def health(wait):
    """Polls until everything this PC has is working, or `wait` seconds have passed. "It booted" is not enough: an
    upgraded GBOS can boot with no LAN interface, a simulated Bluetooth radio and no phone."""
    m = re.search(r"^IP address:\s*([0-9.]+)", _out(["waydroid", "status"]), re.M)
    serial = "%s:5555" % (m.group(1) if m else "192.168.240.112")

    def sh(cmd):
        return _out(["adb", "-s", serial, "shell", cmd])

    def started():
        _out(["adb", "connect", serial])
        if sh("getprop sys.boot_completed").strip() == "1":
            return "ok", "Android has started"
        return "fail", "GBOS has not finished starting"

    def lan():
        if "inet " in sh("ip -4 addr show dev eth1 2>/dev/null"):
            return "ok", "GBOS is on your network"
        return "fail", "GBOS is not on your network, so it cannot find your phone (gb-lan on this PC sets that up)"

    def bluetooth():
        ps = sh("ps -A -o ARGS")
        if "com.gbos.bthal.Main" in ps:
            return "ok", "GBOS is using this PC's Bluetooth"
        if "service.sim" in ps:
            return "fail", "GBOS is using a simulated Bluetooth radio. Shut GBOS down and open it again."
        return "fail", "Bluetooth has not started in GBOS"

    def phone_link():
        path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid(), "gbos", "gb-cds-state")
        f = _read(path).split()
        fresh = len(f) == 2 and f[1].isdigit() and time.time() - int(f[1]) < 120
        if fresh and f[0] == "connected":
            return "ok", "Connected to your phone"
        return "warn", "Not connected to your phone yet. It can take a few minutes, with the phone nearby on the same Wi-Fi."

    parts = system_parts()
    checks = [("GBOS", started)]
    if "lan" in parts:
        checks.append(("Network", lan))
    if "bt" in parts:
        checks.append(("Bluetooth", bluetooth))
    if phonehub_installed() and config()["phone_hub"]:
        checks.append(("Phone", phone_link))
    if not shutil.which("adb"):
        return {"schema": 1, "checks": [{"name": "GBOS", "status": "warn",
                                         "detail": "adb is not installed, so GBOS could not be checked from here"}]}
    deadline = time.time() + wait
    res = {}
    while True:
        for name, fn in checks:
            if res.get(name, ("",))[0] == "ok":
                continue
            up = res.get("GBOS", ("",))[0] == "ok"
            res[name] = fn() if name == "GBOS" or up else ("fail", "not checked: GBOS has not finished starting")
        if all(res[n][0] == "ok" for n, _ in checks) or time.time() >= deadline:
            break
        sys.stderr.write("waiting for: %s\n" % ", ".join(n for n, _ in checks if res[n][0] != "ok"))
        sys.stderr.flush()
        time.sleep(5)
    return {"schema": 1, "checks": [{"name": n, "status": res[n][0], "detail": res[n][1]} for n, _ in checks]}


def build_plan(base, head):
    """{"steps": [...], "manual": [...], "notes": [...]} for updating an install made from `base` to `head`."""
    cfg = config()
    if not installed_anything():
        return {"steps": [], "manual": [], "notes": [NOT_INSTALLED], "everything": False, "files": 0,
                "mode": cfg["mode"], "not_installed": True}
    gnome = cfg["mode"] == "gnome"
    # with a new base image waiting, nothing here may download it, prepare for it or bake for it: that is Upgrade GBOS
    new_base = not gnome and base_image_differs(ref=head)
    W, D = cfg["work"], cfg["downloads"]
    files = changed_files(base, head)
    everything = files is None
    files = files or []

    def touched(*prefixes):
        return everything or any(f.startswith(prefixes) for f in files)

    bake_sh = _read("recipe/gbos-overlay.sh")
    image_sh = _read("recipe/gbos-image.sh") + _read("recipe/build-system-img.sh")

    def feeds(f, text):
        name = os.path.basename(f)
        if f.startswith("android/"):
            name = f.split("/")[1]
        return bool(name) and name in text

    steps, manual, notes = [], [], []
    me = [sys.executable, os.path.join(HERE, "gbos-install.py")]
    host = os.path.join(ROOT, "host", "install-host.sh")

    # 1. inputs and the work folder. An update only refreshes downloads: a folder with none of the earlier inputs means
    # the installer points somewhere else, and fetching there starts every download over (FOUND 2026-12-07: a 7 GB
    # image started downloading into an empty default folder while the real inputs sat in another one).
    have_inputs = os.path.isdir(D) and any(f.endswith(".verified") for f in os.listdir(D))
    if not have_inputs and not new_base and (touched("sources.lock") or touched("prebuilt.sha256")):
        manual.append("The downloads folder %s holds none of the earlier downloads, so nothing was downloaded. If the "
                      "installer points at the wrong folder, set the right one on the Download step; otherwise run "
                      "Download." % D)
    if have_inputs and not new_base and touched("sources.lock"):
        steps.append({"id": "fetch", "title": "Download new pinned inputs",
                      "argv": me + ["fetch", "--downloads", D] + (["--gnome"] if gnome else [])})
    if have_inputs and not gnome and not new_base and cfg["source"] == "prebuilt" and (touched("prebuilt.sha256") or
                                                                       prebuilt_missing(os.path.join(D, "prebuilt"))):
        url = release_url()
        if url:
            steps.append({"id": "prebuilt", "title": "Download the new prebuilt binaries",
                          "argv": me + ["fetch-prebuilt", "--url", url, "--dest", os.path.join(D, "prebuilt")]})
        else:
            manual.append("The prebuilt binaries changed, and this clone has no GitHub origin to fetch them from: run "
                          "the Download step.")
    phone_side = gnome or cfg["phone_hub"]
    stale = stale_phone_builds(W) if phone_side and not new_base else []
    # native/ is compiled here only with the NDK; a prebuilt install gets those binaries from a release (prebuilt.sha256)
    native_here = not gnome and cfg["source"] != "prebuilt" and touched("native/")
    if not new_base and (stale or native_here or touched("android/", "recipe/", "assets/", "sources.lock",
                                                        "prebuilt.sha256", "installer/gbos-install.py")):
        argv = me + ["prepare", "--downloads", D, "--work", W]
        if gnome:
            argv.append("--gnome")
        else:
            argv += ["--prebuilt", os.path.join(D, "prebuilt")] if cfg["source"] == "prebuilt" else ["--ndk", "auto"]
            if cfg["phone_hub"]:
                argv.append("--phone-hub")
        steps.append({"id": "prepare", "title": "Prepare: rebuild what changed", "argv": argv})
        if stale:
            notes.append("The work folder's build of %s is older than its source here: Prepare rebuilds it."
                         % " and ".join(stale))

    # 2. root services
    parts = system_parts()
    # the shared folder came after the first installs: add it where the host services are in and its switch is on
    add = ["share"] if not gnome and cfg["shared_folder"] and "lan" in parts and "share" not in parts else []
    if parts and (add or touched("host/system/", "host/install-host.sh")):
        if gnome:
            parts = [p for p in parts if p == "firewall"]
        if parts:
            title = "Reinstall the root services (%s)" % ", ".join(parts)
            if add:
                title += " and add the shared folder"
            steps.append({"id": "system", "title": title, "argv": [host, "system"] + parts + add, "root": True})

    # 3. the overlay (full GBOS only)
    image_changed = []
    if new_base:
        manual.append(NEW_BASE)
    elif not gnome:
        # new Android binaries (native/ built here, or a release's prebuilt ones) only reach GBOS through the bake
        bake = everything or "recipe/gbos-overlay.sh" in files or native_here or "prebuilt.sha256" in files
        for f in files:
            if f in ("recipe/gbos-image.sh", "recipe/build-system-img.sh"):
                image_changed.append(f)         # these two build the image: the bake script only names them
            elif f.startswith(("recipe/", "android/", "assets/")):
                if feeds(f, bake_sh):
                    bake = True
                elif feeds(f, image_sh):
                    image_changed.append(f)
        if bake:
            steps.append({"id": "session_stop", "title": "Stop the GBOS session", "kind": "session_stop",
                          "argv": ["waydroid", "session", "stop"]})
            steps.append({"id": "bake", "title": "Bake the overlay", "root": True,
                          "argv": ["bash", "-c", 'waydroid container stop >/dev/null 2>&1 || true; cd "$1" && ./gbos-overlay.sh',
                                   "bake", W]})
    if image_changed:
        manual.append("These changes are only in the GBOS system image: %s. They take effect after Build and reset, "
                      "which moves Android's data aside (it is not deleted). Nothing is lost by waiting."
                      % ", ".join(sorted(set(image_changed))))

    # 4. the user services, the extension: what is installed is compared with this copy itself, so this works without
    # a record and skips a reinstall that would change nothing
    if phonehub_installed() or gnome:
        jar = os.path.join(W, "touch_injector", "build", "gb-touch.jar")
        changed = differs(os.path.join(ROOT, "host", "phonehub"), PH_DIR, skip_top=("units",))
        if "touch_injector" in stale or (os.path.isfile(jar) and differs_file(jar, os.path.join(PH_DIR, "touch", "gb-touch.jar"))):
            changed.append("touch/gb-touch.jar")
        if changed or touched("host/install-host.sh"):
            steps.append({"id": "phonehub", "title": "Reinstall the phone-link services",
                          "argv": [host, "integration" if gnome else "phonehub", "--work", W]})
    if ext_installed() and differs(os.path.join(ROOT, "host", "gnome-extension", EXT_UUID), EXT_DIR):
        steps.append({"id": "extension", "title": "Reinstall the GNOME extension", "argv": [host, "gnome-extension"]})
        notes.append("The GNOME extension changed: log out and back in to load the new version (GNOME on Wayland "
                     "cannot reload an extension in place).")
    if any(s["id"] == "session_stop" for s in steps):
        steps.append({"id": "session_start", "title": "Start GBOS again", "kind": "session_start",
                      "argv": ["setsid", "-f", "waydroid", "session", "start"]})

    # 5. the phone (after Prepare built the app and the services installed the new helper)
    app_changed = touched("android/gbcast_app/") or "gbcast_app" in stale
    if not new_base and (app_changed or touched("android/touch_injector/") or stale or os.path.exists(PHONE_PENDING)):
        steps.append({"id": "phone", "kind": "phone", "title": "Update the phone (only what is older)",
                      "argv": me + ["update", "phone"] + (["--app-changed"] if app_changed else [])})
    if touched("installer/"):
        notes.append("The installer itself changed: close and reopen the installer window to use the new version.")
    return {"steps": steps, "manual": manual, "notes": notes, "everything": everything, "files": len(files),
            "mode": cfg["mode"]}


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _known_phone_ip():
    state = os.environ.get("GB_STATE") or os.path.join(os.environ.get("XDG_CACHE_HOME") or
                                                       os.path.expanduser("~/.cache"), "gbos")
    try:
        with open(os.path.join(state, "phone-ip")) as f:
            return f.read().strip()
    except OSError:
        return ""


def phone_needs(app_changed):
    """(app, helper, reasons): whether the phone's GBOS Cast and its running helper are older than this PC's build.
    Neither check needs adb: the app by the build last installed (gb-phone-setup.sh records it), the helper by asking it
    over the encrypted link."""
    W = config()["work"]
    reasons = []
    apk = os.path.join(W, "gbcast_app", "build", "gbcast.apk")
    app = False
    if os.path.isfile(apk):
        try:
            with open(PHONE_APP_SHA) as f:
                last = f.read().split()[0]
        except (OSError, IndexError):
            last = ""
        app = (last != _sha256(apk)) if last else app_changed
        if app:
            reasons.append("GBOS Cast on the phone is older than this PC's build")
    helper = False
    wjar = os.path.join(W, "touch_injector", "build", "gb-touch.jar")
    if os.path.isfile(wjar):
        os.environ.setdefault("GB_TOUCH_JAR", wjar)
    sys.path.insert(0, os.path.join(ROOT, "host", "phonehub", "injector"))
    try:
        import phone_rearm
        ip, token = _known_phone_ip(), phone_rearm.gbos_env.agent_token()
        if ip and token:
            port, caps = phone_rearm.probe_touch_caps(ip, token)
            if port is not None and phone_rearm.touch_outdated(port, caps):
                jar = phone_rearm.best_touch_jar()
                if jar is None:
                    say("The phone helper is older than this version needs, and this PC has no newer build of it yet: "
                        "Prepare builds it (run the whole Update, or Prepare and Host services).")
                else:
                    helper = True
                    reasons.append("the phone helper is older (%s; this PC has %s)"
                                   % (caps.split()[1] if len(caps.split()) > 1 else "?",
                                      phone_rearm.jar_caps(jar).split()[0]))
            elif port is None:
                say("The phone helper is not running (or the phone is away): Re-arm starts this PC's version.")
    except Exception as e:                      # the helper check is a convenience: never fail the update on it
        say("Could not ask the phone helper for its version: %s" % e)
    return app, helper, reasons


def find_phone():
    """An adb serial for the phone: one already connected, else a paired phone announcing Wireless debugging."""
    out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=20).stdout
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device" and not parts[0].startswith("192.168.240."):
            return parts[0]
    sys.path.insert(0, os.path.join(ROOT, "host", "phonehub", "lib"))
    import gbos_adb_pair
    phones = gbos_adb_pair.phones_announcing()
    prefer = _known_phone_ip()
    phones.sort(key=lambda p: p[0] != prefer)
    for ip, port in phones:
        serial = "%s:%d" % (ip, port)
        r = subprocess.run(["adb", "connect", serial], capture_output=True, text=True, timeout=15)
        if not (r.stdout + r.stderr).strip().startswith(("connected", "already connected")):
            continue
        st = subprocess.run(["adb", "-s", serial, "get-state"], capture_output=True, text=True, timeout=10).stdout
        if st.strip() == "device":
            return serial
        subprocess.run(["adb", "disconnect", serial], capture_output=True, timeout=10)
    return None


def _pending(on):
    if on:
        os.makedirs(CONF_DIR, exist_ok=True)
        with open(PHONE_PENDING, "w") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S%z") + "\n")
    elif os.path.exists(PHONE_PENDING):
        os.remove(PHONE_PENDING)


def phone(app_changed):
    """Install what is older on the phone through gb-phone-setup.sh (the Set up your phone step: pairing and settings
    are kept). Exit 0 done or nothing to do, NEED_PHONE when the phone cannot be reached over adb, else setup's status."""
    app, helper, reasons = phone_needs(app_changed)
    if not (app or helper):
        say("The phone already has this PC's GBOS Cast and helper: nothing to do there.")
        _pending(False)
        return 0
    for r in reasons:
        say("- " + r)
    if not shutil.which("adb"):
        say("adb is not installed (sudo apt install adb), so the phone cannot be updated from here.")
        _pending(True)
        return NEED_PHONE
    say("== looking for the phone over Wireless debugging")
    serial = find_phone()
    if not serial:
        _pending(True)
        say("The phone was not found. On the phone: Settings > Developer options > Wireless debugging ON (same Wi-Fi "
            "as this PC), then try again. Skipping it is safe: the next Update (or Set up your phone) does it.")
        return NEED_PHONE
    say("found the phone at %s" % serial)
    if not app:
        # only the helper: replace it, without reinstalling the app or redoing the setup
        rc = subprocess.run([sys.executable, os.path.join(ROOT, "host", "phonehub", "injector", "phone_rearm.py"),
                             "--upgrade-helper", serial]).returncode
        if rc == 4:
            say("The helper was not replaced (see above): Re-arm in GBOS Cast starts this PC's version.")
        _pending(rc not in (0, 4))
        return 0 if rc in (0, 4) else rc
    rc = subprocess.run([os.path.join(ROOT, "host", "phonehub", "gb-phone-setup.sh"), "--connect", serial,
                         "--work", config()["work"]]).returncode
    _pending(rc != 0)
    return rc


def upstream():
    try:
        return git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    except RuntimeError:
        return None


def status(as_json):
    if not is_git():
        res = {"schema": 1, "git": False, "message": "This copy was not cloned with git, so it cannot update itself: "
                                                      "download the new release and run its installer."}
        print(json.dumps(res) if as_json else res["message"])
        return 0
    head = git("rev-parse", "HEAD")
    up = upstream()
    fetched = True
    if up:
        r = subprocess.run(["git", "-C", ROOT, "fetch", "--quiet"], capture_output=True, text=True)
        fetched = r.returncode == 0
    target = git("rev-parse", up) if up else head
    behind = int(git("rev-list", "--count", "HEAD..%s" % target)) if up else 0
    subjects = git("log", "--format=%h %s", "HEAD..%s" % target).splitlines() if behind else []
    base = installed_commit()
    plan = build_plan(base, target)
    res = {"schema": 1, "git": True, "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "upstream": up,
           "fetched": fetched, "head": head, "target": target, "installed": base, "behind": behind,
           "commits": subjects, "plan": plan,
           "pending": bool(plan["steps"] or plan["manual"]) if (behind or base != head) else False}
    if as_json:
        print(json.dumps(res))
        return 0
    if not fetched:
        say("(could not reach the remote: showing what is known locally)")
    if behind:
        say("%d new change(s) on %s:" % (behind, up))
        for s in subjects[:30]:
            say("  " + s)
    else:
        say("This copy is up to date with %s." % (up or "its branch"))
    if not res["pending"]:
        say("The installed GBOS matches this copy: nothing to do.")
        return 0
    show_plan(plan, base)
    return 0


def show_plan(plan, base):
    if plan["everything"]:
        say("No record of the installed version%s: every step for a %s install applies."
            % ("" if base else " (installed before the updater existed)",
               "GNOME Integration" if plan["mode"] == "gnome" else "full GBOS"))
    if plan["steps"]:
        say("Updating runs:")
        for s in plan["steps"]:
            say("  - %s%s" % (s["title"], "  (as root)" if s.get("root") else ""))
    for m in plan["manual"]:
        say("To do by hand: " + m)
    for n in plan["notes"]:
        say("Note: " + n)


def pull():
    if os.geteuid() == 0:
        say("Run the update as your normal user, not with sudo: git run as root leaves files in this copy that your "
            "user can no longer change.")
        return 1
    if not is_git():
        say("This copy was not cloned with git: download the new release instead.")
        return 1
    if not upstream():
        say("This branch has no upstream to pull from.")
        return 1
    r = subprocess.run(["git", "-C", ROOT, "pull", "--ff-only"], text=True)
    if r.returncode:
        say("git pull failed (see above). Local changes to tracked files, or a branch that went its own way, stop an "
            "update: commit or stash them, then try again.")
    return r.returncode


def run_step(s):
    argv = s["argv"]
    if s.get("root") and os.geteuid() != 0:
        argv = ["sudo"] + argv          # sudo sets SUDO_USER, which the recipe scripts use to find you
    say("$ " + " ".join(shlex.quote(a) for a in argv))
    return subprocess.run(argv).returncode


def apply():
    if os.geteuid() == 0:
        say("Run the update as your normal user; it asks for sudo for the parts that need root.")
        return 1
    head = git("rev-parse", "HEAD")
    base = installed_commit()
    if base == head:
        say("The installed GBOS already matches this copy: nothing to do.")
        return 0
    plan = build_plan(base, head)
    if plan.get("not_installed"):
        say(NOT_INSTALLED)
        return 0
    show_plan(plan, base)
    for s in plan["steps"]:
        say("")
        say("== " + s["title"])
        rc = run_step(s)
        if rc == NEED_PHONE and s.get("kind") == "phone":
            say("The phone part waits: turn on Wireless debugging and run  gbos-install.py update phone  (or the next "
                "Update does it).")
            continue
        if rc and s.get("kind") != "session_stop":
            say("failed (exit status %d): the update stopped here. Fix the cause and run it again; finished steps "
                "are quick the second time." % rc)
            return rc
    record(head)
    say("")
    say("Updated to %s (%s)." % (head[:12], version()))
    for m in plan["manual"]:
        say("To do by hand: " + m)
    for n in plan["notes"]:
        say("Note: " + n)
    return 0


def main(argv):
    action = argv[0] if argv else "all"
    as_json = "--json" in argv
    try:
        if action == "status":
            return status(as_json)
        if action == "pull":
            return pull()
        if action == "plan":
            plan = build_plan(installed_commit(), git("rev-parse", "HEAD"))
            if as_json:
                print(json.dumps(plan))
            else:
                show_plan(plan, installed_commit())
            return 0
        if action == "apply":
            return apply()
        if action == "phone":
            return phone("--app-changed" in argv)
        if action == "upgrade-info":
            print(json.dumps(upgrade_info()))
            return 0
        if action == "upgrade-steps":
            print(json.dumps(upgrade_steps()))
            return 0
        if action == "health":
            wait = int(argv[argv.index("--wait") + 1]) if "--wait" in argv[:-1] else 0
            print(json.dumps(health(wait), indent=2))
            return 0
        if action == "record":
            say("recorded %s as installed" % record()[:12])
            return 0
        if action == "all":
            rc = pull()
            if rc:
                return rc
            # the pull may have brought a new updater: let the new code plan and apply
            os.execv(sys.executable, [sys.executable, os.path.join(HERE, "gbos-install.py"), "update", "apply"])
        say("unknown update action %r (status, pull, plan, apply, record, phone, upgrade-info, upgrade-steps, health)" % action)
        return 2
    except RuntimeError as e:
        say(str(e))
        return 1
