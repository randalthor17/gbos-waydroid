#!/usr/bin/env python3
"""Unit test for native/gb-zygote-stub."""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time


def recv_exact(sock, n):
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise AssertionError(f"unexpected EOF after {len(out)}/{n} bytes")
        out.extend(chunk)
    return bytes(out)


def check_protocol(sock):
    # 1. --query-abi-list -> 4-byte BE len 4 + b"none"
    sock.sendall(b"1\n--query-abi-list\n")
    raw_len = recv_exact(sock, 4)
    (n,) = struct.unpack(">I", raw_len)
    assert n == 4, f"expected abi len 4, got {n}"
    abi = recv_exact(sock, n)
    assert abi == b"none", f"expected b'none', got {abi!r}"

    # 2. --boot-completed -> 4-byte BE 0
    sock.sendall(b"1\n--boot-completed\n")
    assert recv_exact(sock, 4) == b"\x00\x00\x00\x00"

    # 3. --usap-pool-enabled=false -> 4-byte BE 0
    sock.sendall(b"1\n--usap-pool-enabled=false\n")
    assert recv_exact(sock, 4) == b"\x00\x00\x00\x00"

    # 4. Multi-kilobyte --set-api-denylist-exemptions payload -> 4-byte BE 0
    payload = (
        "3\n"
        "--set-api-denylist-exemptions\n"
        + ("Lfoo/bar/Baz;" * 650) + "\n"
        + ("Lcom/example/Qux;" * 500) + "\n"
    ).encode()
    sock.sendall(payload)
    assert recv_exact(sock, 4) == b"\x00\x00\x00\x00"


def main():
    default_bin = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "native", "out", "gb-zygote-stub")
    bin_path = sys.argv[1] if len(sys.argv) > 1 else default_bin

    # Test 1-4 over socket.socketpair(--fd)
    s_parent, s_child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    p = subprocess.Popen([bin_path, "--fd", str(s_child.fileno())], pass_fds=(s_child.fileno(),))
    s_child.close()
    try:
        s_parent.settimeout(3.0)
        check_protocol(s_parent)
        s_parent.close()
        rc = p.wait(timeout=3.0)
        assert rc == 0, f"expected clean exit after socketpair close, got {rc}"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()

    # Test 5: Listener socket mode (ANDROID_SOCKET_zygote_secondary) + reconnects
    with tempfile.TemporaryDirectory() as d:
        sock_path = os.path.join(d, "zygote_secondary")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        env = dict(os.environ, ANDROID_SOCKET_zygote_secondary=str(srv.fileno()))
        p2 = subprocess.Popen([bin_path], pass_fds=(srv.fileno(),), env=env)
        srv.close()
        try:
            c1 = None
            deadline = time.monotonic() + 2.0
            while True:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(3.0)
                try:
                    s.connect(sock_path)
                    c1 = s
                    break
                except ConnectionRefusedError:
                    s.close()
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            check_protocol(c1)

            c2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            c2.settimeout(3.0)
            c2.connect(sock_path)
            check_protocol(c2)

            c1.close()
            c2.close()

            c3 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            c3.settimeout(3.0)
            c3.connect(sock_path)
            check_protocol(c3)
            c3.close()
        finally:
            p2.terminate()
            p2.wait(timeout=3.0)

    print("test-zygote-stub: all checks passed")


if __name__ == "__main__":
    main()
