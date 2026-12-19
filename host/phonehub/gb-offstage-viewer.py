#!/usr/bin/env python3
"""gb-offstage-viewer.py — Native GTK4 + GStreamer viewer for standalone Offstage apps.

Receives an H.264 stream pushed by OffstageStream (`gb-touch.jar`) on a local TCP port and
renders it via `appsrc ! h264parse ! avdec_h264 ! videoconvert ! gtk4paintablesink` inside a
resizable GTK4 window, while Display 0 Mirror Mode stays open in its own portrait window.

Also maintains a single-instance Unix control socket at `$GB_RUN/gb-offstage-viewer.sock`
accepting `SWITCH <pkg>` and `HOME` so tapping another app on the Portrait Mirror screen
switches the active Offstage window in place instead of spawning duplicates.
"""
import argparse
import collections
import hashlib
import json
import math
import os
import re
import signal
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import gbos_env  # noqa: E402
import gbos_files_tls  # noqa: E402  the TLS control channel to the phone helper

import gi
gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gst, Gtk  # noqa: E402

Gst.init(None)

DEFAULT_TOKEN = "gbos-cast-v1"
OFFSTAGE_DIR = gbos_env.run_path("offstage")
OFFSTAGE_MAX = 4            # = OffstageStream.MAX_SESSIONS in the phone helper (the phone's limit: every PC's windows count)
# Apps whose windows get two-finger scrolls as a finger swipe instead of a mouse wheel; more can be listed, one package
# per line, in TOUCH_SCROLL_APPS_FILE. Chrome: pages turned an up/down wheel into carousel movement even with no
# sideways travel (FOUND 2026-12-03), which a finger, as on the phone itself, does not.
DEFAULT_TOUCH_SCROLL_APPS = frozenset({"com.bestbuy.android", "com.android.chrome"})

# Two-finger touchpad swipes become a finger on the phone (Mirror, and the apps above). The finger used to go down
# exactly under the cursor, so a swipe only worked with the cursor parked where it had room to travel, and Back only at
# the window's very edge. Now the finger waits until the swipe's direction is known and is then placed with room to
# travel that way; in Mirror a quick horizontal flick is Back, sent from the matching edge.
SWIPE_AXIS_PX = 10.0        # stream px of travel before the swipe's direction is decided
SWIPE_FLICK_S = 0.20        # Mirror: fingers lifted within this of the start make a flick (Back)
SWIPE_BACK_MIN_PX = 24.0    # ... if it travelled at least this far sideways (stream px)
SWIPE_EDGE_MARGIN = 0.08    # a placed finger stays this far (fraction of the width) from the sides: Back's strips
# Two-finger scrolling sent to the phone as a mouse wheel (app and Desktop windows) is held to one direction per gesture.
# No finger moves dead straight, and the wheel carries both axes: the sideways drift of an up/down scroll moved
# whatever side-scrolls under the cursor (FOUND 2026-12-03: carousels in Chrome).
WHEEL_AXIS_PX = 6.0         # touchpad travel before the gesture's direction is decided
WHEEL_SIDEWAYS_RATIO = 1.3  # sideways only if it clearly beats up/down, which is what people mostly mean
WHEEL_GAP_S = 0.25          # a pause this long starts a new gesture, in case no scroll-end arrives


class ScrollAxisLock:
    """Feed touchpad deltas; get back deltas along the gesture's one direction (nothing until it is decided)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.axis = None
        self.acc = [0.0, 0.0]
        self.last = 0.0

    def _pick(self):
        return "h" if abs(self.acc[0]) > abs(self.acc[1]) * WHEEL_SIDEWAYS_RATIO else "v"

    def feed(self, dx, dy, now):
        if now - self.last > WHEEL_GAP_S:
            self.reset()
        self.last = now
        if self.axis is None:
            self.acc[0] += dx
            self.acc[1] += dy
            if math.hypot(*self.acc) < WHEEL_AXIS_PX:
                return (0.0, 0.0)
            self.axis = self._pick()
            dx, dy = self.acc
        return (dx, 0.0) if self.axis == "h" else (0.0, dy)

    def end(self):
        """Fingers lifted: what a gesture too short to be decided had gathered, along its direction."""
        out = (0.0, 0.0)
        if self.axis is None and any(self.acc):
            out = (self.acc[0], 0.0) if self._pick() == "h" else (0.0, self.acc[1])
        self.reset()
        return out


TOUCH_SCROLL_APPS_FILE = os.path.join(gbos_env.STATE, "touch-scroll-apps")


def load_touch_scroll_apps():
    """Return packages that translate touchpad surface scrolls into touch drags."""
    apps = set(DEFAULT_TOUCH_SCROLL_APPS)
    try:
        with open(TOUCH_SCROLL_APPS_FILE) as f:
            for line in f:
                pkg = line.split("#", 1)[0].strip()
                if pkg:
                    apps.add(pkg)
    except OSError:
        pass
    return frozenset(apps)


_PHONE_BADGE_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
<circle cx="32" cy="32" r="30" fill="#3584e4" stroke="#ffffff" stroke-width="4"/>
<rect x="22" y="13" width="20" height="38" rx="4" fill="none" stroke="#ffffff" stroke-width="4"/>
<line x1="29" y1="44" x2="35" y2="44" stroke="#ffffff" stroke-width="4" stroke-linecap="round"/>
</svg>"""

_DESKTOP_BADGE_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
<circle cx="32" cy="32" r="30" fill="#3584e4" stroke="#ffffff" stroke-width="4"/>
<rect x="14" y="18" width="36" height="24" rx="3" fill="none" stroke="#ffffff" stroke-width="3.5"/>
<line x1="25" y1="47" x2="39" y2="47" stroke="#ffffff" stroke-width="3.5" stroke-linecap="round"/>
<line x1="32" y1="42" x2="32" y2="47" stroke="#ffffff" stroke-width="3.5"/>
</svg>"""


def session_id_for(raw):
    """Return a filesystem- and token-safe session id capped at <=50 chars for AF_UNIX paths."""
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", (raw or "").strip()) or "default"
    if len(clean) <= 50:
        return clean
    digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:8]
    return f"{clean[:40]}-{digest}"


def desktop_app_id(sid):
    """Return a valid Gio/GTK application_id unique to this Offstage session."""
    return f"com.gbos.offstage.app_{re.sub(r'[^A-Za-z0-9_]', '_', session_id_for(sid))}"


def ensure_badged_icon(pkg, mode="app"):
    """Composite the synced phone app icon with a blue phone badge (or mode badge) into a cached 128x128 PNG."""
    icon_dir = os.path.join(gbos_env.STATE, "offstage-icons")
    os.makedirs(icon_dir, exist_ok=True)
    safe_name = "mirror" if mode == "mirror" else ("desktop" if mode == "desktop" else (re.sub(r"[^A-Za-z0-9._-]", "_", pkg or "default") or "default"))
    out_path = os.path.join(icon_dir, f"{safe_name}.png")
    apps_dir = os.environ.get("GB_APPS_DIR") or os.path.join(gbos_env.STATE, "apps")
    src_path = os.path.join(apps_dir, "icons", f"{pkg}.png") if (mode == "app" and pkg) else ""
    if os.path.exists(out_path) and (not src_path or not os.path.exists(src_path) or os.path.getmtime(out_path) >= os.path.getmtime(src_path)):
        return out_path
    size = 128
    canvas = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, size, size)
    canvas.fill(0x00000000)
    has_app_icon = False
    if src_path and os.path.exists(src_path):
        try:
            app_pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(src_path, size, size, True)
            app_pb.composite(canvas, 0, 0, size, size, 0, 0, 1, 1, GdkPixbuf.InterpType.BILINEAR, 255)
            has_app_icon = True
        except Exception:
            pass
    badge_svg = _DESKTOP_BADGE_SVG if mode == "desktop" else _PHONE_BADGE_SVG
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    bsize = 52 if has_app_icon else 104
    loader.set_size(bsize, bsize)
    loader.write(badge_svg)
    loader.close()
    badge = loader.get_pixbuf()
    off = (size - bsize) if has_app_icon else ((size - bsize) // 2)
    badge.composite(canvas, off, off, bsize, bsize, off, off, 1, 1, GdkPixbuf.InterpType.BILINEAR, 255)
    tmp = out_path + ".tmp"
    canvas.savev(tmp, "png", [], [])
    os.replace(tmp, out_path)
    return out_path


def ensure_desktop_entry(pkg, sid, mode="app"):
    """Write a NoDisplay=true .desktop file matching application_id so GNOME shows the app's taskbar icon."""
    app_id = desktop_app_id(sid)
    label = app_label(pkg, mode).replace("\n", " ")
    icon_path = ensure_badged_icon(pkg, mode)
    opener = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gb-continue-open")
    exec_cmd = f"{opener} {pkg}" if pkg and re.fullmatch(r"[A-Za-z0-9._-]{1,256}", pkg) else opener
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    apps_dir = os.path.join(data_home, "applications")
    os.makedirs(apps_dir, exist_ok=True)
    desktop_path = os.path.join(apps_dir, f"{app_id}.desktop")
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={label}\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_path}\n"
        f"StartupWMClass={app_id}\n"
        "NoDisplay=true\n"
        "StartupNotify=false\n"
    )
    try:
        if os.path.exists(desktop_path) and open(desktop_path).read() == content:
            return app_id, False
    except OSError:
        pass
    tmp = desktop_path + ".tmp"
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, desktop_path)
    return app_id, True

# Android KeyEvent constants (verified against android.view.KeyEvent).
META_SHIFT_ON = 1
META_ALT_ON = 2
META_CTRL_ON = 4096

KEY_SPECIAL = {
    Gdk.KEY_Return: (66, 0),
    Gdk.KEY_KP_Enter: (66, 0),
    Gdk.KEY_BackSpace: (67, 0),
    Gdk.KEY_Delete: (112, 0),
    Gdk.KEY_KP_Delete: (112, 0),
    Gdk.KEY_Tab: (61, 0),
    Gdk.KEY_ISO_Left_Tab: (61, META_SHIFT_ON),
    Gdk.KEY_Escape: (111, 0),
    Gdk.KEY_space: (62, 0),
    Gdk.KEY_Up: (19, 0),
    Gdk.KEY_Down: (20, 0),
    Gdk.KEY_Left: (21, 0),
    Gdk.KEY_Right: (22, 0),
    Gdk.KEY_Home: (122, 0),
    Gdk.KEY_End: (123, 0),
    Gdk.KEY_Page_Up: (92, 0),
    Gdk.KEY_Page_Down: (93, 0),
}

CHAR_TO_KEY = {
    ",": (55, 0), "<": (55, META_SHIFT_ON),
    ".": (56, 0), ">": (56, META_SHIFT_ON),
    "-": (69, 0), "_": (69, META_SHIFT_ON),
    "=": (70, 0), "+": (70, META_SHIFT_ON),
    "[": (71, 0), "{": (71, META_SHIFT_ON),
    "]": (72, 0), "}": (72, META_SHIFT_ON),
    "\\": (73, 0), "|": (73, META_SHIFT_ON),
    ";": (74, 0), ":": (74, META_SHIFT_ON),
    "'": (75, 0), "\"": (75, META_SHIFT_ON),
    "/": (76, 0), "?": (76, META_SHIFT_ON),
    "`": (68, 0), "~": (68, META_SHIFT_ON),
    "!": (8, META_SHIFT_ON),
    "@": (9, META_SHIFT_ON),
    "#": (10, META_SHIFT_ON),
    "$": (11, META_SHIFT_ON),
    "%": (12, META_SHIFT_ON),
    "^": (13, META_SHIFT_ON),
    "&": (14, META_SHIFT_ON),
    "*": (15, META_SHIFT_ON),
    "(": (16, META_SHIFT_ON),
    ")": (7, META_SHIFT_ON),
}
for _i in range(10):
    CHAR_TO_KEY[str(_i)] = (7 + _i, 0)
for _i in range(26):
    _lo = chr(ord("a") + _i)
    _hi = chr(ord("A") + _i)
    CHAR_TO_KEY[_lo] = (29 + _i, 0)
    CHAR_TO_KEY[_hi] = (29 + _i, META_SHIFT_ON)


def map_keyval(keyval, gdk_state):
    """Return (android_keycode, android_meta_state) for a GDK keyval + modifier mask, or None."""
    if gdk_state & Gdk.ModifierType.SUPER_MASK:
        return None
    meta = 0
    if gdk_state & Gdk.ModifierType.SHIFT_MASK:
        meta |= META_SHIFT_ON
    if gdk_state & Gdk.ModifierType.ALT_MASK:
        meta |= META_ALT_ON
    if gdk_state & Gdk.ModifierType.CONTROL_MASK:
        meta |= META_CTRL_ON

    if keyval in KEY_SPECIAL:
        code, extra = KEY_SPECIAL[keyval]
        return code, meta | extra

    if Gdk.KEY_KP_0 <= keyval <= Gdk.KEY_KP_9:
        return 7 + (keyval - Gdk.KEY_KP_0), meta

    uni = Gdk.keyval_to_unicode(keyval)
    if uni:
        ch = chr(uni)
        if ch in CHAR_TO_KEY:
            code, ch_meta = CHAR_TO_KEY[ch]
            return code, meta | ch_meta
        if "a" <= ch.lower() <= "z":
            return 29 + (ord(ch.lower()) - ord("a")), meta
    return None


def map_coords(wx, wy, alloc_w, alloc_h, vid_w, vid_h, clamp=False):
    """Map Gtk.Picture widget coordinates onto stream pixel coordinates under ContentFit.CONTAIN."""
    if alloc_w <= 0 or alloc_h <= 0 or vid_w <= 0 or vid_h <= 0:
        return None
    scale = min(alloc_w / float(vid_w), alloc_h / float(vid_h))
    disp_w = vid_w * scale
    disp_h = vid_h * scale
    off_x = (alloc_w - disp_w) * 0.5
    off_y = (alloc_h - disp_h) * 0.5
    rx = wx - off_x
    ry = wy - off_y
    if clamp:
        rx = max(0.0, min(disp_w, rx))
        ry = max(0.0, min(disp_h, ry))
    elif rx < 0 or ry < 0 or rx > disp_w or ry > disp_h:
        return None
    px = max(0.0, min(vid_w - 1.0, (rx / disp_w) * vid_w))
    py = max(0.0, min(vid_h - 1.0, (ry / disp_h) * vid_h))
    return round(px, 1), round(py, 1)


def read_phone_creds():
    """Return (phone_ip, token, host_lan_ip) for the paired Pixel, or ('', '', '')."""
    ip = ""
    for path in (gbos_env.run_path("gb-appcast-phone-ip"), os.path.join(gbos_env.STATE, "phone-ip")):
        try:
            v = open(path).read().strip()
            if v:
                ip = v
                break
        except OSError:
            pass
    tok = ""
    try:
        tok = open(os.path.join(gbos_env.STATE, "agent-token")).read().strip()
    except OSError:
        pass
    host_ip = ""
    if ip:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((ip, gbos_files_tls.PHONE_TLS_PORT))
                host_ip = s.getsockname()[0]
        except OSError:
            pass
    return ip, tok, host_ip


def app_label(pkg, mode="app"):
    """Resolve human-readable window title from mode or synced apps.json."""
    if mode == "mirror":
        return "Phone Mirror"
    if mode == "desktop":
        return "Phone Desktop"
    if not pkg:
        return "Offstage App"
    apps_dir = os.environ.get("GB_APPS_DIR") or os.path.join(gbos_env.STATE, "apps")
    try:
        items = json.load(open(os.path.join(apps_dir, "apps.json")))
        for item in items:
            if item.get("pkg") == pkg and item.get("label"):
                return item["label"]
    except (OSError, ValueError):
        pass
    return pkg


def _coalesce_touch_queue(q, rest):
    """Append an input command to deque q, replacing a trailing queued 'M 0 ' move in-place."""
    if rest.startswith("M 0 ") and q and q[-1].startswith("M 0 "):
        q[-1] = rest
    else:
        q.append(rest)


class TouchConn:
    """Persistent TCP client to the Pixel's gb-touch.jar helper with explicit target routing."""

    def __init__(self, phone_ip, token, target):
        self.phone_ip = phone_ip
        self.token = token
        self.target = target
        self._lock = threading.Lock()
        self._sock = None
        self._cv = threading.Condition()
        self._q = collections.deque()
        self._sending_async = False
        self._closed = False
        self._worker = None

    def _connect_locked(self):
        if not self.phone_ip or not self.token:
            return None
        if self._sock is not None:
            return self._sock
        try:
            s = gbos_files_tls.control_connect(self.phone_ip, self.token, timeout=2.0)
            if self.target:
                s.sendall(f"{self.token} target {self.target}\n".encode())
                buf = b""
                while b"\n" not in buf:
                    chunk = s.recv(128)
                    if not chunk:
                        raise OSError("eof on target ack")
                    buf += chunk
            self._sock = s
            return s
        except OSError:
            self._close_locked()
            return None

    def _close_locked(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send_batch_locked(self, batch):
        payload = "".join(f"{self.token} {cmd}\n" for cmd in batch).encode()
        for _ in range(2):
            s = self._connect_locked()
            if s is None:
                return False
            try:
                s.sendall(payload)
                return True
            except OSError:
                self._close_locked()
        return False

    def _async_loop(self):
        while True:
            with self._cv:
                while not self._q and not self._closed:
                    self._cv.wait()
                if not self._q and self._closed:
                    self._sending_async = False
                    self._cv.notify_all()
                    return
                batch = list(self._q)
                self._q.clear()
                self._sending_async = True
            with self._lock:
                self._send_batch_locked(batch)
            with self._cv:
                self._sending_async = False
                if not self._q:
                    self._cv.notify_all()

    def _ensure_worker_locked(self):
        if self._worker is None and not self._closed:
            self._worker = threading.Thread(target=self._async_loop, daemon=True, name="gb-touch-tx")
            self._worker.start()

    def send(self, rest, expect_reply=False):
        if not expect_reply:
            with self._cv:
                if self._closed:
                    return False
                self._ensure_worker_locked()
                _coalesce_touch_queue(self._q, rest)
                self._cv.notify_all()
            return True

        with self._cv:
            while self._q or self._sending_async:
                if self._closed:
                    return None
                self._cv.wait()
        with self._lock:
            for _ in range(2):
                s = self._connect_locked()
                if s is None:
                    return None
                try:
                    s.sendall(f"{self.token} {rest}\n".encode())
                    data = b""
                    while b"\n" not in data:
                        chunk = s.recv(512)
                        if not chunk:
                            raise OSError("eof")
                        data += chunk
                    return data.decode("utf-8", "replace").strip()
                except OSError:
                    self._close_locked()
            return None

    def close(self):
        with self._cv:
            self._closed = True
            w = self._worker
            self._cv.notify_all()
        if w is not None and w is not threading.current_thread():
            w.join(timeout=0.3)
        with self._lock:
            self._close_locked()


LATENCY_FLAG = os.path.expanduser("~/.config/gbos/latency-stats")
LATENCY_LOG = os.path.join(gbos_env.STATE, "latency.log")
NOTE_ID = b"GBOS-FRAME-TIME1"      # the phone's timing note after each frame (OffstageStream.timingNote)


def _mono_us():
    return time.monotonic_ns() // 1000


class LatencyStats:
    """Times each frame from the phone's capture to the decoded picture, and logs a summary every 5 s.

    On while ~/.config/gbos/latency-stats exists. The phone (helper v56+) sends a timing note right after every frame:
    "<seq> <capture us> <send us> <bytes> <key>" on its monotonic clock. The "clock" command, sampled a few times
    over the control link, gives the offset between that clock and ours (the sample with the shortest round trip is
    kept; its error is at most half that round trip). Per frame:
      encode   capture -> sent, on the phone (composition + hardware encoder)
      wifi     sent -> its last byte here (latency plus the time to carry the frame's bytes)
      parser   here -> into the decoder (h264parse holding the frame)
      decode   into -> out of avdec_h264
      convert  videoconvert, just before the frame goes to GTK (GTK then shows it at its next screen refresh)
      total    capture -> decoded, on one clock
    """

    def __init__(self, sid, ctl_conn):
        self.sid = sid
        self.ctl = ctl_conn
        self.lock = threading.Lock()
        self.offset_us = None          # phone clock minus ours
        self.ping_us = None
        self.tail = b""
        self.arrived = collections.deque()      # (arrive, capture, send, bytes, key)
        self.decoding = collections.deque()     # (arrive, capture, send, bytes, key, into decoder)
        self.conv_in = {}
        self._new_window()
        self.closed = False
        threading.Thread(target=self._loop, daemon=True, name="gb-latency").start()

    @staticmethod
    def wanted():
        return os.path.exists(LATENCY_FLAG) or os.environ.get("GB_LATENCY") == "1"

    def _new_window(self):
        self.win = {k: [] for k in ("encode", "wifi", "parser", "decode", "convert", "total")}
        self.win_bytes = 0
        self.win_frames = 0
        self.win_keys = 0
        self.win_drawn = 0
        self.win_start = _mono_us()

    def new_stream(self):
        with self.lock:
            self.tail = b""
            self.arrived.clear()
            self.decoding.clear()

    def feed(self, data):
        """The receive thread: note when each frame's timing note (so the whole frame) got here."""
        now = _mono_us()
        buf = self.tail + data
        pos, keep = 0, None
        while True:
            i = buf.find(NOTE_ID, pos)
            if i < 0:
                break
            j = buf.find(b"\x80", i + len(NOTE_ID))
            if j < 0:
                keep = buf[i:i + 256]          # the note continues in the next read
                break
            try:
                _seq, cap, snd, nbytes, key = (int(x) for x in buf[i + len(NOTE_ID):j].split())
                with self.lock:
                    self.arrived.append((now, cap, snd, nbytes, key))
                    while len(self.arrived) > 30:
                        self.arrived.popleft()
            except ValueError:
                pass
            pos = j + 1
        self.tail = keep if keep is not None else buf[max(pos, len(buf) - len(NOTE_ID) + 1):]

    def on_decoder_in(self, *_a):
        now = _mono_us()
        with self.lock:
            if self.arrived:
                self.decoding.append(self.arrived.popleft() + (now,))
                while len(self.decoding) > 30:
                    self.decoding.popleft()
        return Gst.PadProbeReturn.OK

    def on_decoder_out(self, *_a):
        now = _mono_us()
        with self.lock:
            if not self.decoding:
                return Gst.PadProbeReturn.OK
            arrive, cap, snd, nbytes, key, dec_in = self.decoding.popleft()
            w = self.win
            w["encode"].append(snd - cap)
            w["parser"].append(dec_in - arrive)
            w["decode"].append(now - dec_in)
            if self.offset_us is not None:
                w["wifi"].append(arrive + self.offset_us - snd)
                w["total"].append(now + self.offset_us - cap)
            self.win_frames += 1
            self.win_bytes += nbytes
            self.win_keys += key
        return Gst.PadProbeReturn.OK

    def on_convert_in(self, _pad, _info):
        self.conv_in[threading.get_ident()] = _mono_us()
        return Gst.PadProbeReturn.OK

    def on_sink_in(self, _pad, _info):
        t = self.conv_in.pop(threading.get_ident(), None)
        if t is not None:
            with self.lock:
                self.win["convert"].append(_mono_us() - t)
                self.win_drawn += 1
        return Gst.PadProbeReturn.OK

    def _sync_clock(self):
        best = None
        for _ in range(8):
            t0 = _mono_us()
            rep = self.ctl.send("clock", expect_reply=True)
            t1 = _mono_us()
            if not isinstance(rep, str) or not rep.startswith("clock "):
                return                          # a helper before v56: no wifi/total figures
            try:
                phone = int(rep.split()[1])
            except (IndexError, ValueError):
                return
            if best is None or t1 - t0 < best[0]:
                best = (t1 - t0, phone - (t0 + t1) // 2)
            time.sleep(0.05)
        if best is not None:
            with self.lock:
                self.ping_us, self.offset_us = best

    def _loop(self):
        last_sync = 0
        while not self.closed:
            if time.monotonic() - last_sync > 30:
                last_sync = time.monotonic()
                self._sync_clock()
            time.sleep(5)
            self._write()

    def _write(self):
        with self.lock:
            w, frames, nbytes, keys, drawn = self.win, self.win_frames, self.win_bytes, self.win_keys, self.win_drawn
            secs = max(0.001, (_mono_us() - self.win_start) / 1e6)
            ping = self.ping_us
            self._new_window()
        if frames == 0:
            return

        def stat(vals):
            if not vals:
                return "-"
            v = sorted(vals)
            return "%d/%d" % (round(v[len(v) // 2] / 1000), round(v[min(len(v) - 1, int(len(v) * 0.9))] / 1000))

        line = "%s %s fps=%.1f Mbps=%.1f ping=%s keyframes=%d not-drawn=%d | %s ms (median/p90)" % (
            time.strftime("%H:%M:%S"), self.sid, frames / secs, nbytes * 8 / secs / 1e6,
            "%dms" % round(ping / 1000) if ping is not None else "-", keys, max(0, frames - drawn),
            " ".join("%s %s" % (k, stat(w[k])) for k in ("encode", "wifi", "parser", "decode", "convert", "total")))
        try:
            with open(LATENCY_LOG, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def close(self):
        self.closed = True


def build_gst_pipeline():
    """Create the GStreamer pipeline feeding GTK4's Paintable sink."""
    pipeline = Gst.Pipeline.new("gb-offstage")
    appsrc = Gst.ElementFactory.make("appsrc", "src")
    parse = Gst.ElementFactory.make("h264parse", "parse")
    dec = Gst.ElementFactory.make("avdec_h264", "dec")
    queue = Gst.ElementFactory.make("queue", "q")
    conv = Gst.ElementFactory.make("videoconvert", "conv")
    sink = Gst.ElementFactory.make("gtk4paintablesink", "sink")
    if not all((pipeline, appsrc, parse, dec, queue, conv, sink)):
        raise RuntimeError("Missing required GStreamer elements for Offstage viewer")

    caps = Gst.Caps.from_string("video/x-h264,stream-format=byte-stream")
    appsrc.set_property("caps", caps)
    appsrc.set_property("is-live", True)
    appsrc.set_property("do-timestamp", False)
    appsrc.set_property("format", Gst.Format.TIME)
    parse.set_property("config-interval", -1)
    dec.set_property("max-threads", 2)
    Gst.util_set_object_arg(dec, "thread-type", "slice")
    queue.set_property("max-size-buffers", 1)
    queue.set_property("max-size-bytes", 0)
    queue.set_property("max-size-time", 0)
    queue.set_property("leaky", 2)
    sink.set_property("sync", False)

    for el in (appsrc, parse, dec, queue, conv, sink):
        pipeline.add(el)
    for a, b in ((appsrc, parse), (parse, dec), (dec, queue), (queue, conv), (conv, sink)):
        if not a.link(b):
            raise RuntimeError(f"Failed linking GStreamer elements {a.get_name()} -> {b.get_name()}")
    return pipeline, appsrc, sink


class OffstageViewerApp(Adw.Application):
    def __init__(self, pkg, width, height, dpi, return_home, session_id="", app_id=None, mode="app", notif_key_hex=""):
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.mode = mode
        if app_id:
            GLib.set_prgname(app_id)
            GLib.set_application_name(app_label(pkg, mode))
        self.pkg = pkg
        self.notif_key_hex = notif_key_hex or ""
        self.sid = session_id_for(session_id or pkg or "default")
        self.ctrl_sock_path = os.path.join(OFFSTAGE_DIR, f"{self.sid}.sock")
        self.pid_file_path = os.path.join(OFFSTAGE_DIR, f"{self.sid}.pid")
        self.req_w = width
        self.req_h = height
        self.dpi = dpi
        self.return_home = return_home
        self.phone_ip, self.token, self.host_ip = read_phone_creds()
        self.offstage_conn = TouchConn(self.phone_ip, self.token, f"offstage {self.sid}")
        self.mirror_conn = TouchConn(self.phone_ip, self.token, "mirror")
        self.ctl_conn = TouchConn(self.phone_ip, self.token, None)

        self.win = None
        self.title_widget = None
        self.picture = None
        self.paintable = None
        self.size_btn = None
        self.pipeline = None
        self.appsrc = None
        self.lat = None             # LatencyStats while ~/.config/gbos/latency-stats exists
        self.srv_sock = None
        self.peer_sock = None
        self.ctrl_srv = None
        self.listen_port = 0

        self.vid_w = width
        self.vid_h = height
        self.cursor_pos = None
        self.drag_origin = None
        self.drag_stream_origin = None
        self.drag_sent_pos = None
        self.last_motion_at = 0.0
        self.pressed = False
        self.recents_gesture_active = False
        self.scroll_touch_active = False
        self.scroll_touch_pos = None
        self.scroll_touch_sent_pos = None
        self.scroll_touch_last = 0.0
        self.scroll_last_event_at = 0.0
        self.scroll_end_timer = 0
        self.wheel_lock = ScrollAxisLock()
        self.swipe_pending = False      # a swipe has started but the finger is not down yet (direction undecided)
        self.swipe_pt = None            # where the cursor was when it started (stream px)
        self.swipe_acc = [0.0, 0.0]     # finger travel held back while deciding (stream px)
        self.swipe_axis = None          # "h" / "v" once decided
        self.swipe_t0 = 0.0
        self.swipe_timer = 0
        self.resize_timer = 0
        self.last_sent_size = (width, height)
        self.first_frame_seen = False
        self.closing = False
        self.taken_over = False
        self.desktop_preset = (width, height)
        self.is_desktop_size = width >= height
        self.auto_fit_done = False
        self.touch_scroll_apps = load_touch_scroll_apps()

    def do_activate(self):
        self.pipeline, self.appsrc, sink = build_gst_pipeline()
        self.paintable = sink.get_property("paintable")
        if LatencyStats.wanted():
            self.lat = LatencyStats(self.sid, self.ctl_conn)
            dec = self.pipeline.get_by_name("dec")
            conv = self.pipeline.get_by_name("conv")
            for el, pad, cb in ((dec, "sink", self.lat.on_decoder_in), (dec, "src", self.lat.on_decoder_out),
                                (conv, "sink", self.lat.on_convert_in), (sink, "sink", self.lat.on_sink_in)):
                el.get_static_pad(pad).add_probe(Gst.PadProbeType.BUFFER, cb)
            print(f"[gb-offstage-viewer] latency stats on: {LATENCY_LOG}", flush=True)

        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.DEFAULT)
        display = Gdk.Display.get_default()
        if display is not None:
            css = Gtk.CssProvider()
            css.load_from_string(".gb-video-area { background-color: #000000; }")
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            # Our own icons (icons/), so they look the same whatever icon theme the desktop has.
            Gtk.IconTheme.get_for_display(display).add_search_path(
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons"))

        title = app_label(self.pkg, self.mode)
        self.win = Adw.ApplicationWindow(application=self)
        self.win.set_title(title)
        self.win.set_default_size(self.req_w, self.req_h)
        self.win.connect("close-request", self._on_close_request)

        hb = Adw.HeaderBar()
        back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back_btn.set_tooltip_text("Back (Android Back)")
        back_btn.connect("clicked", lambda _b: self._send_back())
        hb.pack_start(back_btn)

        if self.mode in ("mirror", "desktop"):
            home_btn = Gtk.Button.new_from_icon_name("go-home-symbolic")
            home_btn.set_tooltip_text("Show Desktop" if self.mode == "desktop" else "Home (Android Home)")
            home_btn.connect("clicked", lambda _b: self._send_home())
            hb.pack_start(home_btn)

        if self.mode == "desktop":
            apps_btn = Gtk.Button.new_from_icon_name("view-app-grid-symbolic")
            apps_btn.set_tooltip_text("All phone apps")
            apps_btn.connect("clicked", lambda _b: self._desktop_action("apps"))
            hb.pack_start(apps_btn)

        if self.mode == "mirror":
            recents_btn = Gtk.Button.new_from_icon_name("view-grid-symbolic")
            recents_btn.set_tooltip_text("Recent apps")
            recents_btn.connect("clicked", lambda _b: self._send_recents())
            hb.pack_end(recents_btn)
        elif self.mode == "desktop":
            shade_btn = Gtk.Button.new_from_icon_name("preferences-system-notifications-symbolic")
            shade_btn.set_tooltip_text("Toggle notifications & quick settings")
            shade_btn.connect("clicked", lambda _b: self._toggle_shade())
            hb.pack_end(shade_btn)
            win_btn = Gtk.Button.new_from_icon_name("view-grid-symbolic")
            win_btn.set_tooltip_text("Open & minimized windows")
            win_btn.connect("clicked", lambda _b: self._desktop_action("recents"))
            hb.pack_end(win_btn)
        else:
            self.size_btn = Gtk.Button.new_from_icon_name(
                "phone-symbolic" if self.is_desktop_size else "computer-symbolic"
            )
            self.size_btn.set_tooltip_text("Toggle phone / desktop window size")
            self.size_btn.connect("clicked", lambda _b: self._toggle_window_size())
            hb.pack_end(self.size_btn)
            # The window's close button only closes the window (the app keeps running on the phone, background work
            # included); this one quits the app as well.
            quit_btn = Gtk.Button.new_from_icon_name("gbos-quit-app-symbolic")
            quit_btn.set_tooltip_text("Quit app (closes the window and stops the app on the phone)")
            quit_btn.connect("clicked", lambda _b: self._quit_app())
            hb.pack_end(quit_btn)

        self.title_widget = Adw.WindowTitle.new(title, "")
        hb.set_title_widget(self.title_widget)

        self.picture = Gtk.Picture.new_for_paintable(self.paintable)
        self.picture.set_can_shrink(True)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_hexpand(True)
        self.picture.set_vexpand(True)
        self.picture.set_focusable(True)
        self.picture.add_css_class("gb-video-area")

        toolbar_view = Adw.ToolbarView()
        toolbar_view.set_top_bar_style(Adw.ToolbarStyle.RAISED)
        toolbar_view.add_top_bar(hb)
        toolbar_view.set_content(self.picture)
        self.win.set_content(toolbar_view)

        self._attach_input_controllers()
        self.paintable.connect("invalidate-size", self._on_paintable_size_changed)

        self._start_video_server()
        self._start_ctrl_server()
        self.pipeline.set_state(Gst.State.PLAYING)

        self.win.present()
        self.resize_timer = GLib.timeout_add(300, self._poll_resize)
        threading.Thread(target=self._start_remote_offstage, daemon=True).start()

    def _on_paintable_size_changed(self, paintable):
        iw = paintable.get_intrinsic_width()
        ih = paintable.get_intrinsic_height()
        if iw > 0 and ih > 0:
            self.vid_w = iw
            self.vid_h = ih
            if self.mode == "app" and not self.auto_fit_done:
                self.auto_fit_done = True
                if iw < ih and self.is_desktop_size:
                    target_h = 860
                    target_w = max(360, min(520, int(round(target_h * (iw / float(ih))))))
                    self.is_desktop_size = False
                    if self.size_btn is not None:
                        self.size_btn.set_icon_name("computer-symbolic")
                    if self.win is not None:
                        self.win.set_default_size(target_w, target_h)

    def _widget_to_stream(self, wx, wy, clamp=False):
        aw = self.picture.get_width()
        ah = self.picture.get_height()
        vw = self.paintable.get_intrinsic_width() if self.paintable else 0
        vh = self.paintable.get_intrinsic_height() if self.paintable else 0
        if vw <= 0 or vh <= 0:
            vw, vh = self.vid_w, self.vid_h
        return map_coords(wx, wy, aw, ah, vw, vh, clamp=clamp)

    def _attach_input_controllers(self):
        drag = Gtk.GestureDrag.new()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        drag.connect("cancel", self._on_drag_cancel)
        self.picture.add_controller(drag)

        back_btn_click = Gtk.GestureClick.new()
        back_btn_click.set_button(8)
        back_btn_click.connect("pressed", self._on_back_press)
        self.picture.add_controller(back_btn_click)

        right_click = Gtk.GestureClick.new()
        right_click.set_button(3)
        right_click.connect("pressed", self._on_right_click if self.mode == "desktop" else self._on_back_press)
        self.picture.add_controller(right_click)

        motion = Gtk.EventControllerMotion.new()
        motion.connect("enter", self._on_motion)
        motion.connect("motion", self._on_motion)
        self.picture.add_controller(motion)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        scroll.connect("scroll-end", self._on_scroll_end)
        self.picture.add_controller(scroll)

        key = Gtk.EventControllerKey.new()
        key.connect("key-pressed", self._on_key_pressed)
        key.connect("key-released", self._on_key_released)
        self.win.add_controller(key)

    def _drag_offset_to_stream(self, offset_x, offset_y):
        if self.drag_stream_origin is not None:
            vw, vh, scale = self._stream_scale()
            if scale > 0 and vw > 0 and vh > 0:
                px = max(0.0, min(vw - 1.0, self.drag_stream_origin[0] + offset_x / scale))
                py = max(0.0, min(vh - 1.0, self.drag_stream_origin[1] + offset_y / scale))
                return (round(px, 1), round(py, 1))
        if self.drag_origin is not None:
            return self._widget_to_stream(
                self.drag_origin[0] + offset_x,
                self.drag_origin[1] + offset_y,
                clamp=True,
            )
        return None

    def _on_drag_begin(self, gesture, start_x, start_y):
        if self.recents_gesture_active:
            return
        if self.scroll_touch_active:
            self._finish_scroll_touch()
        self.picture.grab_focus()
        self.cursor_pos = (start_x, start_y)
        pt = self._widget_to_stream(start_x, start_y, clamp=(self.mode == "mirror"))
        if pt is None:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.drag_origin = (start_x, start_y)
        self.drag_stream_origin = pt
        self.drag_sent_pos = pt
        self.pressed = True
        self.last_motion_at = time.monotonic()
        self.offstage_conn.send(f"D 0 {pt[0]} {pt[1]}")

    def _on_drag_update(self, _gesture, offset_x, offset_y):
        if not self.pressed or self.drag_origin is None:
            return
        self.cursor_pos = (self.drag_origin[0] + offset_x, self.drag_origin[1] + offset_y)
        now = time.monotonic()
        if now - self.last_motion_at < 0.008:
            return
        pt = self._drag_offset_to_stream(offset_x, offset_y)
        if pt is None or pt == self.drag_sent_pos:
            return
        self.last_motion_at = now
        self.drag_sent_pos = pt
        self.offstage_conn.send(f"M 0 {pt[0]} {pt[1]}")

    def _on_drag_end(self, _gesture, offset_x, offset_y):
        if not self.pressed:
            return
        pt = self._drag_offset_to_stream(offset_x, offset_y)
        self.pressed = False
        self.drag_origin = None
        self.drag_stream_origin = None
        self.drag_sent_pos = None
        if pt is not None:
            self.offstage_conn.send(f"U 0 {pt[0]} {pt[1]}")
        else:
            self.offstage_conn.send("C")

    def _on_drag_cancel(self, _gesture, _seq):
        if self.pressed:
            self.pressed = False
            self.drag_origin = None
            self.drag_stream_origin = None
            self.drag_sent_pos = None
            self.offstage_conn.send("C")

    def _on_motion(self, _c, x, y):
        self.cursor_pos = (x, y)

    def _on_back_press(self, gesture, _n, _x, _y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._send_back()

    def _on_right_click(self, gesture, _n, x, y):
        pt = self._widget_to_stream(x, y, clamp=False)
        if pt is None:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.picture.grab_focus()
        self.offstage_conn.send(f"R {pt[0]} {pt[1]}")

    def _stream_scale(self):
        aw = self.picture.get_width()
        ah = self.picture.get_height()
        vw = self.paintable.get_intrinsic_width() if self.paintable else 0
        vh = self.paintable.get_intrinsic_height() if self.paintable else 0
        if vw <= 0 or vh <= 0:
            vw = self.vid_w or self.req_w
            vh = self.vid_h or self.req_h
        if aw <= 0 or ah <= 0 or vw <= 0 or vh <= 0:
            return vw, vh, 1.0
        return vw, vh, min(aw / float(vw), ah / float(vh))

    def _finish_scroll_touch(self):
        if self.scroll_end_timer:
            GLib.Source.remove(self.scroll_end_timer)
            self.scroll_end_timer = 0
        pos = self.scroll_touch_pos
        active = self.scroll_touch_active
        self.scroll_touch_active = False
        self.scroll_touch_pos = None
        self.scroll_touch_sent_pos = None
        self.scroll_last_event_at = 0.0
        if active and pos is not None:
            self.offstage_conn.send(f"U 0 {pos[0]:.1f} {pos[1]:.1f}")

    def _on_scroll_watchdog(self):
        if not self.scroll_touch_active:
            self.scroll_end_timer = 0
            return GLib.SOURCE_REMOVE
        idle_limit = 0.90 if self.mode == "mirror" else 0.25
        if time.monotonic() - self.scroll_last_event_at >= idle_limit:
            self.scroll_end_timer = 0
            self._finish_scroll_touch()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _on_scroll_end(self, _ctrl):
        dx, dy = self.wheel_lock.end()
        if dx or dy:
            self._send_wheel(dx, dy, Gdk.ScrollUnit.SURFACE)
        if self.swipe_pending:
            # Fingers lifted before the finger went down on the phone: a Mirror sideways flick is Back; anything else
            # this short is too small to act on.
            ax = self.swipe_acc[0]
            flick = self.swipe_axis == "h" and self.mode == "mirror" and abs(ax) >= SWIPE_BACK_MIN_PX
            self.swipe_pending = False
            if flick:
                self._send_back_swipe(from_left=ax > 0)
            return
        self._finish_scroll_touch()

    def _on_swipe_timer(self):
        if not self.swipe_pending:
            self.swipe_timer = 0
            return GLib.SOURCE_REMOVE
        now = time.monotonic()
        if self.swipe_axis == "h" and now - self.swipe_t0 >= SWIPE_FLICK_S:
            # Still moving after the flick window: a page/carousel swipe.
            vw, vh, _ = self._stream_scale()
            self._start_swipe_touch(vw, vh, now)
        elif now - self.scroll_last_event_at > 0.4:
            self.swipe_pending = False          # a tiny nudge whose end never arrived
        if self.swipe_pending:
            return GLib.SOURCE_CONTINUE
        self.swipe_timer = 0
        return GLib.SOURCE_REMOVE

    def _start_swipe_touch(self, vw, vh, now):
        """Put the finger down where the decided swipe has room to travel, then catch up on the held-back travel."""
        ax, ay = self.swipe_acc
        x, y = self.swipe_pt
        lo, hi = vw * SWIPE_EDGE_MARGIN, vw * (1.0 - SWIPE_EDGE_MARGIN)
        if self.swipe_axis == "h":
            # At least half the width to travel; never in the side strips (that would be Back).
            x = min(max(x, lo), vw * 0.5) if ax > 0 else max(min(x, hi), vw * 0.5)
        else:
            x = min(max(x, lo), hi) if self.mode == "mirror" else x
            if self.mode == "mirror" and ay > 0 and y <= vh * 0.06:
                y = 5.0                                     # pull down from the top edge: the shade
            elif self.mode == "mirror" and ay < 0 and y >= vh * 0.95:
                y = max(0.0, vh - 5.0)                      # up from the bottom edge: Home / Recents
            elif ay > 0:
                y = min(y, vh * 0.5)
            else:
                y = max(y, vh * 0.5)
        self.swipe_pending = False
        self.scroll_touch_active = True
        self.scroll_touch_pos = [x, y]
        self.scroll_touch_sent_pos = (round(x, 1), round(y, 1))
        self.scroll_touch_last = 0.0
        self.offstage_conn.send(f"D 0 {x:.1f} {y:.1f}")
        if not self.scroll_end_timer:
            self.scroll_end_timer = GLib.timeout_add(150, self._on_scroll_watchdog)
        self._move_scroll_touch(ax, ay, vw, vh, now)

    def _move_scroll_touch(self, mx, my, vw, vh, now):
        nx = max(0.0, min(vw - 1.0, self.scroll_touch_pos[0] + mx))
        ny = max(0.0, min(vh - 1.0, self.scroll_touch_pos[1] + my))
        self.scroll_touch_pos = [nx, ny]
        sent_pt = (round(nx, 1), round(ny, 1))
        if now - self.scroll_touch_last >= 0.008 and sent_pt != self.scroll_touch_sent_pos:
            self.scroll_touch_last = now
            self.scroll_touch_sent_pos = sent_pt
            self.offstage_conn.send(f"M 0 {nx:.1f} {ny:.1f}")

    def _send_back_swipe(self, from_left):
        """Android's Back: a quick swipe in from the screen's side, at the cursor's height."""
        if self.recents_gesture_active or self.pressed or self.closing:
            return
        vw, vh, _ = self._stream_scale()
        if vw <= 0 or vh <= 0:
            vw = self.vid_w or self.req_w
            vh = self.vid_h or self.req_h
        y = min(max(self.swipe_pt[1] if self.swipe_pt else vh * 0.5, vh * 0.2), vh * 0.8)
        self.recents_gesture_active = True
        threading.Thread(target=self._run_back_swipe, args=(vw, y, from_left), daemon=True).start()

    def _run_back_swipe(self, vw, y, from_left):
        try:
            x0 = 1.0 if from_left else vw - 2.0
            x1 = vw * 0.35 if from_left else vw * 0.65
            self.offstage_conn.send(f"D 0 {x0:.1f} {y:.1f}")
            for i in range(1, 9):
                if self.closing:
                    self.offstage_conn.send("C")
                    return
                time.sleep(0.012)
                self.offstage_conn.send(f"M 0 {x0 + (x1 - x0) * (i / 8.0):.1f} {y:.1f}")
            time.sleep(0.03)
            self.offstage_conn.send(f"U 0 {x1:.1f} {y:.1f}")
        finally:
            self.recents_gesture_active = False

    def _uses_touch_scroll(self):
        if self.mode == "mirror":
            return True
        if self.mode == "app":
            return self.pkg in self.touch_scroll_apps
        return False

    def _on_scroll(self, ctrl, dx, dy):
        unit = ctrl.get_unit()
        if self._uses_touch_scroll() and unit == Gdk.ScrollUnit.SURFACE:
            if self.pressed or self.recents_gesture_active:
                return True
            if abs(dx) < 0.01 and abs(dy) < 0.01:
                return True
            vw, vh, scale = self._stream_scale()
            k = (1.0 / scale) if scale > 0 else 1.5
            now = time.monotonic()
            self.scroll_last_event_at = now
            mx, my = -dx * k, -dy * k               # the finger's travel on the phone, stream px
            if self.scroll_touch_active:
                self._move_scroll_touch(mx, my, vw, vh, now)
                return True
            if not self.swipe_pending:
                pt = self._widget_to_stream(*self.cursor_pos, clamp=True) if self.cursor_pos is not None else None
                self.swipe_pending = True
                self.swipe_pt = pt if pt is not None else (vw * 0.5, vh * 0.5)
                self.swipe_acc = [0.0, 0.0]
                self.swipe_axis = None
                self.swipe_t0 = now
                if not self.swipe_timer:
                    self.swipe_timer = GLib.timeout_add(30, self._on_swipe_timer)
            self.swipe_acc[0] += mx
            self.swipe_acc[1] += my
            if self.swipe_axis is None and math.hypot(*self.swipe_acc) >= SWIPE_AXIS_PX:
                self.swipe_axis = "h" if abs(self.swipe_acc[0]) > abs(self.swipe_acc[1]) else "v"
            # Vertical swipes (and sideways ones outside Mirror, which has no Back flick) start right away; a Mirror
            # sideways swipe waits out the flick window (_on_swipe_timer).
            if self.swipe_axis == "v" or (self.swipe_axis == "h" and self.mode != "mirror"):
                self._start_swipe_touch(vw, vh, now)
            return True

        if unit == Gdk.ScrollUnit.SURFACE:
            dx, dy = self.wheel_lock.feed(dx, dy, time.monotonic())
            if not (dx or dy):
                return True                 # held back until the gesture's direction is known
        return self._send_wheel(dx, dy, unit)

    def _send_wheel(self, dx, dy, unit):
        vw = self.vid_w or self.req_w
        vh = self.vid_h or self.req_h
        if unit == Gdk.ScrollUnit.SURFACE:
            vs = max(-5.0, min(5.0, -dy / 40.0))
            hs = max(-5.0, min(5.0, dx / 40.0))
        else:
            vs = -dy
            hs = dx
        if abs(vs) < 0.01 and abs(hs) < 0.01:
            return False
        pt = self._widget_to_stream(*self.cursor_pos) if self.cursor_pos is not None else None
        sx, sy = pt if pt is not None else (vw * 0.5, vh * 0.5)
        self.offstage_conn.send(f"S {sx:.1f} {sy:.1f} {vs:.2f} {hs:.2f}")
        return True

    def _on_key_pressed(self, _ctrl, keyval, _keycode, state):
        mapped = map_keyval(keyval, state)
        if mapped is None:
            return False
        code, meta = mapped
        self.offstage_conn.send(f"K 0 {code} {meta} 0")
        return True

    def _on_key_released(self, _ctrl, keyval, _keycode, state):
        mapped = map_keyval(keyval, state)
        if mapped is None:
            return False
        code, meta = mapped
        self.offstage_conn.send(f"K 1 {code} {meta} 0")
        return True

    def _quit_app(self):
        """Stop the app on the phone (force-stop), then close the window."""
        if self.closing:
            return
        pkg = self.pkg

        def run():
            try:
                if pkg:
                    self.offstage_conn.send(f"close {pkg}", expect_reply=True)
            except Exception:
                pass
            GLib.idle_add(lambda: (self.win.close(), False)[1])
        threading.Thread(target=run, daemon=True).start()

    def _send_back(self):
        self.offstage_conn.send("K 0 4 0 0")
        self.offstage_conn.send("K 1 4 0 0")

    def _send_home(self):
        if self.mode == "desktop":
            self._desktop_action("home")
            return
        self.offstage_conn.send("K 0 3 0 0")
        self.offstage_conn.send("K 1 3 0 0")

    def _desktop_action(self, action):
        threading.Thread(
            target=lambda: self.ctl_conn.send(f"cast offstage2 {action} {self.sid}", expect_reply=True),
            daemon=True,
        ).start()

    def _send_recents(self):
        if self.recents_gesture_active or self.pressed or self.closing:
            return
        if self.scroll_touch_active:
            self._finish_scroll_touch()
        vw, vh, _ = self._stream_scale()
        if vw <= 0 or vh <= 0:
            vw = self.vid_w or self.req_w
            vh = self.vid_h or self.req_h
        self.recents_gesture_active = True
        threading.Thread(target=self._run_recents_gesture, args=(vw, vh), daemon=True).start()

    def _run_recents_gesture(self, vw, vh):
        try:
            x = vw * 0.5
            y0 = max(0.0, vh - 4.0)
            y1 = vh * 0.74
            self.offstage_conn.send(f"D 0 {x:.1f} {y0:.1f}")
            for i in range(1, 11):
                if self.closing:
                    self.offstage_conn.send("C")
                    return
                time.sleep(0.016)
                yi = y0 + (y1 - y0) * (i / 10.0)
                self.offstage_conn.send(f"M 0 {x:.1f} {yi:.1f}")
            # Wait past Pixel Launcher's ~300 ms MotionPauseDetector hold threshold before releasing.
            for _ in range(21):
                if self.closing:
                    self.offstage_conn.send("C")
                    return
                time.sleep(0.02)
            self.offstage_conn.send(f"U 0 {x:.1f} {y1:.1f}")
        finally:
            self.recents_gesture_active = False

    def _toggle_shade(self):
        threading.Thread(
            target=lambda: self.ctl_conn.send(f"cast offstage2 shade {self.sid}", expect_reply=True),
            daemon=True,
        ).start()

    def _send_mirror_home(self):
        self.mirror_conn.send("K 0 3 0 0")
        self.mirror_conn.send("K 1 3 0 0")

    def _toggle_window_size(self):
        if self.is_desktop_size:
            cw, ch = self.picture.get_width(), self.picture.get_height()
            if cw >= 600 and ch >= 300:
                self.desktop_preset = (cw, ch)
            self.is_desktop_size = False
            self.size_btn.set_icon_name("computer-symbolic")
            if self.vid_w > 0 and self.vid_h > 0 and self.vid_w < self.vid_h:
                target_h = 860
                target_w = max(360, min(520, int(round(target_h * (self.vid_w / float(self.vid_h))))))
                self.win.set_default_size(target_w, target_h)
            else:
                self.win.set_default_size(420, 840)
        else:
            self.is_desktop_size = True
            self.size_btn.set_icon_name("phone-symbolic")
            self.win.set_default_size(*self.desktop_preset)

    def _poll_resize(self):
        if self.closing or self.mode == "mirror":
            self.resize_timer = 0
            return GLib.SOURCE_REMOVE
        pw = self.picture.get_width()
        ph = self.picture.get_height()
        if pw >= 200 and ph >= 200 and (pw, ph) != self.last_sent_size:
            self.last_sent_size = (pw, ph)
            threading.Thread(
                target=lambda: self.ctl_conn.send(f"cast offstage2 resize {self.sid} {pw} {ph} {self.dpi}", expect_reply=True),
                daemon=True,
            ).start()
        return GLib.SOURCE_CONTINUE

    def _start_remote_offstage(self):
        if not self.host_ip or not self.listen_port:
            return
        target_pkg = "gbos.phone.mirror" if self.mode == "mirror" else ("gbos.phone.desktop" if self.mode == "desktop" else self.pkg)
        cmd = f"cast offstage2 start {self.sid} {self.host_ip} {self.listen_port} {self.req_w} {self.req_h} {self.dpi}"
        if target_pkg and re.fullmatch(r"[A-Za-z0-9._]{1,256}", target_pkg):
            cmd += f" {target_pkg}"
            if self.mode == "app" and re.fullmatch(r"[0-9a-fA-F]{2,2048}", self.notif_key_hex):
                cmd += f" {self.notif_key_hex}"
        rep = self.ctl_conn.send(cmd, expect_reply=True)
        full = phone_windows_full(rep, self.sid)
        if full:
            print(f"[gb-offstage-viewer] session {self.sid} refused: the phone already streams {full} windows",
                  flush=True)
            GLib.idle_add(self._show_windows_full, full)

    def _show_windows_full(self, limit):
        """The phone turned this window away (it streams at most `limit`, every PC's windows counted): say so instead of
        staying blank, then close. The link daemon checks first, so this is for a window that lost a race."""
        if self.closing:
            return False
        self.taken_over = True          # it never had a session: nothing to stop on the phone, no Home for a mirror
        dlg = Adw.AlertDialog(heading="Maximum phone windows reached",
                              body=f"Your phone can show {limit} windows at once. Close one of them, then open "
                                   f"{app_label(self.pkg, self.mode)} again.")
        dlg.add_response("ok", "OK")
        dlg.set_default_response("ok")
        dlg.set_close_response("ok")
        dlg.connect("response", lambda *_a: self._close_taken_over())
        dlg.present(self.win)
        return False

    def _start_video_server(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # GB_VIEW_PORTS="8200-8299" confines the per-window video listeners to a range, so a default-deny firewall (NixOS) can
        # open just that range. Unset: any free port, as before.
        lo_hi = os.environ.get("GB_VIEW_PORTS", "").strip()
        if lo_hi:
            lo, _, hi = lo_hi.partition("-")
            lo, hi = int(lo), int(hi or lo)
            for port in range(lo, hi + 1):
                try:
                    srv.bind(("0.0.0.0", port))
                    break
                except OSError:
                    continue
            else:
                raise OSError("no free port in GB_VIEW_PORTS=%s (too many phone windows open?)" % lo_hi)
        else:
            srv.bind(("0.0.0.0", 0))
        srv.listen(2)
        self.listen_port = srv.getsockname()[1]
        self.srv_sock = srv
        threading.Thread(target=self._video_accept_loop, daemon=True).start()

    def _video_accept_loop(self):
        while not self.closing:
            try:
                conn, addr = self.srv_sock.accept()
            except OSError:
                break
            if self.phone_ip and addr[0] != self.phone_ip:
                conn.close()
                continue
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if hasattr(socket, "TCP_QUICKACK"):
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            except OSError:
                pass
            try:
                conn = gbos_files_tls.accept_link(conn, self.token)
            except OSError as e:
                print(f"[gb-offstage-viewer] video refused from {addr[0]}: {e}", flush=True)
                continue
            self.peer_sock = conn
            conn.settimeout(2.0)
            if self.lat is not None:
                self.lat.new_stream()
            while not self.closing:
                try:
                    data = conn.recv(131072)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                if self.lat is not None:
                    self.lat.feed(data)
                buf = Gst.Buffer.new_wrapped(data)
                if self.appsrc is not None:
                    self.appsrc.emit("push-buffer", buf)
                if not self.first_frame_seen:
                    self.first_frame_seen = True
                    if self.return_home:
                        threading.Thread(target=self._delayed_mirror_home, daemon=True).start()
            try:
                conn.close()
            except OSError:
                pass
            if self.peer_sock is conn:
                self.peer_sock = None
            if not self.closing and self.first_frame_seen:
                rep = self.ctl_conn.send(f"cast offstage2 owner {self.sid}", expect_reply=True)
                mine = f"owner {self.host_ip}:{self.listen_port}"
                if isinstance(rep, str) and rep.startswith("owner ") and rep.strip() != mine:
                    self.taken_over = True
                    print(f"[gb-offstage-viewer] session {self.sid} taken over ({rep.strip()}); closing window",
                          flush=True)
                    GLib.idle_add(self._close_taken_over)
                    break

    def _close_taken_over(self):
        self.shutdown()
        self.quit()
        return False

    def _delayed_mirror_home(self):
        time.sleep(0.35)
        if not self.closing:
            self._send_mirror_home()

    def _start_ctrl_server(self):
        os.makedirs(OFFSTAGE_DIR, exist_ok=True)
        for p in (self.ctrl_sock_path, self.pid_file_path):
            try:
                os.unlink(p)
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.ctrl_sock_path)
        srv.listen(4)
        try:
            with open(self.pid_file_path, "w") as f:
                f.write(f"{os.getpid()}\n")
        except OSError:
            pass
        self.ctrl_srv = srv
        threading.Thread(target=self._ctrl_accept_loop, daemon=True).start()

    def _ctrl_accept_loop(self):
        while not self.closing:
            try:
                conn, _ = self.ctrl_srv.accept()
            except OSError:
                break
            try:
                raw = conn.recv(4096).decode("utf-8", "replace").strip()
            except OSError:
                raw = ""
            try:
                conn.sendall(b"OK\n")
            except OSError:
                pass                # the sender did not wait for the answer: still do what it asked
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            if raw:
                GLib.idle_add(self._handle_ctrl_cmd, raw)

    def _handle_ctrl_cmd(self, raw):
        if self.closing:
            return False
        for line in raw.splitlines():
            parts = line.strip().split(None, 1)
            verb = parts[0].upper() if parts else ""
            arg = parts[1].strip() if len(parts) > 1 else ""
            if verb == "SWITCH" and re.fullmatch(r"[A-Za-z0-9._]{1,256}", arg):
                self.pkg = arg
                title = app_label(arg)
                if self.title_widget is not None:
                    self.title_widget.set_title(title)
                if self.win is not None:
                    self.win.set_title(title)
                    self.win.present()
                threading.Thread(
                    target=lambda p=arg: self.ctl_conn.send(f"cast offstage2 launch {self.sid} {p}", expect_reply=True),
                    daemon=True,
                ).start()
            elif verb == "PRESENT":
                if self.win is not None:
                    self.win.present()
            elif verb == "NOTIF" and re.fullmatch(r"[0-9a-fA-F]{2,2048}", arg):
                if self.win is not None:
                    self.win.present()
                threading.Thread(
                    target=lambda h=arg: self.ctl_conn.send(f"cast offstage2 notif {self.sid} {h}", expect_reply=True),
                    daemon=True,
                ).start()
            elif verb == "HOME":
                threading.Thread(target=self._delayed_mirror_home, daemon=True).start()
            elif verb == "CLOSE":
                # closed as if by its close button (gb-phone-bridge: a window opened only for a widget's settings)
                if self.win is not None:
                    self.win.close()
        return False

    def _on_close_request(self, _win):
        self.shutdown()
        return False

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        if self.lat is not None:
            self.lat.close()
        if self.resize_timer:
            GLib.Source.remove(self.resize_timer)
            self.resize_timer = 0
        if self.scroll_end_timer:
            GLib.Source.remove(self.scroll_end_timer)
            self.scroll_end_timer = 0
        if self.swipe_timer:
            GLib.Source.remove(self.swipe_timer)
            self.swipe_timer = 0
        for s in (self.peer_sock, self.srv_sock, self.ctrl_srv):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        for p in (self.ctrl_sock_path, self.pid_file_path):
            try:
                os.unlink(p)
            except OSError:
                pass
        if self.pipeline is not None:
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
        if not self.taken_over:
            try:
                # App windows: no force-stop on close (it killed background work: downloads, syncs). The app's screens go
                # with its display (DESTROY_CONTENT_ON_REMOVAL), its process and services keep running.
                if self.mode == "mirror":
                    # Closing the mirror leaves the phone on its home screen, as the GBOS cast window did. Home only (no
                    # force-stop): whatever was open stays in Recents, and music keeps playing.
                    self._send_home()
                self.ctl_conn.send(f"cast offstage2 stop {self.sid}", expect_reply=True)
            except Exception:
                pass
        self.offstage_conn.close()
        self.mirror_conn.close()
        self.ctl_conn.close()


def phone_windows_full(reply, sid):
    """The phone helper's answer to "offstage2 start" lists its sessions ("offstage count=N sid:mode:..."); if it is at
    its limit and `sid` is not among them, the start was refused: return the limit (else None). A session missing for
    any other reason (count below the limit) is not called full."""
    parts = reply.split() if isinstance(reply, str) else []
    if len(parts) < 2 or parts[0] != "offstage" or not parts[1].startswith("count="):
        return None
    try:
        count = int(parts[1].split("=", 1)[1])
    except ValueError:
        return None
    if count < OFFSTAGE_MAX or sid in [x.split(":", 1)[0] for x in parts[2:] if ":" in x]:
        return None
    return count


def send_ctrl(cmd, sid="default"):
    """Send a control command to an already-running Offstage viewer session; returns True on ack."""
    ctrl_sock = os.path.join(OFFSTAGE_DIR, f"{session_id_for(sid)}.sock")
    if not os.path.exists(ctrl_sock):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.5)
            s.connect(ctrl_sock)
            s.sendall((cmd.strip() + "\n").encode())
            return s.recv(64).startswith(b"OK")
    except OSError:
        return False


def run_self_test():
    """Verify GStreamer GTK4 pipeline, libadwaita availability, coordinate mapping, and key mapping headlessly."""
    assert Adw.ColorScheme.DEFAULT is not None
    assert hasattr(Adw, "ToolbarView") and hasattr(Adw, "WindowTitle")
    assert session_id_for("com.google.android.apps.messaging") == "com.google.android.apps.messaging"
    assert len(session_id_for("a" * 100)) <= 50
    assert Gio.Application.id_is_valid(desktop_app_id("com.google.android.apps.messaging"))
    assert Gio.Application.id_is_valid(desktop_app_id("123-weird.pkg"))
    assert app_label("", "mirror") == "Phone Mirror"
    assert app_label("", "desktop") == "Phone Desktop"
    for svg in (_PHONE_BADGE_SVG, _DESKTOP_BADGE_SVG):
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(64, 64)
        loader.write(svg)
        loader.close()
        assert loader.get_pixbuf() is not None
    pipe, _src, sink = build_gst_pipeline()
    assert sink.get_property("paintable") is not None
    assert "Slice" in str(pipe.get_by_name("dec").get_property("thread-type"))
    assert pipe.get_by_name("q").get_property("max-size-buffers") == 1
    pipe.set_state(Gst.State.NULL)

    tq = collections.deque()
    for cmd in ("D 0 1 2", "M 0 3 4", "M 0 5 6", "M 0 7 8", "U 0 7 8"):
        _coalesce_touch_queue(tq, cmd)
    assert list(tq) == ["D 0 1 2", "M 0 7 8", "U 0 7 8"]

    pt = map_coords(575, 410, 1150, 820, 1150, 820)
    assert pt == (575.0, 410.0), f"unexpected center pt: {pt}"
    assert map_coords(10, 410, 1150, 820, 410, 820) is None, "pillarbox bar should return None"
    assert map_coords(10, -50, 1150, 820, 410, 820, clamp=True) == (0.0, 0.0)
    assert map_coords(2000, 2000, 1150, 820, 410, 820, clamp=True) == (409.0, 819.0)
    assert map_keyval(Gdk.KEY_Return, 0) == (66, 0)
    assert map_keyval(Gdk.KEY_c, Gdk.ModifierType.CONTROL_MASK) == (31, META_CTRL_ON)
    assert map_keyval(Gdk.KEY_A, Gdk.ModifierType.SHIFT_MASK) == (29, META_SHIFT_ON)
    lock, t = ScrollAxisLock(), 100.0
    assert lock.feed(1.0, 2.0, t) == (0.0, 0.0), "undecided scroll must be held back"
    assert lock.feed(1.0, 9.0, t + 0.01) == (0.0, 11.0), "up/down gesture keeps only up/down, held travel included"
    assert lock.feed(30.0, 4.0, t + 0.02) == (0.0, 4.0), "sideways drift later in the gesture is dropped"
    assert lock.end() == (0.0, 0.0)
    assert lock.feed(-12.0, 3.0, t + 0.03) == (-12.0, 0.0), "sideways gesture stays sideways"
    assert lock.feed(-5.0, 20.0, t + 0.04) == (-5.0, 0.0)
    assert lock.feed(0.5, 8.0, t + 1.0) == (0.0, 8.0), "a pause starts a new gesture"
    lock.end()
    assert lock.feed(1.0, -3.0, t + 2.0) == (0.0, 0.0) and lock.end() == (0.0, -3.0), "short flick is not lost"
    print("SELF_TEST: OK")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pkg", default="")
    ap.add_argument("--mode", choices=("app", "mirror", "desktop"), default="app")
    ap.add_argument("--session", default="")
    ap.add_argument("--width", type=int, default=1150)
    ap.add_argument("--height", type=int, default=820)
    ap.add_argument("--dpi", type=int, default=180)
    ap.add_argument("--return-home", action="store_true")
    ap.add_argument("--notif-key", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        run_self_test()
        return

    sid = args.session or args.pkg or args.mode
    app_id, changed = ensure_desktop_entry(args.pkg, sid, mode=args.mode)
    if changed:
        time.sleep(0.15)

    notif_key_hex = args.notif_key if re.fullmatch(r"[0-9a-fA-F]{2,2048}", args.notif_key or "") else ""
    app = OffstageViewerApp(
        args.pkg,
        args.width,
        args.height,
        args.dpi,
        args.return_home,
        session_id=sid,
        app_id=app_id,
        mode=args.mode,
        notif_key_hex=notif_key_hex,
    )
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(lambda: (app.quit(), False)[1]))
    try:
        app.run(None)
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
