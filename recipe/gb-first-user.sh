#!/usr/bin/env bash
# First-boot user setup for Googlebook-in-Waydroid, as root (sudo / pkexec with SUDO_USER set), with the container RUNNING:
#
#  1. Android 17 runs headless-system-user mode: it boots into user 0 (the system user), whose HOME is the setup wizard
#     ("SetupWizardActivity not allowed for system user"), so nothing draws and sys.boot_completed never comes. The wizard
#     is disabled for user 0 only (package state, written to /data a few seconds after the change), so the next HOME
#     candidate, com.google.android.desktop.identity.login/.LoginLauncherActivity, is the one that gets used.
#  2. The real user (10) has to be the MAIN user (FLAG_MAIN, 0x4000): then HsumBootUserInitializer boots straight into it and no
#     user picker is needed. The flag can only be set while the container is stopped, and only once user 10 is INITIALIZED
#     (0x412), which happens the first time it is started: so switch to it once, wait for boot_completed, stop, set the flag, start.
#
# Idempotent: on an install that is already set up it does nothing. Needs the same environment as gbos-image.sh (waydroid, python3).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
U="${SUDO_USER:?run with sudo from your normal user}"
UH="$(getent passwd "$U" | cut -d: -f6)"
USERXML="$UH/.local/share/waydroid/data/system/users/10.xml"
SETMAIN="${SETMAIN:-$HERE/set-main-user.py}"
[ -f "$SETMAIN" ] || SETMAIN="$HERE/host/phonehub/set-main-user.py"
UID_U="$(id -u "$U")"
say() { echo "== $*"; }
wd() { timeout "${T:-15}" waydroid shell -- "$@" 2>/dev/null | tr -d '\r'; }
flags() { python3 - "$USERXML" <<'PY'
import sys
try:
    d = open(sys.argv[1], "rb").read()
    i = d.find(b"flags")                      # ABX: the attribute name, directly followed by the 4-byte big-endian int (as set-main-user.py reads it)
    print("%x" % int.from_bytes(d[i + 5:i + 9], "big"))
except Exception:
    print("none")
PY
}
wait_for() {   # wait_for SECONDS cmd...
  local t=$1; shift; local end=$((SECONDS + t))
  while [ $SECONDS -lt $end ]; do "$@" && return 0; sleep 3; done; return 1
}
pm_ready() { [ -n "$(T=8 wd pm path android)" ]; }
booted() { [ "$(T=8 wd getprop sys.boot_completed)" = 1 ]; }

wait_for 240 pm_ready || { say "Android's package manager did not come up; nothing changed"; exit 1; }

# 1. setup wizard off for user 0 (and let Android write it to disk before anything restarts the container)
if ! wd pm list packages -d --user 0 | grep -qx 'package:com.google.android.setupwizard'; then
  say "disabling the setup wizard for the system user"
  wd pm disable-user --user 0 com.google.android.setupwizard >/dev/null
  sleep 20; sync
fi

# 2. main user
f="$(flags)"
case "$f" in
  none) say "user 10 does not exist yet; try again after the first boot"; exit 0 ;;
esac
if [ $(( 0x$f & 0x4000 )) -ne 0 ]; then say "user 10 is already the main user"; exit 0; fi
if [ $(( 0x$f & 0x10 )) -eq 0 ]; then
  say "starting user 10 once so Android initialises it"
  wd am switch-user 10 >/dev/null
  wait_for 300 booted || { say "boot_completed did not arrive after switching to user 10"; exit 1; }
  sleep 20; sync
  f="$(flags)"
fi
say "making user 10 the main user (flags 0x$f)"
sudo -u "$U" waydroid session stop >/dev/null 2>&1
systemctl stop waydroid-container
sleep 3
sudo -u "$U" python3 "$SETMAIN" "$USERXML" --apply || { say "set-main-user refused (layout not recognised); started again unchanged"; }
systemctl start waydroid-container
sleep 3
sudo -u "$U" XDG_RUNTIME_DIR="/run/user/$UID_U" WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}" nohup waydroid session start >/dev/null 2>&1 &
say "done: GBOS now boots straight into user 10"
