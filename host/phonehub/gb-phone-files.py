#!/usr/bin/env python3
"""gb-phone-files.py: the phone's storage in GNOME Files as "Pixel 7", with or without GBOS running.

    Files (gvfs WebDAV) --http--> 127.0.0.1:8141 (this) --TLS, pinned--> phone helper PhoneFiles :8140

GNOME opens WebDAV natively, so this serves the phone's storage as a local WebDAV share and relays every request to the
phone helper over TLS (gbos_files_tls). While the phone answers, a sidebar entry named after the phone is added; when the
phone has been gone a while it is removed, as GBOS's own Files does with its "Pixel 7".

Opening the entry mounts the share, and GNOME lists that mount as a second entry named "<host>:<port>" (it cannot be
renamed or hidden). So once no Files window shows the phone and the share has been unused for IDLE_DISCONNECT seconds,
it is unmounted again and only the named entry is left.

Why not GBOS's own phone storage: that is Google's cross-device link, which exists only inside GBOS and moved about
0.2 MB/s (MEASURED 2026-12-03).

The local server listens on loopback only and has no password: on this single-user laptop the same user's file
manager is the only client. The phone helper's token is the credential on the network side.
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "lib"))
import gbos_env  # noqa: E402
import gbos_files_tls  # noqa: E402

import email.utils
import hashlib
import html
import mimetypes
import os
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PHONE_PORT = 8140
DAV_PORT = int(os.environ.get("GB_FILES_PORT", "8141"))
READ_CHUNK = 4 << 20
_LOCAL_HOST = re.compile(r"(?:[a-z0-9-]+\.localhost|localhost|127\.0\.0\.1|\[::1\])(?::%d)?" % DAV_PORT)
OFFLINE_GRACE = 30          # seconds without the phone before the sidebar entry goes (a Wi-Fi blip keeps it)
IDLE_DISCONNECT = int(os.environ.get("GB_FILES_IDLE", "120"))   # unused this long, and in no Files window: unmount
_last_use = 0.0             # monotonic time of the last request from Files (0: none since the start)
BOOKMARKS = os.path.join(os.path.expanduser("~"), ".config", "gtk-3.0", "bookmarks")


def log(msg):
    print(f"[gb-phone-files] {msg}", flush=True)


class PhoneError(Exception):
    """The phone answered ERR <reason>."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Offline(Exception):
    """No connection to the phone's file server."""


def _q(p):
    return urllib.parse.quote(p, safe="")


class _Conn:
    def __init__(self, ip, token):
        raw = socket.create_connection((ip, PHONE_PORT), timeout=5)
        try:
            self.sock = gbos_files_tls.client_context().wrap_socket(raw)
            # The context already trusts only our certificate; check the exact one too (belt and braces).
            der = self.sock.getpeercert(binary_form=True)
            if hashlib.sha256(der).hexdigest() != gbos_files_tls.pinned_fingerprint():
                raise Offline("phone presented a different certificate")
        except Exception:
            raw.close()
            raise
        self.sock.settimeout(60)
        self.rf = self.sock.makefile("rb", buffering=1 << 16)
        self.ip, self.token = ip, token

    def send(self, line):
        self.sock.sendall(f"{self.token} {line}\n".encode())

    def line(self):
        b = self.rf.readline(65536)
        if not b:
            raise Offline("connection closed")
        return b.decode("utf-8", "replace").rstrip("\n")

    def ok(self):
        r = self.line()
        if r.startswith("ERR"):
            raise PhoneError(r[4:].strip() or "error")
        if not r.startswith("OK"):
            raise Offline(f"bad reply {r[:40]!r}")
        return r[3:]

    def readn(self, n):
        out = bytearray()
        while len(out) < n:
            b = self.rf.read(n - len(out))
            if not b:
                raise Offline("connection closed mid-read")
            out += b
        return bytes(out)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Phone:
    """A small pool of TLS connections to the phone's file server; each request takes one."""

    def __init__(self):
        self.lock = threading.Lock()
        self.idle = []
        self.name = "Phone"

    @staticmethod
    def _target():
        ip = (gbos_env._read_trimmed(gbos_env.run_path("gb-appcast-phone-ip"))
              or gbos_env._read_trimmed(os.path.join(gbos_env.STATE, "phone-ip")))
        token = gbos_env._read_trimmed(os.path.join(gbos_env.STATE, "agent-token"))
        return ip, token

    def _take(self):
        ip, token = self._target()
        if not ip or not token or not os.path.exists(gbos_files_tls.cert_path()):
            raise Offline("no phone address, token or certificate yet")
        with self.lock:
            while self.idle:
                c = self.idle.pop()
                if c.ip == ip and c.token == token:
                    return c
                c.close()
        try:
            return _Conn(ip, token)
        except (OSError, Offline) as e:
            raise Offline(str(e))

    def _give(self, c):
        with self.lock:
            if len(self.idle) < 4:
                self.idle.append(c)
                return
        c.close()

    def call(self, fn):
        """Run fn(conn); a broken connection is dropped (one retry on a fresh one), a phone ERR is passed on."""
        for attempt in (0, 1):
            c = self._take()
            try:
                r = fn(c)
            except PhoneError:
                self._give(c)
                raise
            except (OSError, Offline, ValueError) as e:
                c.close()
                if attempt:
                    raise Offline(str(e))
                continue
            self._give(c)
            return r

    def drop_all(self):
        with self.lock:
            for c in self.idle:
                c.close()
            self.idle = []

    # ---- operations (paths are relative to the phone's storage root, "/"-separated)
    def hello(self):
        def f(c):
            c.send("hello")
            parts = c.ok().split()
            return urllib.parse.unquote_plus(parts[2]) if len(parts) > 2 else "Phone"
        self.name = self.call(f)
        return self.name

    def stat(self, p):
        def f(c):
            c.send(f"stat {_q(p)}")
            try:
                kind, size, mtime = c.ok().split()
            except PhoneError as e:
                if e.reason == "notfound":
                    return None
                raise
            return kind == "d", int(size), int(mtime)
        return self.call(f)

    def list(self, p):
        def f(c):
            c.send(f"list {_q(p)}")
            n = int(c.ok())
            out = []
            for _ in range(n):
                kind, size, mtime, name = c.line().split("\t", 3)
                out.append((name, kind == "d", int(size), int(mtime)))
            return out
        return self.call(f)

    def read(self, p, off, length):
        def f(c):
            c.send(f"read {_q(p)} {off} {length}")
            n = int(c.ok())
            return c.readn(n)
        return self.call(f)

    def put(self, p, chunks):
        """Upload from an iterator of byte chunks. Not retried: the body can only be read once."""
        c = self._take()
        try:
            c.send(f"put {_q(p)}")
            try:
                for b in chunks:
                    if b:
                        c.sock.sendall(f"{len(b)}\n".encode() + b)
            except _ClientGone:
                # Files gave up half way: tell the phone to drop its temp file, then pass the news up.
                try:
                    c.sock.sendall(b"-1\n")
                    c.line()
                    self._give(c)
                except (OSError, Offline):
                    c.close()
                raise
            c.sock.sendall(b"0\n")
            r = c.ok()
        except PhoneError:
            self._give(c)
            raise
        except (OSError, Offline, ValueError) as e:
            c.close()
            raise Offline(str(e))
        self._give(c)
        return r

    def simple(self, line):
        def f(c):
            c.send(line)
            return c.ok()
        return self.call(f)


class _ClientGone(Exception):
    """Files stopped sending an upload half way."""


PHONE = Phone()


def _clean(urlpath):
    """URL path -> phone-relative path, or None if it tries to climb out."""
    p = urllib.parse.unquote(urllib.parse.urlsplit(urlpath).path)
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        return None
    return "/".join(parts)


def _href(rel, is_dir):
    h = "/" + urllib.parse.quote(rel)
    if is_dir and not h.endswith("/"):
        h += "/"
    return h


def _httpdate(ms):
    return email.utils.formatdate(ms / 1000.0, usegmt=True)


class Dav(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "gb-phone-files"

    def log_message(self, fmt, *args):
        pass                                    # one line per request would swamp the journal; errors are logged

    def parse_request(self):
        if not super().parse_request():
            return False
        # Loopback only stops other machines. A web page could still reach this server through DNS rebinding (its own
        # name re-pointed at 127.0.0.1), but its requests then carry its own name in Host: only ours is accepted.
        host = (self.headers.get("Host") or "").strip().lower()
        if not _LOCAL_HOST.fullmatch(host):
            self.close_connection = True
            self._send(403, b"forbidden")
            return False
        global _last_use
        _last_use = time.monotonic()
        return True

    # ---- helpers
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if body or code not in (204, 304):
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _discard_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:
            b = self.rfile.read(min(n, 65536))
            if not b:
                break
            n -= len(b)
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            for _ in self._chunked():
                pass

    def _chunked(self):
        while True:
            size_line = self.rfile.readline(1024)
            if not size_line:
                raise _ClientGone()
            n = int(size_line.split(b";")[0].strip() or b"0", 16)
            if n == 0:
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass                        # trailers
                return
            left = n
            while left:
                b = self.rfile.read(min(left, 1 << 20))
                if not b:
                    raise _ClientGone()
                left -= len(b)
                yield b
            self.rfile.readline(16)             # CRLF after the chunk

    def _body_chunks(self):
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            yield from self._chunked()
            return
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:
            b = self.rfile.read(min(n, 1 << 20))
            if not b:
                raise _ClientGone()
            n -= len(b)
            yield b

    def _rel(self):
        rel = _clean(self.path)
        if rel is None:
            self._send(403, b"forbidden")
        return rel

    def _guard(self, fn):
        try:
            fn()
        except Offline as e:
            log(f"{self.command} {self.path}: phone offline ({e})")
            self.close_connection = True
            self._send(503, b"phone not reachable")
        except PhoneError as e:
            code = {"notfound": 404, "exists": 405, "noparent": 409, "root": 403, "isdir": 405,
                    "notdir": 404, "intoself": 403}.get(e.reason.split(":")[0], 500)
            if code == 500:
                log(f"{self.command} {self.path}: phone error {e.reason}")
            self._send(code, e.reason.encode())
        except _ClientGone:
            self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    # ---- WebDAV
    def do_OPTIONS(self):
        self._discard_body()
        self._send(200, headers={"DAV": "1", "MS-Author-Via": "DAV",
                                 "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, MOVE, COPY, PROPFIND, PROPPATCH"})

    def do_PROPFIND(self):
        def run():
            self._discard_body()
            rel = self._rel()
            if rel is None:
                return
            st = PHONE.stat(rel)
            if st is None:
                self._send(404, b"not found")
                return
            is_dir, size, mtime = st
            entries = [(rel, is_dir, size, mtime)]
            if is_dir and self.headers.get("Depth", "infinity") != "0":
                for name, d, s, m in PHONE.list(rel):
                    entries.append(((rel + "/" + name) if rel else name, d, s, m))
            quota = None
            if rel == "" :
                try:
                    free, total = (int(x) for x in PHONE.simple("space").split())
                    quota = (free, max(0, total - free))
                except (PhoneError, ValueError):
                    pass
            parts = ['<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:">']
            for r, d, s, m in entries:
                name = r.rsplit("/", 1)[-1] if r else PHONE.name
                props = [f"<D:displayname>{html.escape(name)}</D:displayname>",
                         f"<D:getlastmodified>{_httpdate(m)}</D:getlastmodified>",
                         f'<D:getetag>"{s:x}-{m:x}"</D:getetag>']
                if d:
                    props.append("<D:resourcetype><D:collection/></D:resourcetype>")
                else:
                    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                    props += ["<D:resourcetype/>", f"<D:getcontentlength>{s}</D:getcontentlength>",
                              f"<D:getcontenttype>{ctype}</D:getcontenttype>"]
                if quota and r == rel:
                    props += [f"<D:quota-available-bytes>{quota[0]}</D:quota-available-bytes>",
                              f"<D:quota-used-bytes>{quota[1]}</D:quota-used-bytes>"]
                parts.append(f"<D:response><D:href>{html.escape(_href(r, d))}</D:href><D:propstat><D:prop>"
                             + "".join(props) + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")
            parts.append("</D:multistatus>")
            self._send(207, "".join(parts).encode("utf-8"), 'application/xml; charset="utf-8"')
        self._guard(run)

    def do_PROPPATCH(self):
        # Nothing to store (the phone keeps its own times); answer "done" for each property so copies don't fail.
        def run():
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            rel = self._rel()
            if rel is None:
                return
            names = []
            try:
                for el in ET.fromstring(body).iter():
                    if el.tag.endswith("}prop"):
                        names += [c.tag for c in el]
            except ET.ParseError:
                pass
            props = "".join(f'<x:{t.split("}")[-1]} xmlns:x="{t[1:].split("}")[0] if t.startswith("{") else "DAV:"}"/>'
                            for t in names)
            xml = ('<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:"><D:response>'
                   f"<D:href>{html.escape(_href(rel, False))}</D:href><D:propstat><D:prop>{props}</D:prop>"
                   "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response></D:multistatus>")
            self._send(207, xml.encode(), 'application/xml; charset="utf-8"')
        self._guard(run)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        def run():
            rel = self._rel()
            if rel is None:
                return
            st = PHONE.stat(rel)
            if st is None:
                self._send(404, b"not found")
                return
            is_dir, size, mtime = st
            if is_dir:
                self._send(405, b"folder")
                return
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and "," not in rng:
                a, _, b = rng[6:].partition("-")
                try:
                    if a:
                        start = int(a)
                        end = min(int(b), size - 1) if b else size - 1
                    elif b:
                        start = max(0, size - int(b))
                    if start > end or start >= size:
                        self._send(416, headers={"Content-Range": f"bytes */{size}"})
                        return
                    code = 206
                except ValueError:
                    start, end, code = 0, size - 1, 200
            length = max(0, end - start + 1)
            self.send_response(code)
            self.send_header("Content-Type", mimetypes.guess_type(rel)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Last-Modified", _httpdate(mtime))
            self.send_header("ETag", f'"{size:x}-{mtime:x}"')
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            pos, left = start, length
            while left > 0:
                b = PHONE.read(rel, pos, min(READ_CHUNK, left))
                if not b:
                    self.close_connection = True       # the file shrank under us; the length promised is short
                    return
                self.wfile.write(b)
                pos += len(b)
                left -= len(b)
        self._guard(run)

    def do_PUT(self):
        def run():
            rel = self._rel()
            if rel is None:
                self._discard_body()
                return
            existed = PHONE.stat(rel) is not None
            PHONE.put(rel, self._body_chunks())
            self._send(204 if existed else 201)
        self._guard(run)

    def do_DELETE(self):
        def run():
            self._discard_body()
            rel = self._rel()
            if rel is not None:
                PHONE.simple(f"delete {_q(rel)}")
                self._send(204)
        self._guard(run)

    def do_MKCOL(self):
        def run():
            if int(self.headers.get("Content-Length") or 0):
                self._discard_body()
                self._send(415, b"no body expected")
                return
            rel = self._rel()
            if rel is not None:
                PHONE.simple(f"mkdir {_q(rel)}")
                self._send(201)
        self._guard(run)

    def _move_copy(self, op):
        def run():
            self._discard_body()
            rel = self._rel()
            if rel is None:
                return
            dest = self.headers.get("Destination")
            drel = _clean(dest) if dest else None
            if drel is None:
                self._send(400, b"bad destination")
                return
            ow = "0" if (self.headers.get("Overwrite") or "T").upper() == "F" else "1"
            try:
                r = PHONE.simple(f"{op} {_q(rel)} {_q(drel)} {ow}")
            except PhoneError as e:
                if e.reason == "exists":
                    self._send(412, b"destination exists")
                    return
                raise
            self._send(204 if r.strip() == "replaced" else 201)
        self._guard(run)

    def do_MOVE(self):
        self._move_copy("move")

    def do_COPY(self):
        self._move_copy("copy")


# ---------------------------------------------------------------- the sidebar entry

def _bookmark_lines():
    try:
        with open(BOOKMARKS) as f:
            return f.read().splitlines()
    except OSError:
        return []


def _write_bookmarks(lines):
    os.makedirs(os.path.dirname(BOOKMARKS), exist_ok=True)
    tmp = BOOKMARKS + ".gbtmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(tmp, BOOKMARKS)


def dav_uri(name):
    """dav://pixel-7.localhost:8141/: GNOME names a WebDAV mount "<host>:<port>", and every *.localhost name resolves
    to this machine (nss-myhostname), so the mount reads as the phone rather than as 127.0.0.1."""
    slug = "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-") or "phone"
    return f"dav://{slug}.localhost:{DAV_PORT}/"


def _ours(line):
    uri = line.split(" ", 1)[0]
    return uri.startswith("dav://") and (uri.endswith(f".localhost:{DAV_PORT}/") or uri == f"dav://127.0.0.1:{DAV_PORT}/")


def set_bookmark(name):
    lines = [ln for ln in _bookmark_lines() if not _ours(ln)]
    _write_bookmarks(lines + [f"{dav_uri(name)} {name}"] if name else lines)


def _gio(*args):
    try:
        return subprocess.run(["gio", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"gio {' '.join(args)}: {e}")
        return None


def files_window_shows(uri):
    """A Files window is showing something under URI. Asks Files itself (org.freedesktop.FileManager1, which the
    desktop icons use too), and only when it is running: calling the name would start it. When unsure: True."""
    def call(*args):
        r = subprocess.run(["gdbus", "call", "--session", *args], capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            raise OSError(r.stderr.strip())
        return r.stdout
    try:
        if "true" not in call("--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                              "--method", "org.freedesktop.DBus.NameHasOwner", "org.freedesktop.FileManager1"):
            return False
        return uri.rstrip("/") in call("--dest", "org.freedesktop.FileManager1", "--object-path", "/org/freedesktop/FileManager1",
                                       "--method", "org.freedesktop.DBus.Properties.Get", "org.freedesktop.FileManager1",
                                       "OpenWindowsWithLocations")
    except (OSError, subprocess.SubprocessError):
        return True


class IdleDisconnect:
    """Unmounts the share once Files has stopped using it (see the module docstring)."""

    def __init__(self):
        self.done = 0.0            # the _last_use already dealt with: nothing to do until Files uses the share again
        self.next_check = 0.0

    def tick(self, name):
        now = time.monotonic()
        if not name or _last_use <= self.done or now - _last_use < IDLE_DISCONNECT or now < self.next_check:
            return
        uri = dav_uri(name)
        if files_window_shows(uri):
            self.next_check = now + 30
            return
        seen = _last_use
        r = _gio("mount", "-u", uri)
        err = (r.stderr or "").strip() if r else "gio failed"
        if r and r.returncode == 0:
            log(f"{name}: unused for {IDLE_DISCONNECT} s and in no Files window: disconnected (the sidebar entry stays)")
        elif "busy" in err.lower():
            self.next_check = now + 60          # an app still has a file from the phone open: try again later
            return
        self.done = seen                        # unmounted, or it was not mounted at all


def mount_loop(stop):
    shown = None          # the name the sidebar entry was added under
    last_ok = 0.0
    idle = IdleDisconnect()
    while not stop.is_set():
        try:
            name = PHONE.hello()
            last_ok = time.monotonic()
            if shown != name:
                # Only the sidebar entry: Files mounts it when it is opened (a mount made up front would sit in the
                # sidebar as a second, "<host>:<port>" entry the whole time).
                set_bookmark(name)
                shown = name
                log(f"{name} reachable: sidebar entry added")
        except (Offline, PhoneError) as e:
            PHONE.drop_all()
            if shown and time.monotonic() - last_ok > OFFLINE_GRACE:
                hide(shown)
                shown = None
                log(f"phone gone ({e}): sidebar entry removed")
        except Exception as e:
            log(f"watch: {type(e).__name__}: {e}")
        try:
            idle.tick(shown)
        except Exception as e:
            log(f"idle disconnect: {type(e).__name__}: {e}")
        stop.wait(5)


def hide(name=None):
    if name:
        _gio("mount", "-u", dav_uri(name))
    for ln in _bookmark_lines():
        if _ours(ln):
            _gio("mount", "-u", ln.split(" ", 1)[0])
    set_bookmark(None)


def main():
    if not gbos_files_tls.ensure():
        log("FATAL: could not create the TLS identity (is openssl installed?)")
        return 1
    srv = ThreadingHTTPServer(("127.0.0.1", DAV_PORT), Dav)
    srv.daemon_threads = True
    servers = [srv]
    try:
        # *.localhost resolves to ::1 first here (MEASURED 2026-12-03), so listen on both loopbacks.
        class V6(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        v6 = V6(("::1", DAV_PORT), Dav)
        v6.daemon_threads = True
        threading.Thread(target=v6.serve_forever, daemon=True, name="gb-files-v6").start()
        servers.append(v6)
    except OSError as e:
        log(f"no IPv6 loopback ({e}); IPv4 only")
    stop = threading.Event()

    def on_term(*_):
        stop.set()
        for s_ in servers:
            threading.Thread(target=s_.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    threading.Thread(target=mount_loop, args=(stop,), daemon=True, name="gb-files-watch").start()
    log(f"serving the phone's storage on http://127.0.0.1:{DAV_PORT}/ and [::1]:{DAV_PORT}")
    try:
        srv.serve_forever()
    finally:
        hide()
        log("stopped: sidebar entry removed")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
