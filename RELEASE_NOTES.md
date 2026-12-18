# GBOS Experience Stack for Linux — v0.8.0-pre

Preview release. The big changes: **Android 17 underneath**, from a newer Googlebook image and an Android 17 vendor
image, installed from the installer's new **Upgrade GBOS** button; **ARM apps work again** on the new image; and a
**shared folder** that the PC and GBOS both see.

**Preview quality.** Built and run on the developer's two machines (a Debian 13 laptop and an HP Chromebook x360 with
Ubuntu 26.04) and one Pixel 7. Expect to read the docs and do some troubleshooting. Back up first: on a new install,
`gbos-image.sh` resets Waydroid.

**Prerequisite:** for full GBOS, a working Waydroid install, binder included. GNOME Integration needs no Waydroid.

> **Upgrading from v0.7.0-pre?** `git pull`, run **Update** in the installer, then reopen it and press
> **Upgrade GBOS**. Your accounts, apps and data stay. See [Upgrading](#upgrading-from-v070-pre).

## New since v0.7.0-pre

### Android 17 underneath

- GBOS now runs on Googlebook **17.CL3B.260622.301.R2** with an **Android 17 vendor image** (LineageOS 24.0 for
  Waydroid, WayDroid-ATV build 20261017). Before, it ran on an older Googlebook image with an Android 16 vendor image.
- **Upgrade GBOS** on the installer's Update page does the whole move: it downloads only the images that changed,
  saves your current GBOS, installs the new one, starts it and checks that it works. Then you press **Keep it**, or
  **Go back** to have everything as it was. If the upgrade is cut off, the page offers to finish it or go back.
- GBOS runs without sensors on the new vendor image, which would otherwise show Android ten made-up ones.

### ARM apps

On the new Googlebook image, Google's ARM translator needs a piece the image doesn't ship, so ARM-only apps crashed
on start. GBOS now builds that piece from Android's open source and puts it in place. Two ARM-only games were tested
and play.

### GBOS Shared

A folder named **GBOS Shared** in your home folder that GBOS sees as well. It shows in the sidebar of GBOS's Files
app and in Android's file picker, with your PC's name under it, and in the sidebar of your PC's Files. Both sides see
the same files, with nothing copied. It's a switch on the installer's Host services step, on by default. Inside GBOS,
apps reach it through the file picker, not by path.

### Startup and memory

- Android's low-memory killer read a PC's swap as nearly full when it was nearly empty, and killed apps all through
  startup (about 220 in the first minutes, and the login screen restarted over and over). It now reads the real free
  swap: no kills at startup.
- At most 50 apps stay cached in the background, so memory comes back after a busy start.
- Fixed a crash of Android's system when the phone reconnected after the PC slept.

### Phone link

- When Google's Cross-Device link inside GBOS got stuck dropping every 45 seconds ("Looking for your nearby
  devices"), it now recovers by itself.
- After GBOS restarts, the phone link reconnects right away instead of waiting out an earlier back-off. App Cast no
  longer needs **Reconnect** after a restart.
- **Pair phone** in the dialer: when calls need the phone paired again, it opens the phone's "Pair new device" page in
  a phone window next to the PC's Bluetooth settings. It asks for the PIN if the phone is locked. Once they pair, it
  closes both and reopens the dialer.
- The phone's second entry in Files goes away again a couple of minutes after Files stops showing the phone.

### Fixes

- **Starting GBOS cut off the PC's own FUSE mounts**: GNOME's network folders, the Flatpak file portal, AppImages.
  Android aborted every FUSE connection on the machine at boot. It no longer does.
- A closed app could leave its window on the PC, frozen. It now clears within a few seconds.
- Bluetooth no longer falls back to Android's simulated radio when GBOS is slow to get a network at boot.
- The LAN service found the wrong data folder on some installs.

### Installer

- `try.sh` is now `gbos-image.sh` and `bake-apps.sh` is now `gbos-overlay.sh`. The old names still work.
- The Update page has two parts: **GBOS System Update** (a new base image: Upgrade GBOS, Keep it, Go back) and
  **Features and fixes** (everything else).
- Wording and output cleaned up throughout.

## What's in this release

- **Source** (`gbos-0.8.0-pre-src.tar.gz`): the whole repository.
- **Prebuilt Android binaries** (`input-bridge`, `vpd-stub`, `libgb-sf-waydroid.so`, `libgb-hwc-waydroid.so`,
  `libnative_bridge_vdso.so`, `vulkan.hybrid64.so`), checked against the committed [`prebuilt.sha256`](prebuilt.sha256)
  on download. New in this release: `libgb-hwc-waydroid.so` (works with both vendor images) and
  `libnative_bridge_vdso.so` (the ARM translator's missing piece). The others are the same as in v0.7.0-pre.

```sh
installer/gbos-install.py fetch-prebuilt \
  --url https://github.com/thewraith420/gbos-waydroid/releases/download/v0.8.0-pre --dest DIR
```

GBOS Cast (1.38) and the phone helper (v63) are built from source by the installer.

## Upgrading from v0.7.0-pre

You don't need to reinstall, and **don't run `gbos-image.sh` by hand** on its own (on a new install it resets
Waydroid).

1. `git pull` in your copy of the repository.
2. Open the installer (`installer/gbos-installer-gui.py`), go to **Update**, press **Check for updates**, then
   **Update features**. This brings the new installer and leaves GBOS itself alone. Have **Wireless debugging** on, so
   the phone gets helper v63.
3. Close and reopen the installer. The Update page now shows **Upgrade GBOS**. It downloads about 8 GB (the
   Googlebook image and the vendor image), so use a fast network and keep the PC plugged in. It asks for your
   password once the download is done, and waits for you.
4. GBOS starts on Android 17. Use it for a while, then press **Keep it** (deletes the saved copy and frees its space)
   or **Go back**.
5. Log out and back in if it offers to, so GNOME loads the new extension.

In a terminal: `installer/gbos-install.py update status`, then `installer/gbos-install.py update`, as your normal user
(never with sudo). For the upgrade itself, see [docs/INSTALL.md](docs/INSTALL.md).

Coming from an older version? Read the [releases page](https://github.com/thewraith420/gbos-waydroid/releases):
v0.5.0-pre encrypted the phone link, and the phone has to be paired again.

## Known limits

- **Upgrade GBOS has had few runs.** It moved one PC to the newer Googlebook image. The move to the Android 17 vendor
  image was done by hand on the other. Until you press **Keep it**, it needs free disk space for both copies of GBOS.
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
