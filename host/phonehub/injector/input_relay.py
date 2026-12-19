#!/usr/bin/env python3
# input_relay.py — receive tap/swipe commands from feed_live (inside the GBOS container, via
# `adb reverse tcp:8100`) and replay them on the real Pixel.
# Protocol (newline-delimited text): "tap <x> <y>"  |  "swipe <x1> <y1> <x2> <y2> <ms>"  |  "key <code>"
#
# Two DELIVERY modes:
#   (default)             `adb -s <pixel> shell input …` — needs the Pixel's adb connected.
#   --phone-tcp IP PORT TOKEN
#                         send gestures to the phone (phone_agent.sh applies them), through the helper's TLS control
#                         channel; no adbd, so wireless debugging can be switched off. PORT is informational.
#
#   --phone-touch IP PORT TOKEN
#                         ALSO stream live finger events ("touch D|M|U <id> <x> <y>", "touch C") to the
#                         persistent touch injector on the phone (touch_injector/), over ONE kept-open
#                         TCP connection. Without it, or whenever the injector is unreachable, a
#                         finished gesture is replayed as tap/swipe exactly as before, so touch never
#                         stops working.
#
#   python3 input_relay.py <PIXEL_SERIAL> [--phone-tcp IP PORT TOKEN] [--phone-touch IP PORT TOKEN]
#   TOKEN "-" = the stored link token ($GB_STATE/agent-token): a token on the command line shows in `ps`.
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "lib"))
import gbos_env  # noqa: E402  shared runtime config: private run dir, container/LAN discovery
import gbos_files_tls  # noqa: E402  the TLS control channel to the phone helper
import os, select, socket, subprocess, sys, threading, time

_argv = list(sys.argv[1:])


def _token(arg):
    # "-": read the link token from its 0600 file. Any user on the laptop can read another's command line, so the
    # launchers pass "-"; a literal token (older launchers) still works.
    if arg != "-":
        return arg
    tok = gbos_env.agent_token()
    if not tok:
        sys.exit("input_relay: no stored link token (pair the phone first)")
    return tok


PHONE = None
if "--phone-tcp" in _argv:
    _i = _argv.index("--phone-tcp")
    PHONE = (_argv[_i + 1], int(_argv[_i + 2]), _token(_argv[_i + 3]))
    del _argv[_i:_i + 4]

TOUCH = None
if "--phone-touch" in _argv:
    _i = _argv.index("--phone-touch")
    TOUCH = (_argv[_i + 1], int(_argv[_i + 2]), _token(_argv[_i + 3]))
    del _argv[_i:_i + 4]

PIXEL = _argv[0] if _argv else ""
if not PIXEL:
    sys.exit("usage: input_relay.py <PIXEL_SERIAL|lan> [--phone-tcp IP PORT TOKEN|-] [--phone-touch IP PORT TOKEN|-]")
# GB_RELAY_BIND: the container reaches this socket on Waydroid's bridge (the default; `adb reverse` has been measured
# to accept connections and forward zero bytes after a while). It is plaintext and can drive the phone, so it is never
# bound to the LAN; GB_INPUT_ALLOW further limits who on the bridge may use it.
HOST = os.environ.get("GB_RELAY_BIND", gbos_env.BRIDGE_IP)
ALLOW = [a for a in os.environ.get("GB_INPUT_ALLOW", "").split(",") if a]
PORT = 8100
CAST_STATE = os.environ.get("GB_CAST_STATE", gbos_env.run_path("gb-appcast-cast-active"))
_psock = None


def cast_active():
    return os.path.exists(CAST_STATE)


def phone_send(line):
    """Hand one already-validated protocol line to the phone's gesture agent, through the helper's TLS control
    channel. Connects per gesture: this is the path for the occasional tap, key or launch, not for live fingers."""
    err = None
    for _ in range(4):
        try:
            with gbos_files_tls.control_connect(PHONE[0], PHONE[2], timeout=2) as s:
                s.sendall(f"{PHONE[2]} gesture {line}\n".encode())
                data = b""
                while b"\n" not in data:
                    chunk = s.recv(64)
                    if not chunk:
                        break
                    data += chunk
            if data.strip() == b"gesture ok":
                return
            err = "the gesture agent is not running (re-arm on the phone)"
        except OSError as e:
            err = e
        time.sleep(0.15)
    print("phone input err:", err, flush=True)


_tlock = threading.Lock()
_tsock = None
_tdown_until = 0.0        # after a failed connect, don't stall every finger event retrying
_tlast_ok = 0.0           # monotonic time of last successful write on _tsock
_tkey_ok = False          # True once ping handshake confirms "key" verb support in gb-touch.jar
_tscroll_ok = False       # True once ping handshake confirms "scroll" verb support in gb-touch.jar
_tkey_logged = False
_tkey_fallback_warned = False
_last_scroll_fallback = 0.0
_MOD_KEYS = {57, 58, 59, 60, 113, 114, 115, 116, 143}
_gest = {}                # finger id -> [x0, y0, t0, live_ok] for the tap/swipe fallback


def _close_tsock_locked():
    global _tsock, _tkey_ok, _tscroll_ok, _tlast_ok
    if _tsock is not None:
        try:
            _tsock.close()
        except OSError:
            pass
        _tsock = None
    _tkey_ok = False
    _tscroll_ok = False
    _tlast_ok = 0.0


def _cast_watcher():
    """Disconnect live touch immediately when casting stops, and clear backoff when it resumes."""
    global _tdown_until
    was = cast_active()
    while True:
        time.sleep(0.25)
        now = cast_active()
        if not now:
            disconnected = False
            with _tlock:
                if _tsock is not None:
                    _close_tsock_locked()
                    disconnected = True
                _gest.clear()
            if disconnected or was:
                print("cast stopped — disconnected touch injector", flush=True)
        elif not was:
            with _tlock:
                _tdown_until = 0.0
            print("cast active — touch forwarding enabled", flush=True)
        was = now


def _enable_keepalive(sock):
    """Detect half-open Wi-Fi drops in ~11 s instead of letting writes hang after walk-away."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 5)
        if hasattr(socket, "TCP_KEEPINTVL"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 2)
        if hasattr(socket, "TCP_KEEPCNT"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    except OSError:
        pass


def _drain_tsock_locked():
    """Discard unread replies (e.g. 'cast size' status lines) so Recv-Q never fills and stalls gb-touch.jar."""
    if _tsock is not None and not gbos_files_tls.drain(_tsock):
        _close_tsock_locked()


def _ensure_touch_locked():
    """Keep one persistent connection to gb-touch.jar while cast is active. Caller holds _tlock."""
    global _tsock, _tdown_until, _tkey_ok, _tscroll_ok, _tlast_ok
    if not cast_active() or TOUCH is None or time.time() < _tdown_until:
        return False
    # Skip per-event select() + MSG_PEEK while actively streaming (< 1 s since last ok write).
    if _tsock is not None:
        if (time.monotonic() - _tlast_ok) < 1.0 or gbos_files_tls.drain(_tsock):
            return True
        _close_tsock_locked()
    for _ in range(2):
        try:
            _tsock = gbos_files_tls.control_connect(TOUCH[0], TOUCH[2], timeout=1.0)
            _enable_keepalive(_tsock)
            _tsock.settimeout(0.4)
            _tsock.sendall((TOUCH[2] + " ping\n").encode())
            reply = b""
            try:
                while b"\n" not in reply and len(reply) < 128:
                    chunk = _tsock.recv(128)
                    if not chunk:
                        break
                    reply += chunk
            except OSError:
                pass
            _tsock.settimeout(1.0)
            _tkey_ok = (b"key" in reply)
            _tscroll_ok = (b"scroll" in reply)
            _tlast_ok = time.monotonic()
            print(
                f"touch injector connected (keys={'yes' if _tkey_ok else 'no'} "
                f"scroll={'yes' if _tscroll_ok else 'no'})",
                flush=True,
            )
            return True
        except OSError:
            _close_tsock_locked()
    _tdown_until = time.time() + 3.0
    print("touch injector unreachable — falling back to tap/swipe for 3 s", flush=True)
    return False


def _ensure_touch():
    with _tlock:
        return _ensure_touch_locked()


def touch_send_batch(rest_lines):
    """Send one or more validated touch/key lines in a single TCP write."""
    global _tdown_until, _tlast_ok
    if not rest_lines or not cast_active():
        return False
    tok = TOUCH[2]
    data = "".join(f"{tok} {line}\n" for line in rest_lines).encode()
    with _tlock:
        if not _ensure_touch_locked():
            return False
        for _ in range(2):
            try:
                if not _ensure_touch_locked():
                    return False
                _drain_tsock_locked()
                if _tsock is None:
                    continue
                _tsock.sendall(data)
                _tlast_ok = time.monotonic()
                return True
            except OSError:
                _close_tsock_locked()
        _tdown_until = time.time() + 3.0
    print("touch injector unreachable — falling back to tap/swipe for 3 s", flush=True)
    return False


_density = None


def gbos_density():
    """GBOS's screen density (dpi), asked once (`wm density`: the override if set, else the physical value)."""
    global _density
    if _density is None:
        _density = 180
        try:
            out = subprocess.run(["adb", "-s", gbos_env.container(), "shell", "wm", "density"],
                                 capture_output=True, text=True, timeout=5).stdout
            nums = [int(t) for t in out.replace(":", " ").split() if t.isdigit()]
            if nums:
                _density = nums[-1]
        except Exception as e:
            print("density query failed (using 180):", e, flush=True)
    return _density


def vscreen_mode():
    """Return 'desktop', 'display', or None depending on ShellCast's active Offstage mode."""
    if TOUCH is None:
        return None
    try:
        with gbos_files_tls.control_connect(TOUCH[0], TOUCH[2], timeout=1.5) as s:
            s.sendall(f"{TOUCH[2]} cast status\n".encode())
            data = b""
            while b"\n" not in data:
                chunk = s.recv(256)
                if not chunk:
                    break
                data += chunk
        rep = data.decode("utf-8", "replace")
        if "vscreen=desktop" in rep:
            return "desktop"
        if "vscreen=display" in rep:
            return "display"
        return None
    except OSError:
        return None


def vscreen_streaming():
    """True while the phone's cast helper streams any Offstage display (single-app or desktop)."""
    return vscreen_mode() is not None


def close_cast_window():
    """Close the App Cast window in the container: remove its task (each desktop window is a root task)."""
    cmd = ("id=$(dumpsys activity activities | grep -m1 -o '#[0-9]* type=standard A=[0-9]*:[.]appCastActivity'"
           " | cut -c2- | cut -d' ' -f1); [ -n \"$id\" ] && am stack remove $id")
    try:
        subprocess.Popen(["adb", "-s", gbos_env.container(), "shell", cmd],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print("close cast window err:", e, flush=True)


def touch_send(rest):
    """Send one live-touch/key line to the injector. Persistent connection, TCP_NODELAY, no per-event
    connect. Returns False if it could not be delivered (caller falls back)."""
    return touch_send_batch([rest])


def handle_keyev(p):
    """p = ['keyev', 'C'] | ['keyev', action, keyCode, metaState, repeat]."""
    global _tkey_logged, _tkey_fallback_warned
    if not cast_active():
        return
    if len(p) >= 2 and p[1] == "C":
        if _tkey_ok:
            touch_send("KC")
        return
    if len(p) < 5:
        return
    try:
        action, code, meta, rep = int(p[1]), int(p[2]), int(p[3]), int(p[4])
    except ValueError:
        return
    if action not in (0, 1) or code <= 0:
        return
    if TOUCH is not None and _ensure_touch() and _tkey_ok:
        if touch_send(f"K {action} {code} {meta} {rep}"):
            if not _tkey_logged:
                _tkey_logged = True
                print("live key forwarding active", flush=True)
            return
    if action == 0 and rep == 0 and code not in _MOD_KEYS:
        if not _tkey_fallback_warned:
            _tkey_fallback_warned = True
            print("touch injector lacks live key support — using phone_agent key fallback until Re-arm upgrades gb-touch.jar", flush=True)
        if PHONE is not None:
            phone_send(f"key {code}")
        else:
            run(["keyevent", str(code)])


def _scroll_swipe_fallback(sx, sy, vs, hs):
    global _last_scroll_fallback
    now = time.monotonic()
    if now - _last_scroll_fallback < 0.18:
        return
    _last_scroll_fallback = now
    cx = int(max(250, min(830, round(sx))))
    cy = int(max(450, min(1950, round(sy))))
    if abs(vs) >= abs(hs):
        dist = int(min(850, max(350, round(550 * abs(vs)))))
        ey = cy - dist if vs > 0 else cy + dist
        ey = int(max(250, min(2150, ey)))
        handle(f"swipe {cx} {cy} {cx} {ey} 120")
    else:
        hsy = int(max(600, min(1800, cy)))
        if hs < 0:
            handle(f"swipe 880 {hsy} 180 {hsy} 140")
        else:
            handle(f"swipe 180 {hsy} 880 {hsy} 140")


def handle_touch(p):
    """p = ["touch", verb, ...]. Live path first; if the gesture could not be streamed end to end,
    replay it on release as tap/swipe (the pre-injector behaviour)."""
    if not cast_active():
        with _tlock:
            _gest.clear()
        return
    verb = p[1] if len(p) > 1 else ""
    if verb == "C":
        touch_send("C")
        with _tlock:
            _gest.clear()
        return
    if verb == "S" and len(p) >= 6:
        try:
            sx, sy, vs, hs = float(p[2]), float(p[3]), float(p[4]), float(p[5])
        except ValueError:
            return
        if TOUCH is not None and _ensure_touch() and _tscroll_ok:
            if touch_send(f"S {sx} {sy} {vs} {hs}"):
                return
        _scroll_swipe_fallback(sx, sy, vs, hs)
        return
    if len(p) < 5 or verb not in ("D", "M", "U"):
        return
    fid = p[2]
    try:
        x, y = float(p[3]), float(p[4])
    except ValueError:
        return
    ok = touch_send(" ".join(p[1:]))
    if verb == "D":
        with _tlock:
            _gest[fid] = [x, y, time.time(), ok]
        print(f"touch D{fid} {int(x)},{int(y)} live={ok}", flush=True)
    elif verb == "U":
        with _tlock:
            g = _gest.pop(fid, None)
        print(f"touch U{fid} {int(x)},{int(y)} live={ok}", flush=True)
        if g and fid == "0" and not (ok and g[3]):
            x0, y0, t0 = g[0], g[1], g[2]
            if ((x - x0) ** 2 + (y - y0) ** 2) ** 0.5 < 18:
                handle(f"tap {int(x0)} {int(y0)}")
            else:
                dur = int(min(350, max(160, (time.time() - t0) * 600)))
                handle(f"swipe {int(x0)} {int(y0)} {int(x)} {int(y)} {dur}")


def run(args):
    try:
        subprocess.Popen(["adb", "-s", PIXEL, "shell", "input"] + args,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print("input err:", e, flush=True)

def handle_winsize(p):
    """The cast window's content size (feed_live). The phone helper shapes an Offstage app's virtual display to it,
    at GBOS's own density, so the app lays out for this window (ignored while mirroring the phone). Not input, so it
    is forwarded even while the cast reads as off: MEASURED 2026-11-28, sizes sent during the moment a stream
    reconnects were dropped and the phone kept a maximized size for a small window."""
    try:
        w, h = int(p[1]), int(p[2])
    except (ValueError, IndexError):
        return
    if TOUCH is not None and _ensure_touch():
        touch_send(f"cast size {w} {h} {gbos_density()}")


# Requests that aren't live input. They pass even while the cast reads as off: the phone's video idles when no window is
# open, so a newly opened window's launch / Open / notification request arrives before the stream resumes.
_ALWAYS = ("launch", "opennotif", "key", "swipehome", "mirror", "desktop", "desktop_home", "desktop_shade", "tablet")
_LIVE_KEYS = {"KEYCODE_BACK": 4, "KEYCODE_APP_SWITCH": 187, "KEYCODE_HOME": 3}


def handle(line):
    if line.startswith("winsize "):
        handle_winsize(line.split())
        return
    if not cast_active() and line.split(" ", 1)[0] not in _ALWAYS:
        return
    p = line.split()
    if not p: return
    if p[0] == "touch":
        handle_touch(p)
        return
    if p[0] == "keyev":
        handle_keyev(p)
        return
    if p[0] == "swipehome":
        # Swipe-up-for-home in a cast window.
        # - Single-app Offstage: no home there (black), so close the cast window.
        # - Desktop Mode: bring SecondaryDisplayLauncher to front on the Desktop virtual display.
        # - Mirror Phone: press Home on the physical phone.
        mode = vscreen_mode()
        if mode == "display":
            print("swipe home on an Offstage window -> closing the cast window", flush=True)
            close_cast_window()
            return
        if mode == "desktop":
            if PHONE is not None:
                print("desktop_home", flush=True)
                phone_send("desktop_home")
            return
        line, p = "key KEYCODE_HOME", ["key", "KEYCODE_HOME"]
    if p[0] == "key" and len(p) >= 2 and p[1] in _LIVE_KEYS:
        code = _LIVE_KEYS[p[1]]
        if p[1] == "KEYCODE_HOME" and vscreen_mode() == "desktop":
            if PHONE is not None:
                print("desktop_home", flush=True)
                phone_send("desktop_home")
            return
        use_live = (p[1] != "KEYCODE_HOME") or (vscreen_mode() != "display")
        if use_live and TOUCH is not None and _ensure_touch() and _tkey_ok:
            if touch_send_batch([f"K 0 {code} 0 0", f"K 1 {code} 0 0"]):
                print(f"key {p[1]} (live)", flush=True)
                return
    if PHONE is not None:
        print(line, flush=True)
        phone_send(line)
        return
    if p[0] == "tap" and len(p) >= 3:
        print(f"tap {p[1]},{p[2]}", flush=True); run(["tap", p[1], p[2]])
    elif p[0] == "swipe" and len(p) >= 5:
        dur = p[5] if len(p) >= 6 else "150"
        print(f"swipe {p[1]},{p[2]}->{p[3]},{p[4]} {dur}ms", flush=True)
        run(["swipe", p[1], p[2], p[3], p[4], dur])
    elif p[0] == "key" and len(p) >= 2:
        print(f"key {p[1]}", flush=True); run(["keyevent", p[1]])
    elif p[0] == "launch" and len(p) >= 2:
        pkg = p[1]
        print(f"launch {pkg}", flush=True)
        try:
            subprocess.Popen(
                ["adb", "-s", PIXEL, "shell", f"input keyevent KEYCODE_WAKEUP; monkey -p {pkg} -c android.intent.category.LAUNCHER 1"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except Exception as e:
            print("launch err:", e, flush=True)

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
gbos_env.bind_when_ready(srv, (HOST, PORT), "input_relay"); srv.listen(1)
threading.Thread(target=_cast_watcher, daemon=True, name="gb-cast-watch").start()
print(f"input_relay listening {HOST}:{PORT} -> "
      f"{'phone agent ' + str(PHONE[:2]) if PHONE else 'Pixel ' + PIXEL}"
      f"{' + live touch ' + str(TOUCH[:2]) if TOUCH else ''}", flush=True)
_ignored_logged = False
while True:
    conn, addr = srv.accept()
    if ALLOW and addr[0] not in ALLOW:
        print("refused input client from", addr, flush=True)
        conn.close()
        continue
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    print("input client connected:", addr, flush=True)
    buf = b""
    try:
        while True:
            b = conn.recv(4096)
            if not b: break
            buf += b
            touch_batch = []
            while b"\n" in buf:
                line_b, buf = buf.split(b"\n", 1)
                line = line_b.decode("utf-8", "replace").strip()
                if line.startswith("winsize "):
                    handle_winsize(line.split())
                    continue
                if not cast_active() and line.split(" ", 1)[0] in _ALWAYS:
                    handle(line)
                    continue
                if not cast_active():
                    touch_batch.clear()
                    with _tlock:
                        if _tsock is not None:
                            _close_tsock_locked()
                        _gest.clear()
                    if not _ignored_logged:
                        print("cast is off — ignoring input until cast resumes", flush=True)
                        _ignored_logged = True
                    continue
                _ignored_logged = False
                parts = line.split()
                if (len(parts) >= 5 and parts[0] == "touch" and parts[1] == "M"
                        and TOUCH is not None):
                    touch_batch.append(" ".join(parts[1:]))
                    continue
                if touch_batch:
                    touch_send_batch(touch_batch)
                    touch_batch.clear()
                handle(line)
            if touch_batch:
                touch_send_batch(touch_batch)
    except OSError:
        pass
    finally:
        conn.close()
        print("input client disconnected", flush=True)
