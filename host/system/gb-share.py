#!/usr/bin/env python3
"""gb-share: one folder that the PC and GBOS both see.

"GBOS Shared" in your home folder appears in GBOS's Files app as its own place in the sidebar, "GBOS Shared", and in every
app's file picker. It is the same folder, not a copy: nothing is synced and no network is involved.

Inside GBOS only one app can reach it: the GBOS Shared app (android/gbshared_app), whose documents provider lists it. This
root helper mounts the folder at /mnt/gb-shared/folder, under a folder only that app may open. Other apps get to it only
through the file picker, and only what you pick. Media scanning and the photo gallery do not see it.

The mount is *idmapped*: inside GBOS your files belong to the GBOS Shared app, and what it creates there belongs to you
on the PC. No other user is mapped, so nothing in GBOS, root included, can leave files behind that you cannot delete.

The mount exists only inside the running container. Android's data folder on the PC never contains your files, so
backups, "Build and reset" and uninstalling do not touch them.

  sudo ./gb-share.py            run (normally via the systemd unit gb-share.service)
       ./gb-share.py --plan     show what it would do right now (no changes)
  sudo ./gb-share.py --down     take the folder out of the running container and exit
"""
import argparse
import ctypes
import logging
import os
import pwd
import re
import signal
import stat
import subprocess
import sys
import time

NAME = "GBOS Shared"
SESSION_CONF = "/var/lib/waydroid/lxc/waydroid/config_session"
APP = "com.gbos.shared"           # android/gbshared_app
MNT = "/mnt"                      # Android's own tmpfs; app processes see what is mounted under it
BASE = MNT + "/gb-shared"         # the app's alone (0700)
TARGET = BASE + "/folder"
PC_NAME = BASE + "/pc-name"       # shown under the title in the Files app's sidebar
PER_USER = 100000                # Android: uid = user * 100000 + app id

# the new mount API has no libc or Python wrappers everywhere yet; these numbers are the same on every architecture
SYS_open_tree, SYS_move_mount, SYS_mount_setattr = 428, 429, 442
AT_FDCWD, AT_EMPTY_PATH = -100, 0x1000
OPEN_TREE_CLONE, OPEN_TREE_CLOEXEC = 1, os.O_CLOEXEC
MOVE_MOUNT_F_EMPTY_PATH = 4
ATTR_NOSUID, ATTR_NODEV, ATTR_NOEXEC, ATTR_IDMAP = 0x2, 0x4, 0x8, 0x100000
CLONE_NEWNS, CLONE_NEWUSER, MNT_DETACH, MS_PRIVATE = 0x20000, 0x10000000, 2, 1 << 18

log = logging.getLogger("gb-share")
libc = ctypes.CDLL(None, use_errno=True)


class MountAttr(ctypes.Structure):
    _fields_ = [("attr_set", ctypes.c_uint64), ("attr_clr", ctypes.c_uint64),
                ("propagation", ctypes.c_uint64), ("userns_fd", ctypes.c_uint64)]


class Unsupported(Exception):
    """This kernel or file system cannot do it: retrying is pointless."""


def check(ret, what):
    if ret < 0:
        e = ctypes.get_errno()
        raise OSError(e, "%s: %s" % (what, os.strerror(e)))
    return ret


# ---- what to mount, for whom ---------------------------------------------------------------------------------------

def container_pid():
    try:
        r = subprocess.run(["lxc-info", "-P", "/var/lib/waydroid/lxc", "-n", "waydroid", "-p", "-H"],
                           capture_output=True, text=True, timeout=15)
        pid = int(r.stdout.split()[0])
        return pid if pid > 1 and os.path.exists("/proc/%d/ns/mnt" % pid) else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def data_dir(conf=SESSION_CONF):
    """Android's /data on the PC. The session's lxc config names it, and with it the user GBOS runs for."""
    try:
        with open(conf) as f:
            m = re.search(r"^lxc\.mount\.entry\s*=\s*(/\S+)\s+data\s+none\s", f.read(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def pc_user(data):
    """The account whose home holds DATA (Android's /data is <home>/.local/share/waydroid/data)."""
    return next((u for u in pwd.getpwall() if u.pw_uid >= 1000 and u.pw_dir != "/"
                 and data.startswith(u.pw_dir.rstrip("/") + "/")), None)


def android_user(data):
    """The main Android user: the first real one (10 up; user 0 has no screen on GBOS)."""
    try:
        ids = [int(n) for n in os.listdir(data + "/media") if n.isdigit()]
    except OSError:
        return None
    return min((i for i in ids if i >= 10), default=None)


def app_id(data):
    """The GBOS Shared app's id, from Android's package list (None before it is installed)."""
    try:
        with open(data + "/system/packages.list") as f:
            for line in f:
                w = line.split()
                if len(w) > 1 and w[0] == APP:
                    return int(w[1]) % PER_USER
    except (OSError, ValueError):
        pass
    return None


def open_shared(user):
    """An fd of ~/GBOS Shared, made on first use. Never through a symlink, and only a folder the user owns."""
    path = os.path.join(user.pw_dir, NAME)
    try:
        os.mkdir(path, 0o755)
        made = True
    except FileExistsError:
        made = False
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if made and os.geteuid() == 0:
            os.fchown(fd, user.pw_uid, user.pw_gid)
            log.info("made %s", path)
        if os.fstat(fd).st_uid != user.pw_uid:
            raise OSError("%s does not belong to its user: not shared" % path)
    except BaseException:
        os.close(fd)
        raise
    return fd


# ---- mounting ------------------------------------------------------------------------------------------------------

def id_namespace(uid_map, gid_map):
    """An fd of a user namespace carrying the two maps (that is how the kernel takes an idmap)."""
    r, w = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            ok = libc.unshare(CLONE_NEWUSER) == 0
            os.write(w, b"1" if ok else b"0")
            signal.pause()
        finally:
            os._exit(0)
    try:
        os.close(w)
        if os.read(r, 1) != b"1":
            raise Unsupported("cannot create a user namespace")
        for name, line in (("uid_map", uid_map), ("gid_map", gid_map)):
            with open("/proc/%d/%s" % (child, name), "w") as f:
                f.write(line)
        return os.open("/proc/%d/ns/user" % child, os.O_RDONLY | os.O_CLOEXEC)
    finally:
        os.close(r)
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)


def idmapped_tree(folder_fd, uid, gid, as_id):
    """A detached mount of the folder in which the PC's UID:GID shows as AS_ID, and the other way round on writing."""
    tree = check(libc.syscall(SYS_open_tree, folder_fd, b"", OPEN_TREE_CLONE | OPEN_TREE_CLOEXEC | AT_EMPTY_PATH), "open_tree")
    ns = None
    try:
        ns = id_namespace("%d %d 1" % (uid, as_id), "%d %d 1" % (gid, as_id))
        # private first: a copy of a mount keeps its links to the PC's own mounts, so mounts made later on one side
        # would show up on the other
        attr = MountAttr(ATTR_IDMAP | ATTR_NOSUID | ATTR_NODEV | ATTR_NOEXEC, 0, MS_PRIVATE, ns)
        if libc.syscall(SYS_mount_setattr, tree, b"", AT_EMPTY_PATH, ctypes.byref(attr), ctypes.sizeof(attr)) < 0:
            raise Unsupported("the file system of this folder has no idmapped mounts (%s)" % os.strerror(ctypes.get_errno()))
        return tree
    except BaseException:
        os.close(tree)
        raise
    finally:
        if ns is not None:
            os.close(ns)


def in_container(pid, work):
    """Run WORK() in a child that has joined the container's mount namespace; its error, if any, is raised here."""
    ns = os.open("/proc/%d/ns/mnt" % pid, os.O_RDONLY | os.O_CLOEXEC)
    r, w = os.pipe()
    child = os.fork()
    if child == 0:
        msg = b""
        try:
            check(libc.setns(ns, CLONE_NEWNS), "setns")
            work()
        except BaseException as e:
            msg = (str(e) or type(e).__name__).encode()[:500]
        finally:
            try:
                os.write(w, msg)
            finally:
                os._exit(1 if msg else 0)
    os.close(ns)
    os.close(w)
    with os.fdopen(r, "rb") as f:
        msg = f.read().decode(errors="replace")
    _, status = os.waitpid(child, 0)
    if msg or status:
        raise OSError(msg or "the helper process failed (status %d)" % status)


def attach(tree, owner, pc_name):
    """In the container: the app's private folder, the mount in it, and the PC's name beside it."""
    try:
        os.mkdir(BASE, 0o700)
    except FileExistsError:
        if not stat.S_ISDIR(os.lstat(BASE).st_mode):
            raise OSError("%s exists and is not a folder" % BASE)
    os.chown(BASE, owner, owner)
    os.chmod(BASE, 0o700)
    try:
        os.mkdir(TARGET, 0o700)
    except FileExistsError:
        if os.listdir(TARGET):
            raise OSError("%s is not empty" % TARGET)
    check(libc.syscall(SYS_move_mount, tree, b"", AT_FDCWD, TARGET.encode(), MOVE_MOUNT_F_EMPTY_PATH), "move_mount")
    with open(PC_NAME + ".new", "w") as f:
        f.write(pc_name + "\n")
    os.chown(PC_NAME + ".new", owner, owner)
    os.rename(PC_NAME + ".new", PC_NAME)


def mount_points(pid):
    try:
        with open("/proc/%d/mountinfo" % pid) as f:
            return {line.split()[4].replace("\\040", " ") for line in f}
    except (OSError, IndexError):
        return set()


def mounted(pid, target):
    return target in mount_points(pid)


def detach(pid, target):
    in_container(pid, lambda: check(libc.umount2(target.encode(), MNT_DETACH), "umount"))


# ---- the service ---------------------------------------------------------------------------------------------------

def pc_name():
    """The name this PC goes by (GNOME's device name when set)."""
    try:
        with open("/etc/machine-info") as f:
            m = re.search(r'^PRETTY_HOSTNAME="?([^"\n]+)"?', f.read(), re.M)
            if m:
                return m.group(1).strip()
    except OSError:
        pass
    return os.uname().nodename


def share(pid, data, user):
    """Mount it. Returns the inode of the folder, or None when Android is not far enough yet: before its /mnt exists,
    before the first boot made the main user, or before the GBOS Shared app is installed."""
    aid, app = android_user(data), app_id(data)
    have = mount_points(pid)
    if aid is None or app is None or MNT not in have:
        return None
    if TARGET in have:                               # left by an earlier run of this helper: it may be of an old folder
        detach(pid, TARGET)
    fd = open_shared(user)
    try:
        st = os.fstat(fd)
        owner = aid * PER_USER + app
        tree = idmapped_tree(fd, user.pw_uid, st.st_gid, owner)
        name = pc_name()
        try:
            in_container(pid, lambda: attach(tree, owner, name))
        finally:
            os.close(tree)
        return st.st_dev, st.st_ino
    finally:
        os.close(fd)


def same_folder(user, ino):
    try:
        st = os.lstat(os.path.join(user.pw_dir, NAME))
        return (st.st_dev, st.st_ino) == ino
    except OSError:
        return False


def run():
    cur = None                                       # (container pid, inode of the folder, user)
    said = None
    while True:
        pid = container_pid()
        try:
            if cur and (pid != cur[0] or not mounted(pid, TARGET) or not same_folder(cur[2], cur[1])):
                cur = None                           # GBOS restarted, or the folder was deleted or replaced
            if pid and not cur:
                data = data_dir()
                user = pc_user(data) if data else None
                done = share(pid, data, user) if user else None
                if done:
                    cur = (pid, done, user)
                    log.info("%s/%s is now %s in GBOS", user.pw_dir, NAME, TARGET)
                    said = None
        except Unsupported as e:
            log.error("not possible here: %s", e)
            signal.pause()                           # stay up and quiet: a restart loop would not change the answer
        except OSError as e:
            if str(e) != said:                       # the same trouble every few seconds is one line in the journal
                log.warning("%s; will keep trying", e)
                said = str(e)
        time.sleep(3 if pid and not cur else 5)


def plan():
    data = data_dir()
    user = pc_user(data) if data else None
    pid = container_pid()
    print("container pid:", pid or "not running")
    print("Android data: ", data or "unknown (GBOS has not been started yet)")
    print("shared folder:", os.path.join(user.pw_dir, NAME) if user else "unknown")
    print("GBOS Shared app id:", (app_id(data) if data else None) or "not installed (or no read access to Android's package list)")
    print("Android user: ", (android_user(data) if data else None), "(needs root)")
    if pid:
        print("mounted in GBOS:", mounted(pid, TARGET), "(needs root)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--down", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.plan:
        return plan()
    if os.geteuid() != 0:
        sys.exit("needs root: run with sudo")
    if a.down:
        pid = container_pid()
        if pid and mounted(pid, TARGET):
            detach(pid, TARGET)
            print("the shared folder is no longer in GBOS")
        return
    run()


if __name__ == "__main__":
    main()
