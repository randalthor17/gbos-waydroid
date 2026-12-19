#!/usr/bin/env bash
# Install (or remove) the host-side GBOS services.
#
#   host/install-host.sh phonehub [--no-start] [--work DIR] [--touch-jar FILE] [--prefix DIR]   as your normal user
#   host/install-host.sh integration [--no-start] [--work DIR] [--touch-jar FILE] [--prefix DIR]  as your normal user
#   host/install-host.sh gnome-extension [--no-start]                                        as your normal user
#   sudo host/install-host.sh system [lan] [wifi] [bt] [share] [firewall]                    as root
#   host/install-host.sh <phonehub|gnome-extension|system ...> --remove
#
# Add --stage DIR to only render the files into DIR (no systemctl, no pip, no downloads); it is how the
# installer is tested.
#
# phonehub  The Phone Hub / App Cast services: Cross-Device link keeper, App Cast supervisor, audio, discovery,
#           widget link daemon, auto-stop. Needs adb on this host (see docs/TUTORIAL-adb.md) and a JDK (jdb).
#           Copies the scripts to ~/.local/share/gbos/phonehub, builds a Python venv with the pinned frida,
#           fetches the pinned frida-server (sha256-verified) and enables the user services.
# integration  GNOME Integration: the phone link without GBOS (for machines that cannot run the full GBOS desktop).
#           Phone apps in their own windows, Mirror, notifications, phone files, sound, battery, Do Not Disturb and
#           the re-arm server. Leaves out everything that needs GBOS running: the Cross-Device link keeper, the App
#           Cast session (and its frida), auto-stop, and the container's LAN / Wi-Fi services. Needs adb, no Waydroid.
#           Writes GB_INTEGRATION_ONLY=1 to gbos.env, so the services and the GNOME extension do not offer GBOS.
# system    Root services, each opt-in:
#             lan   ipvlan NIC so phones on your LAN can see the container       (Phone Hub needs this)
#             wifi  virtual Wi-Fi radio (mac80211_hwsim) for the container        (Phone Hub needs this)
#             bt    share the host's Bluetooth adapter with the container         (optional)
#             share  ~/GBOS Shared, one folder the PC and GBOS both see           (optional)
#             firewall  phone-link ports open only on trusted networks           (recommended; see gb-firewall.sh)
#           With no component named, lan and wifi are installed.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LOCK="$HERE/../sources.lock"
MODE="${1:-}"; [ $# -gt 0 ] && shift
REMOVE=0; START=1; STAGE=""; PREFIX=""; TOUCH_JAR=""; WORK=""; COMPONENTS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --remove) REMOVE=1 ;;
        --no-start) START=0 ;;
        --stage) STAGE="$2"; shift ;;
        --prefix) PREFIX="$2"; shift ;;
        --touch-jar) TOUCH_JAR="$2"; shift ;;
        --work) WORK="$2"; shift ;;
        lan|wifi|bt|share|firewall) COMPONENTS+=("$1") ;;
        -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

say()  { printf '%s\n' "$*"; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }
ctl()  { [ -n "$STAGE" ] && { say "  (stage) systemctl $*"; return 0; }; systemctl "$@"; }

# ---------------------------------------------------------------- system (root)
declare -A SYS_FILES=( [lan]="gb-lan.py" [wifi]="wifi-hwsim.sh" [bt]="gb-bt-bridge.py" [share]="gb-share.py" [firewall]="gb-firewall.sh" )
declare -A SYS_UNIT=(  [lan]="gb-lan.service" [wifi]="gb-wifi-host.service" [bt]="gb-bt-bridge.service" [share]="gb-share.service" [firewall]="gb-firewall.service" )

# "GBOS Shared" in the desktop user's Files sidebar (share_bookmark add|remove USER); the folder itself is kept on remove
share_bookmark() {
    [ -z "$STAGE" ] && [ -n "$2" ] && [ "$2" != root ] || return 0
    local home; home=$(getent passwd "$2" | cut -d: -f6)
    [ -n "$home" ] && [ -d "$home" ] || return 0
    sudo -u "$2" python3 - "$1" "$home" <<'PY'
import os, sys, urllib.parse
op, home = sys.argv[1], sys.argv[2]
folder = os.path.join(home, "GBOS Shared")
bm = os.path.join(home, ".config", "gtk-3.0", "bookmarks")
uri = "file://" + urllib.parse.quote(folder)
try:
    lines = open(bm).read().splitlines()
except OSError:
    lines = []
keep = [ln for ln in lines if ln.split(" ", 1)[0] != uri]
if op == "add":
    os.makedirs(folder, exist_ok=True)
    keep.append(uri + " GBOS Shared")
if keep != lines:
    os.makedirs(os.path.dirname(bm), exist_ok=True)
    with open(bm + ".gbtmp", "w") as f:
        f.write("\n".join(keep) + ("\n" if keep else ""))
    os.replace(bm + ".gbtmp", bm)
PY
}

do_system() {
    [ "${#COMPONENTS[@]}" -gt 0 ] || COMPONENTS=(lan wifi)
    local sbin=/usr/local/sbin unitdir=/etc/systemd/system c
    if [ -n "$STAGE" ]; then sbin="$STAGE/sbin"; unitdir="$STAGE/units-system"; fi
    if [ -z "$STAGE" ] && [ "$(id -u)" != 0 ]; then die "the system part needs root: sudo $0 system ${COMPONENTS[*]}"; fi
    mkdir -p "$sbin" "$unitdir"
    for c in "${COMPONENTS[@]}"; do
        local f="${SYS_FILES[$c]}" u="${SYS_UNIT[$c]}"
        if [ "$REMOVE" = 1 ]; then
            ctl disable --now "$u" 2>/dev/null || true
            [ "$c" = lan ] && [ -z "$STAGE" ] && "$sbin/gb-lan.py" --down 2>/dev/null || true
            [ "$c" = share ] && share_bookmark remove "${SUDO_USER:-}"
            rm -f "$unitdir/$u" "$sbin/$f"
            say "removed $c"
            continue
        fi
        case "$f" in *.py) python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$HERE/system/$f" ;; *) bash -n "$HERE/system/$f" ;; esac
        install -D -m 755 "$HERE/system/$f" "$sbin/$f"
        install -D -m 644 "$HERE/system/units/$u" "$unitdir/$u"
        say "installed $c: $sbin/$f, $unitdir/$u"
        [ "$c" = share ] && share_bookmark add "${SUDO_USER:-}"
        if [ "$c" = firewall ] && [ -z "$STAGE" ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
            "$sbin/gb-firewall.sh" own "$SUDO_USER"     # so gb-network-trust can ask and record, no sudo needed
        fi
    done
    ctl daemon-reload
    if [ "$REMOVE" = 0 ]; then
        for c in "${COMPONENTS[@]}"; do ctl enable --now "${SYS_UNIT[$c]}"; done
        # the firewall watcher and the shared folder are safe to restart (they just re-apply), so a re-install replaces a
        # running old copy; lan/wifi are not restarted under a running container
        for c in "${COMPONENTS[@]}"; do case "$c" in firewall|share) ctl restart "${SYS_UNIT[$c]}" ;; esac; done
        # nor bt while GBOS has the adapter (a restart would pull it away); then the new copy starts at the next boot
        for c in "${COMPONENTS[@]}"; do
            [ "$c" = bt ] && [ -z "$STAGE" ] || continue
            if [ -z "$(ss -Htn state established '( sport = :6611 )' 2>/dev/null)" ]; then ctl try-restart "${SYS_UNIT[$c]}"
            else say "gb-bt-bridge is in use: restart it after stopping GBOS (sudo systemctl restart gb-bt-bridge), or reboot"; fi
        done
        say ""
        say "The container halves (gb-lan.sh, gb-wifi.sh, the apps) are installed by recipe/gbos-overlay.sh."
        say "Restart Waydroid afterwards so the container picks everything up."
    fi
}

# ---------------------------------------------------------------- phonehub (user)
USER_UNITS=(gb-hub-link gb-appcast gb-audio gb-discover gb-link-daemon gb-autostop gb-android-apps gb-phone-bridge gb-phone-files gb-network-trust)
# GNOME Integration: the same minus the units that only work with GBOS running
GBOS_ONLY_UNITS=(gb-hub-link gb-appcast gb-autostop gb-android-apps)
INTEGRATION=0

lock_field() {   # lock_field NAME COLUMN  (1-based, '|' separated)
    awk -F'|' -v n="$1" -v c="$2" '{gsub(/^ +| +$/, "", $1)} $1 == n {gsub(/^ +| +$/, "", $c); print $c; exit}' "$LOCK"
}

fetch_frida_server() {
    local url ver want size bin state
    url=$(lock_field frida_server 2); want=$(lock_field frida_server 4); size=$(lock_field frida_server 3)
    [ -n "$url" ] && [ -n "$want" ] || die "sources.lock has no frida_server entry"
    ver=$(basename "$url" | sed -E 's/frida-server-(.*)-android-x86_64\.xz/\1/')
    state="${GB_STATE:-${XDG_CACHE_HOME:-$HOME/.cache}/gbos}"
    bin="$state/frida-server-$ver-android-x86_64"
    printf '%s %s\n' "$ver" "$want" > "$PH/frida.sha256"      # appcast_up.sh checks a late download against this
    if [ -x "$bin" ]; then say "frida-server $ver already cached"; return 0; fi
    mkdir -p "$state"
    say "downloading frida-server $ver ($((size / 1048576)) MiB)"
    curl -fL --retry 3 --connect-timeout 15 -o "$bin.xz" "$url" || die "frida-server download failed"
    if [ "$(sha256sum "$bin.xz" | awk '{print $1}')" != "$want" ]; then
        rm -f "$bin.xz"; die "frida-server does not match the checksum pinned in sources.lock; refusing to use it"
    fi
    xz -d -f "$bin.xz" && chmod 755 "$bin"
    say "frida-server verified and cached: $bin"
}

do_phonehub() {
    PREFIX="${PREFIX:-${XDG_DATA_HOME:-$HOME/.local/share}/gbos}"
    local PH="$PREFIX/phonehub" udir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user" u
    if [ -n "$STAGE" ]; then PH="$STAGE/phonehub"; udir="$STAGE/units-user"; fi
    [ "$(id -u)" != 0 ] || [ -n "$STAGE" ] || die "run the phonehub part as your normal user, not root"

    if [ "$INTEGRATION" = 1 ]; then
        local keep=() g skip
        for u in "${USER_UNITS[@]}"; do
            skip=0; for g in "${GBOS_ONLY_UNITS[@]}"; do [ "$u" = "$g" ] && skip=1; done
            [ "$skip" = 1 ] || keep+=("$u")
        done
        USER_UNITS=("${keep[@]}")
    fi

    if [ "$REMOVE" = 1 ]; then
        for u in "${USER_UNITS[@]}"; do
            ctl --user disable --now "$u.service" 2>/dev/null || true
            rm -f "$udir/$u.service"
        done
        ctl --user daemon-reload
        say "services removed. Left in place (delete by hand if you want them gone): $PH, ~/.config/gbos, ~/.cache/gbos"
        return 0
    fi

    command -v adb >/dev/null || say "warning: adb not found. Install the adb package (docs/TUTORIAL-adb.md); the services need it."
    [ "$INTEGRATION" = 1 ] || command -v jdb >/dev/null || say "note: jdb not found (optional fallback for older images without native waydroid_lid; install default-jdk-headless if needed)."
    if [ -z "$STAGE" ] && [ "$INTEGRATION" = 0 ]; then
        python3 -c "import venv, ensurepip" 2>/dev/null || die "python3-venv is missing (Debian/Ubuntu: sudo apt install python3-venv)"
        command -v curl >/dev/null && command -v xz >/dev/null || die "curl and xz-utils are needed"
    fi

    mkdir -p "$PH"
    cp -a "$HERE/phonehub/." "$PH/"
    [ -L "$HERE/phonehub/injector/.venv" ] && [ ! -e "$PH/injector/.venv/bin/python" ] && rm -f "$PH/injector/.venv"
    rm -rf "$PH/units"
    find "$PH" -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
    chmod 755 "$PH"/*.sh "$PH"/*.py "$PH"/injector/phone_agent.sh "$PH"/injector/resolve_cds_names.py
    if [ -n "$WORK" ]; then                       # the folder `gbos-install.py prepare` built
        [ -d "$WORK" ] || die "no such folder: $WORK"
        [ -z "$TOUCH_JAR" ] && [ -f "$WORK/touch_injector/build/gb-touch.jar" ] && TOUCH_JAR="$WORK/touch_injector/build/gb-touch.jar"
        [ "$INTEGRATION" = 1 ] || for h in dbexec userrestrict wallset; do
            [ -f "$WORK/${h}_app/build/$h.apk" ] || die "$WORK/${h}_app/build/$h.apk is missing: run gbos-install.py prepare first"
            install -D -m 644 "$WORK/${h}_app/build/$h.apk" "$PH/helpers/$h.apk"
        done
    fi
    if [ -n "$TOUCH_JAR" ]; then
        [ -f "$TOUCH_JAR" ] || die "no such file: $TOUCH_JAR"
        install -D -m 644 "$TOUCH_JAR" "$PH/touch/gb-touch.jar"
    fi
    say "installed scripts to $PH"

    if [ "$INTEGRATION" = 1 ]; then
        say "GNOME Integration: no Python environment or frida-server needed (they are for the App Cast session in GBOS)"
        [ -f "$PH/touch/gb-touch.jar" ] || say "warning: no phone helper (gb-touch.jar): pass --work DIR from 'gbos-install.py prepare --gnome'"
    elif [ -z "$STAGE" ]; then
        if [ ! -x "$PH/injector/.venv/bin/python" ]; then
            # a link or half-made folder left by an older copy (the repo once carried a developer's .venv link)
            rm -rf "$PH/injector/.venv"
            say "creating the Python environment"
            python3 -m venv "$PH/injector/.venv"
        fi
        "$PH/injector/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$PH/requirements.txt"
        fetch_frida_server
    else
        say "  (stage) skipping venv, pip and the frida-server download"
        printf '%s %s\n' "$(lock_field frida_server 2 | sed -E 's/.*frida-server-(.*)-android-x86_64\.xz/\1/')" "$(lock_field frida_server 4)" > "$PH/frida.sha256"
    fi

    # The interpreter the services run under: GBOS_PYTHON, else /usr/bin/python3, else the python3 on PATH. NixOS has no
    # /usr/bin; there the Nix package (flake.nix, nixosModules.default) is the supported route and renders its own units.
    local PY="${GBOS_PYTHON:-}"
    [ -n "$PY" ] || { [ -x /usr/bin/python3 ] && PY=/usr/bin/python3; } || true
    [ -n "$PY" ] || PY="$(command -v python3 || true)"
    [ -n "$PY" ] || die "no python3 found (set GBOS_PYTHON)"
    mkdir -p "$udir"
    for u in "${USER_UNITS[@]}"; do
        sed -e "s#@PHONEHUB@#$PH#g" -e "s#@PYTHON@#$PY#g" "$HERE/phonehub/units/$u.service" > "$udir/$u.service"
    done
    say "installed ${#USER_UNITS[@]} user units to $udir"

    local cfg="${XDG_CONFIG_HOME:-$HOME/.config}/gbos/gbos.env"
    [ -n "$STAGE" ] && cfg="$STAGE/gbos.env"
    if [ ! -e "$cfg" ]; then install -D -m 600 "$HERE/config/gbos.env.example" "$cfg"; say "wrote $cfg (all defaults commented out)"; fi
    # The mode is recorded in gbos.env; a later full phonehub install turns it off again.
    sed -i '/^GB_INTEGRATION_ONLY=/d' "$cfg"
    if [ "$INTEGRATION" = 1 ]; then
        echo "GB_INTEGRATION_ONLY=1" >> "$cfg"
        say "recorded GNOME Integration mode in $cfg"
    fi

    ctl --user daemon-reload
    if [ "$START" = 1 ]; then
        for u in "${USER_UNITS[@]}"; do
            ctl --user enable "$u.service"
            ctl --user restart "$u.service"
        done
        if [ "$INTEGRATION" = 1 ]; then say "started. Status:  systemctl --user status gb-link-daemon gb-phone-bridge"
        else say "started. Status:  $PH/appcast_up.sh status"; fi
    else
        for u in "${USER_UNITS[@]}"; do ctl --user enable "$u.service"; done
        say "enabled but not started (--no-start). Start with:  systemctl --user start ${USER_UNITS[*]/%/.service}"
    fi
}

do_gnome_extension() {
    local uuid="gbos-phonehub@thewraith420"
    local src="$HERE/gnome-extension/$uuid"
    local ext_root="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions"
    [ -n "$STAGE" ] && ext_root="$STAGE/gnome-shell/extensions"
    local dst="$ext_root/$uuid"
    [ "$(id -u)" != 0 ] || [ -n "$STAGE" ] || die "run the gnome-extension part as your normal user, not root"

    if [ "$REMOVE" = 1 ]; then
        if [ -z "$STAGE" ] && command -v gnome-extensions >/dev/null; then
            gnome-extensions disable "$uuid" 2>/dev/null || true
        fi
        rm -rf "$dst"
        say "removed GNOME extension: $dst"
        return 0
    fi

    [ -d "$src" ] || die "missing GNOME extension source at $src"
    mkdir -p "$dst"
    install -D -m 644 "$src/metadata.json" "$dst/metadata.json"
    install -D -m 644 "$src/stylesheet.css" "$dst/stylesheet.css"
    install -D -m 644 "$src"/*.js -t "$dst"           # extension.js and the modules it imports
    install -D -m 644 "$src"/icons/*.svg -t "$dst/icons"
    say "installed GNOME extension to $dst"

    if [ -z "$STAGE" ] && [ "$START" = 1 ] && command -v gnome-extensions >/dev/null; then
        if gnome-extensions enable "$uuid" 2>/dev/null; then
            say "enabled GNOME extension $uuid"
        elif command -v gsettings >/dev/null; then
            # On Wayland the running shell only learns about a new extension at the next login, so "enable" fails;
            # putting it on the list GNOME loads at login has the same effect, one login later.
            local cur
            cur=$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || echo "@as []")
            case "$cur" in
                *"'$uuid'"*) ;;
                "@as []"|"[]") gsettings set org.gnome.shell enabled-extensions "['$uuid']" ;;
                *) gsettings set org.gnome.shell enabled-extensions "${cur%]}, '$uuid']" ;;
            esac
            say "GNOME extension $uuid will load at your next login: log out and back in"
        else
            say "note: could not enable $uuid automatically (log out/in, then run: gnome-extensions enable $uuid)"
        fi
    fi
}

case "$MODE" in
    system)          do_system ;;
    phonehub)        do_phonehub ;;
    integration)     INTEGRATION=1; do_phonehub ;;
    gnome-extension) do_gnome_extension ;;
    *) sed -n '2,28p' "$0"; exit 2 ;;
esac
