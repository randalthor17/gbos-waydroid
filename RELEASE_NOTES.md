# GBOS Experience Stack for Linux — v0.8.2-pre

A fix release for multi-window mode, on top of
[v0.8.1-pre](https://github.com/thewraith420/gbos-waydroid/releases/tag/v0.8.1-pre) (touchscreen and network fixes) and
[v0.8.0-pre](https://github.com/thewraith420/gbos-waydroid/releases/tag/v0.8.0-pre) (Android 17 underneath, Upgrade GBOS,
ARM apps, GBOS Shared). Read their notes for everything that came with them.

**Preview quality.** Built and run on the developer's two machines (a Debian 13 laptop and an HP Chromebook x360 with
Ubuntu 26.04) and one Pixel 7. Expect to read the docs and do some troubleshooting.

## Fixes

- **Multi-window mode: apps opened from the PC's app menu showed only their title bar**, with the desktop showing
  through below it, while the app ran and played sound. On the newer Googlebook image Android draws its windows with
  rounded corners, which the PC's composer can't draw, so the app's picture never reached its window. In multi-window
  mode GBOS now gives windows square corners. The full GBOS window keeps its rounded ones.
- **Closing a window from the PC's app menu lagged** up to two seconds before it left the screen. It now goes about half a
  second after you press its X.

## What's in this release

- **Source** (`gbos-0.8.2-pre-src.tar.gz`): the whole repository.
- **Prebuilt Android binaries** (`input-bridge`, `vpd-stub`, `libgb-sf-waydroid.so`, `libgb-hwc-waydroid.so`,
  `libnative_bridge_vdso.so`, `vulkan.hybrid64.so`), checked against the committed [`prebuilt.sha256`](prebuilt.sha256)
  on download. They are the same as in v0.8.1-pre.

```sh
installer/gbos-install.py fetch-prebuilt \
  --url https://github.com/thewraith420/gbos-waydroid/releases/download/v0.8.2-pre --dest DIR
```

GBOS Cast (1.38) and the phone helper (v63) are built from source by the installer.

## Upgrading

- **From v0.8.0-pre or v0.8.1-pre:** `git pull`, then **Update features** on the installer's Update page (or
  `installer/gbos-install.py update`, as your normal user). It bakes the change in and restarts GBOS and the phone-link
  services (open phone windows close). No Upgrade GBOS this time.
- **From v0.7.0-pre:** follow [v0.8.0-pre's upgrade steps](https://github.com/thewraith420/gbos-waydroid/releases/tag/v0.8.0-pre):
  Update features, then reopen the installer and press **Upgrade GBOS**. The later fixes come along.

## Known limits

- **Upgrade GBOS has had few runs.** It moved one PC to the newer Googlebook image and later to the Android 17 vendor
  image. The other was moved by hand. Until you press **Keep it**, it needs free disk space for both copies of GBOS.
- In multi-window mode, a window that sits behind another may still feel heavier than it should.
- ARM apps were tested on Intel CPUs only.
- The first minute or two after GBOS starts can be slow while Android settles.
- Calls over Bluetooth have no echo cancellation, so headphones sound best. If people say you sound harsh, lower the
  microphone's input volume (about 40% worked here).
- While GBOS's Bluetooth is on, the PC itself has no Bluetooth, so calls can't be talked on the PC then.
- Only apps that use Android's standard call notification get Answer and Decline on the banner.
- At most four phone windows at a time, across all your PCs. Widgets don't count toward them.
- A clean install was not re-run for this release. The graphical installer has had few runs outside the developer's
  machines.

## Before you install

- **Full GBOS needs a recent CPU** (run on Intel 13th gen and an Intel N305). `gbos-install.py check` tells you before
  you download anything. GNOME Integration does not have this requirement.
- **`gbos-image.sh` resets Waydroid on a new install**, deleting existing accounts and apps.
  `installer/gbos-backup.py` saves and restores them.

## Legal

No Google, Lenovo, Lineage or Chromium binaries are included. The installer fetches each input from its original
publisher and patches your own copies. You are responsible for the license terms of what you download. Code is MIT,
except the GPL-2.0 kernel modules under `kernel/`. Unofficial; not affiliated with or endorsed by Google or Lenovo.
`libnative_bridge_vdso.so` is built from Android's open source (Apache 2.0).

## Earlier releases

See the [releases page](https://github.com/thewraith420/gbos-waydroid/releases).
