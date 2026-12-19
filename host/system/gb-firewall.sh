#!/usr/bin/env bash
# gb-firewall.sh: keep GBOS's phone-link ports closed on networks you haven't marked trusted.
#
# The phone link listens on the laptop's LAN address (re-arm 8091, notifications 8093, app list 8094, video
# 8098/8099, input 8100, audio 8101, discovery UDP 8096). On a café or hotel network, anyone there could reach them.
# This keeps them open only while the laptop is on a trusted network (home, work, the phone's own hotspot), by NetworkManager
# connection name, one per line in TRUSTED. Elsewhere the phone features pause, and nothing from that network reaches
# those ports. Loopback and the container's own bridges are never filtered.
#
#   gb-firewall.sh apply    set the rules for the networks connected now
#   gb-firewall.sh watch    apply, then re-apply on every NetworkManager change (the service runs this)
#   gb-firewall.sh off      remove the rules (ports open everywhere, as without this component)
#   gb-firewall.sh status   what it would do now, and why
#
# First run without TRUSTED: the networks connected at that moment are written to it as trusted.
#
# You don't edit TRUSTED by hand: the installer gives it to your user (gb-firewall.sh own USER), and gb-network-trust
# (Phone Hub) asks you with a notification whenever you join a network it hasn't seen, writing "Name" (trusted) or
# "!Name" (asked, not trusted) lines. The watcher re-applies within seconds of the file changing. Letting the desktop
# user write it gives nothing away: that user can already reach the phone link from this laptop.
#
#   gb-firewall.sh own USER   create TRUSTED if missing and make USER its owner (run by the installer, as root)
set -u

TRUSTED=${GB_FIREWALL_TRUSTED:-/etc/gbos/trusted-networks}
CHAIN=GBOS-GUARD
TCP_PORTS=8091,8093,8094,8098,8099,8100,8101
UDP_PORTS=8096
IPT="iptables -w"

log() { echo "[gb-firewall] $*"; }

# Active connection names, without loopback and bridges (the container's own links: waydroid0, lxcbr0).
active_networks() {
    local line name type
    nmcli -t -e no -f NAME,TYPE con show --active 2>/dev/null | while IFS= read -r line; do
        name=${line%:*}; type=${line##*:}           # a name may contain ':', the type never does
        case "$type" in loopback|bridge) continue ;; esac
        [ -n "$name" ] && printf '%s\n' "$name"
    done
}

is_trusted() {
    local n
    [ -f "$TRUSTED" ] || return 1
    while IFS= read -r n; do
        if grep -Fxq -- "$n" <(grep -v '^[[:space:]]*#' "$TRUSTED" | sed 's/[[:space:]]*$//'); then
            return 0
        fi
    done < <(active_networks)
    return 1
}

seed_trusted() {
    [ -f "$TRUSTED" ] && return
    mkdir -p "$(dirname "$TRUSTED")"
    {
        echo "# GBOS phone-link ports are open only on these NetworkManager connections (one name per line)."
        echo "# List names with: nmcli -t -f NAME con show"
        active_networks
    } > "$TRUSTED"
    chmod 644 "$TRUSTED"
    log "first run: trusted the networks connected now: $(active_networks | paste -sd, -)"
}

ensure_chain() {
    $IPT -N "$CHAIN" 2>/dev/null || true
    $IPT -C INPUT -j "$CHAIN" 2>/dev/null || $IPT -I INPUT 1 -j "$CHAIN"
}

apply() {
    seed_trusted
    ensure_chain
    $IPT -F "$CHAIN"
    $IPT -A "$CHAIN" -i lo -j RETURN
    $IPT -A "$CHAIN" -i waydroid0 -j RETURN
    $IPT -A "$CHAIN" -i lxcbr0 -j RETURN
    if is_trusted; then
        log "trusted network ($(active_networks | paste -sd, -)): phone-link ports open"
        return
    fi
    $IPT -A "$CHAIN" -p tcp -m multiport --dports "$TCP_PORTS" -j DROP
    $IPT -A "$CHAIN" -p udp -m multiport --dports "$UDP_PORTS" -j DROP
    log "untrusted network ($(active_networks | paste -sd, - | sed 's/^$/none/')): phone-link ports closed"
}

own() {
    local u="$1"
    id "$u" >/dev/null 2>&1 || { echo "no such user: $u" >&2; exit 2; }
    seed_trusted
    # drop placeholder lines like "<work network>" left from hand edits
    sed -i '/^[[:space:]]*<.*>[[:space:]]*$/d' "$TRUSTED"
    chown "$u" "$TRUSTED"
    chmod 644 "$TRUSTED"
    log "$TRUSTED now belongs to $u (gb-network-trust manages it)"
}

mtime() { stat -c %Y "$TRUSTED" 2>/dev/null || echo 0; }

off() {
    $IPT -D INPUT -j "$CHAIN" 2>/dev/null || true
    $IPT -F "$CHAIN" 2>/dev/null || true
    $IPT -X "$CHAIN" 2>/dev/null || true
    log "rules removed"
}

case "${1:-}" in
    apply) apply ;;
    off) off ;;
    status)
        echo "connected: $(active_networks | paste -sd, - | sed 's/^$/none/')"
        echo "trusted list ($TRUSTED): $( [ -f "$TRUSTED" ] && grep -v '^[[:space:]]*#' "$TRUSTED" | paste -sd, - || echo 'not created yet')"
        if is_trusted; then echo "-> ports open"; else echo "-> ports closed"; fi
        $IPT -S "$CHAIN" 2>/dev/null | sed 's/^/   /'
        ;;
    watch)
        apply
        seen=$(mtime)
        # Every connection change prints a line; re-apply after a short quiet spell (a switch prints several). Also
        # re-apply when the trusted list changes (no inotify tools assumed: look at its time every few seconds).
        nmcli monitor 2>/dev/null | while :; do
            if IFS= read -r -t 3 _; then
                while IFS= read -r -t 2 _; do :; done
                seen=$(mtime); apply
            elif [ $? -le 128 ]; then
                exit 1                          # nmcli went away: let systemd restart us
            elif [ "$(mtime)" != "$seen" ]; then
                seen=$(mtime); apply
            fi
        done
        ;;
    own) [ $# -ge 2 ] || { echo "usage: $0 own USER" >&2; exit 2; }; own "$2" ;;
    *) echo "usage: $0 apply|watch|off|status|own USER" >&2; exit 2 ;;
esac
