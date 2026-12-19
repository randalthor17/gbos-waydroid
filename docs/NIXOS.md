# NixOS

This covers the **phone link** (phone windows, notifications, files, sound: the "GNOME Integration" install, which needs no
Android on the PC). **Full GBOS** (the Googlebook desktop in Waydroid) is not packaged for NixOS yet, see
[Not done](#not-done).

Nothing here changes the Debian/Ubuntu route. The installer only learned to recognise Nix (`check` prints a `nix develop`
hint instead of an `apt` line), and the host scripts no longer assume `/bin/bash` or `/usr/bin/python3`.

## What is where

| | |
|---|---|
| `flake.nix` | dev shell, package, NixOS module, a module-evaluation check |
| `nix/package.nix` | `gbos-phonehub`: the scripts plus `gbos-python`, a wrapper with PyGObject, GTK 4, libadwaita, GStreamer and every tool the scripts call (adb, jdb, openssl, notify-send, nmcli, pw-cat, ...) |
| `nix/module.nix` | `services.gbos`: the five integration user services, rendered from the repository's own unit templates, and the firewall |

## 1. Build the phone apps (once, on your machine)

GBOS Cast and the phone helper are signed with a key generated on your machine, so they are not packaged. The dev shell has
the toolchain (JDK 21). The pinned `aapt2` is a generic Linux binary from Maven, so it needs `programs.nix-ld.enable = true`:

```sh
nix develop
python3 installer/gbos-install.py check --gnome        # should end with "RESULT: ready"
python3 installer/gbos-install.py fetch   --gnome --downloads ~/gbos/downloads    # ~220 MB, sha256-pinned
python3 installer/gbos-install.py prepare --gnome --downloads ~/gbos/downloads --work ~/gbos/build
install -D ~/gbos/build/touch_injector/build/gb-touch.jar ~/.local/share/gbos/phonehub/touch/gb-touch.jar
```

Keep `~/gbos/build/svc_stub_apk/stub.p12`: apps you rebuild later must be signed with the same key.

## 2. Enable the services

```nix
# flake.nix
inputs.gbos.url = "github:randalthor17/gbos-waydroid";

# a NixOS module
{ inputs, ... }: {
  imports = [ inputs.gbos.nixosModules.default ];
  services.gbos = {
    enable = true;
    firewall.interfaces = [ "wlp3s0" ];   # only networks you trust; empty = no port is opened
  };
}
```

Log out and in (or `systemctl --user daemon-reload`), then `systemctl --user status gb-link-daemon`.

Options worth knowing: `touchJar` (path of the helper if not in the default place), `viewPorts` (the range each phone
window's video listener uses; the firewall opens exactly it), `extraEnvironment` (anything from
`host/config/gbos.env.example`, for example `GB_PHONE_IP`).

## 3. Pair the phone

```sh
gbos-phone-setup --connect IP:PORT --work ~/gbos/build     # phone: Developer options > Wireless debugging
```

`gbos-phone-pair` shows the pairing QR code. The phone needs Android 14+; see [TUTORIAL-adb](TUTORIAL-adb.md).

## Not a GNOME desktop?

Phone windows, notifications, sound and the re-arm server work on any Wayland compositor (checked on niri). Not available:
the top-bar menu and the "Continue ..." dock launcher (GNOME Shell only). The phone's files are served as WebDAV on
`127.0.0.1:8141`; without GNOME Files open them with `gio mount dav://127.0.0.1:8141/` (the module turns `gvfs` on) or any
WebDAV client.

## Not done

* **Full GBOS on NixOS.** Needs, at least: `virtualisation.waydroid.enable`; a kernel with the legacy iptables tables (see below); the root services `lan`, `wifi`, `bt`, `share` as NixOS options instead of
  `host/system/*` plus `install-host.sh system`; and a CPU with `avx_vnni` (Intel 12th gen or newer), or one with `avx512_vnni` such as AMD Zen 4 (handled by
  `installer/vnni_compat.py`, see [UNSUPPORTED-HARDWARE](UNSUPPORTED-HARDWARE.md)), or the slow emulation module. The rest is not written.
* **Packaging the phone apps** reproducibly (they depend on a per-user signing key).
* The trusted-networks firewall watcher (`gb-firewall.sh`) is replaced by `firewall.interfaces`, which is static.

## Kernel support without rebuilding the kernel

Two things Android needs from the host kernel are missing from nixpkgs kernels. Both are built as out-of-tree modules against your kernel's own build tree
(`nix/netfilter-legacy.nix`, `nix/secctx.nix`) and enabled together:

```nix
imports = [ inputs.gbos.nixosModules.kernel ];
services.gbos.kernelSupport.enable = true;
```

* **Legacy iptables tables.** Android's `netd` uses the legacy iptables API; without it the container boots with no working network. 11 modules
  (`x_tables`, `ip_tables`, `ip6_tables`, `iptable_{filter,nat,mangle,raw}`, `ip6table_{...}`), same method as `kernel/gbos-netfilter-legacy.py`. `x_tables` is rebuilt
  with `NETFILTER_XTABLES_LEGACY` defined, which only adds exports; the build fails if an existing export changes checksum, and checks vermagic. Needs a reboot (`x_tables` is in use).
* **Binder security context** (`gbos_secctx_generic`, `kernel/secctx/gbos_secctx_generic.c`). `keystore2` asks binder for each caller's security context. With no active
  LSM (the NixOS default: lockdown, capability, landlock, yama, bpf, ima) the lookup fails, `keystore2` dies and so does `system_server`. A kprobe on
  `security_secid_to_secctx()` answers only the lookup that can never succeed (secid 0) with a fixed string. The project's own `gbos_secctx` hooks AppArmor's function and does nothing
  unless AppArmor is the active LSM. `services.gbos.kernelSupport.secctx = false` leaves it out. Both modules are unsigned, so they taint the kernel and need unenforced module signatures.

* **Run-time instruction emulation** (`services.gbos.kernelSupport.vexemu = true`, off by default; `nix/vexemu.nix`). The project's `gbos_vexemu` emulates AVX-VNNI (and GFNI/VAES/VPCLMULQDQ/AVX-IFMA/SHA-NI) when a
  program executes an instruction the CPU lacks. The image build already rewrites every VNNI instruction in the system tree and APEXes, but ~15,000 sites live in native
  libraries inside signed APKs (TensorFlow Lite, MediaPipe, Lens, the keyboard, Messages, Photos, Chrome's library), which cannot be changed without breaking the app's signature. Most of them probably never run on a
  CPU like Zen 4 (they dispatch on `cpuid`), and this catches the rest. Measured on a Ryzen 5 7600: 0.69 µs per trapped instruction in a loop, 0.20 µs in straight-line runs; all 264 instruction forms of
  `tools/test-vnni-compat.py`'s generator give the right result unmodified. The arithmetic comes from a pinned third-party GPL-2.0 patch fetched by hash.

The `getcon()`/`getpidcon()` failure that follows from having no LSM is fixed inside the image (`recipe/patch-libselinux-getcon.py`, applied by `gbos-overlay.sh`), so no host security module is needed.
