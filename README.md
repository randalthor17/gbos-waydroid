# GBOS Experience Stack for Linux

**Googlebook OS and your Android phone, on your Linux desktop.**

<img alt="Screenshot: a GNOME desktop with two phone apps in their own windows, the Phone Mirror window and the Phone Hub top-bar menu open" src="assets/readme/shot-hero.jpg" width="100%">

<sub>Screenshot: two phone apps in their own windows, Phone Mirror and the top-bar menu. Message details are covered.</sub>

GBOS is two things that work together:

* **Your phone, on your PC.** Mirror it, open its apps in their own windows, answer its notifications and calls, browse
  its files in GNOME Files. **None of this needs Android running on your PC.**
* **Googlebook OS, when you want it.** The Android 17 "Googlebook" system from a Lenovo Googlebook 15 recovery image,
  running inside [Waydroid](https://waydro.id) with Play Store, ARM apps, sound, Bluetooth and Google's own Phone Hub.

> [!WARNING]
> **Unofficial and experimental.** A hobby bring-up, developed and tested on one laptop (Debian 13, GNOME) and one phone
> (a Pixel 7). Not affiliated with or endorsed by Google, Lenovo or the Waydroid project. "Googlebook", "Android",
> "Pixel" and "Chromium" belong to their owners. Read [Security](#security) before using it.

[What you get](#your-phone-in-linux-windows) ·
[How it fits together](#how-it-fits-together) ·
[Requirements](#requirements) ·
[Install](#install) ·
[Security](#security) ·
[Not finished](#not-finished)

## Your phone, in Linux windows

* **Mirror** shows the phone's own screen, with Back, Home and Recent apps in the title bar. Closing the window sends
  the phone to its home screen; whatever was running keeps running.
* **App windows.** Open a phone app on its own virtual screen on the phone (we call it **Offstage**), shaped and scaled
  like the window, so the phone's own screen stays free. Several apps can be open at once, each with its own taskbar
  icon. Closing a window leaves the app running; the **Quit app** button stops it on the phone. One button switches
  between a phone-shaped and a desktop-shaped window. Up to four phone windows can be open at once (the phone's limit,
  shared by all your PCs); a fifth says so instead of opening empty.
* **Phone Desktop** is a desktop workspace streamed from your phone, also on phones that have no desktop mode of their
  own: your wallpaper, folders and app icons you can drag around, a searchable app drawer, a list of open windows, the
  notification shade, and your phone's **home-screen widgets**, which you can add, move and resize.
* **Mouse, keyboard and touchpad** work as you'd expect: type on your keyboard, scroll and swipe with two fingers, flick
  sideways in Mirror to go back.
* **Sound** plays on the PC while a window is open, or stays on the phone if you prefer.
* **Locked phone?** App windows need the phone unlocked once; you can enter its PIN from the PC. The PIN is only ever
  sent encrypted.

<img alt="Screenshot: the Phone Desktop window with app folders, a calendar, a verse-of-the-day widget and fitness widgets, and the Add Widget picker open" src="assets/readme/shot-phone-desktop.jpg" width="100%">

<sub>Screenshot of Phone Desktop with the widget picker open. One app icon was removed from the picture.</sub>

## Your phone, part of your desktop

<img align="right" width="300" alt="Screenshot: the GNOME top-bar Phone Hub menu with Desktop and Mirror buttons, a battery panel for the phone, a watch and earbuds, four switches, a search box, folded Recent and All Apps sections, four pinned apps and Ring phone" src="assets/readme/shot-menu.png">

* **Notifications** arrive as normal desktop notifications. Reply from the PC, clear one anywhere and it clears on the
  phone too, click one to open the app in a window. To leave an app out, add its package name to
  `~/.config/gbos/notification-blocklist`; the **Notifications** switch in the menu hides them all on this PC without
  clearing them on the phone.
* **Calls.** An incoming call shows a banner with **Answer** and **Decline** that stays up until you choose; once you're
  talking it offers **Hang up**. With the phone also connected over Bluetooth you can talk on the PC, call your contacts
  from a dialer in the top-bar menu and move a call over with **Talk here**. A call answered on the phone stays there.
* **Files.** The phone appears in the GNOME Files sidebar while it's reachable. Browse it, copy both ways, rename and
  delete, over an encrypted connection.
* **Phone widgets on the desktop.** Choose any of your phone's home-screen widgets with **Add widget** in the top-bar
  menu and it sits on the GNOME desktop, above the desktop icons and below your windows, updating when it changes on
  the phone. Click it as you would on the phone, scroll its lists with the mouse wheel or touchpad, and drag it
  anywhere. Resize it by dragging its corner handle or with **Wider**, **Narrower**, **Taller** and **Shorter** in the
  right-click menu: like on the phone's home screen, a bigger widget can show more. **Zoom in** and **Zoom out** only
  make the picture bigger or smaller. A click that opens an app opens it in a phone window, and a widget that asks for
  settings when you add it shows them in one. Each PC has its own widgets. While the phone is away, they keep their
  last picture, faded and marked "Phone not linked". Widgets don't count toward the four phone windows.

* **Media, battery and focus.** What's playing on the phone shows in the desktop's media controls. A **battery panel**
  lists the phone and every Bluetooth device connected to it that reports a battery (a watch, earbuds with left, right
  and case), plus Fast Pair earbuds near the phone, even with their case closed. A low-battery warning, two-way **Do Not
  Disturb** sync, **Ring phone** when you've lost it, and optionally locking the PC when the phone leaves.
* **Continue On.** The app open on your phone appears in the dock as "Continue …", and one click opens it in a window.
* **Top-bar menu (GNOME).** An optional Shell extension with the link status, Mirror and Desktop buttons, the battery
  panel, and your phone's apps: a search box, **Recent**, a **Pinned** row you fill by dragging up to four apps onto it,
  and the grid of all apps, each of them folding away. Switches for **Pocket mode** (phone screen dark and ignoring
  touches, but usable from the PC; it turns on by itself when you open something while the phone is locked, and off
  again when its windows close), audio on the laptop, notifications and Do Not Disturb sync.
* **More than one PC.** Pair one phone with several PCs. Notifications and media controls reach each of them, and an
  app open in a window on one PC moves over when you open it on another.
* **Quick Settings tile on the phone.** Tap **GBOS Cast** to start or stop casting without opening anything; stopping
  works even with the PC asleep or out of reach. Hold the tile to open the app.

<sub>The menu at right is a screenshot; device names are blurred.</sub>

<br clear="all">

<table>
<tr>
<td valign="top" width="57%"><img alt="Screenshot: a Continue Health icon in the desktop's top panel" src="assets/readme/shot-continue-on.jpg" width="500"></td>
<td valign="top" width="43%"><img alt="Screenshot: the phone's Quick Settings with the GBOS Cast tile showing Casting" src="assets/readme/shot-tile.jpg" width="380"></td>
</tr>
<tr>
<td valign="top"><b>Continue On</b>: the app open on the phone, one click away.</td>
<td valign="top"><b>The Quick Settings tile</b> on the phone, seen in Mirror.</td>
</tr>
</table>

## The whole Googlebook desktop

<img alt="Screenshot: the Googlebook desktop with the Phone Hub widget, the list of phone apps open from the taskbar, and the phone's calculator running in its own window" src="assets/readme/shot-gbos-desktop.jpg" width="100%">

<sub>Screenshot of GBOS with the Phone Hub widget, the phone's app list and the phone's Calculator in an App Cast window.</sub>

* The Googlebook desktop in one window, or **multi-window mode** where GBOS apps sit in your Linux app drawer and open
  in their own windows.
* **ARM apps run on x86.** The Googlebook image brings Google's own ARM translation layer. The install switches it on and
  adds a piece the image is missing, so there is no separate libhoudini or libndk script to add. 64-bit ARM (arm64) only: 32-bit-only apps
  won't run.
* Google account sign-in, Play Store, sound, real Bluetooth (your PC's adapter, Quick Share works), virtual Wi-Fi and a
  place on your LAN, and the Linux Terminal VM.
* Google's own **Phone Hub / Cross-Device** link: notification and Do Not Disturb sync, phone files, "Continue On" in the
  Googlebook taskbar, and a **Phone Hub widget** that shows the link and reconnects it.

<img alt="Screenshot: the GNOME app grid with Android apps from GBOS, marked with a blue badge, beside Linux apps" src="assets/readme/shot-app-grid.jpg" width="100%">

<sub>Screenshot of multi-window mode: GBOS apps (blue badge) in the GNOME app grid beside Linux apps.</sub>

| Works with GBOS shut down | Needs GBOS running |
|---|---|
| Mirror, app windows, Phone Desktop | The Googlebook desktop and its apps |
| Desktop notifications, calls, media controls, battery panel, phone widgets on the desktop, Do Not Disturb sync, Ring phone | Google's Cross-Device features inside GBOS |
| Phone files in GNOME Files | The Continue On pill in the Googlebook taskbar |
| "Continue …" launcher in the Linux dock | |
| The list of phone apps, and opening the exact screen behind a clicked notification | |

## How it fits together

<img alt="Diagram: the phone runs the GBOS Cast app and a helper; the Linux PC runs Phone Hub services that feed the desktop windows, notifications, files and top-bar menu; GBOS in Waydroid is an additional part you start when you want it" src="assets/readme/architecture.svg" width="100%">

The phone side is a small companion app, **GBOS Cast**, plus a helper that runs with the same rights as `adb shell`. No
root on the phone. More detail in [ARCHITECTURE](docs/ARCHITECTURE.md).

## Requirements

| | |
|---|---|
| **Waydroid** | Full GBOS only: already working on your machine, binder included. GBOS replaces the Android image inside Waydroid; it does not install Waydroid. GNOME Integration needs no Waydroid. |
| **CPU** | Full GBOS: recent x86-64. Run on a 13th-gen Intel laptop and an Intel N305 Chromebook; an 8th-gen chip fails without the optional, slow [emulation module](docs/UNSUPPORTED-HARDWARE.md). The installer's first page tells you. |
| **Desktop** | Wayland. Developed on GNOME; the top-bar menu and dock launcher are GNOME-only. |
| **Distribution** | Developed on Debian 13, also installed on Ubuntu 26.04. Others have had little or no testing; the installer's check names what is missing. |
| **Disk** | Full GBOS: about 25 GB free, on a real disk (not a RAM-backed `/tmp`). GNOME Integration needs far less. |
| **Phone** | Android 14 or newer with Wireless debugging for setup. Tested with a Pixel 7 only. |

## Install

The installer's first page asks which install you want:

* **Full GBOS**: the Googlebook desktop in Waydroid, and the phone link.
* **GNOME Integration**: only the phone link (windows, notifications, files, the menu). No Waydroid, nothing reset, and
  it suits less powerful machines.

> [!CAUTION]
> Full GBOS only: one step **resets Waydroid**. Accounts and apps in your current Waydroid are removed (the old Android
> data is moved aside, not deleted). The installer has a back-up step before it, and asks you to type `reset`.

```sh
git clone https://github.com/thewraith420/gbos-waydroid.git && cd gbos-waydroid
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
installer/gbos-installer-gui.py          # as your normal user
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/01-check-dark.png">
  <img alt="The GBOS installer: a sidebar of steps, with the machine check reporting Ready to install" src="assets/screenshots/01-check-light.png" width="860">
</picture>

Work down the sidebar. Each page has one button, and every command is printed before it runs. For full GBOS:

| Steps | What happens |
|---|---|
| 1-3 | Check your machine, download about 10 GB from the original publishers (checksummed), build in a work folder |
| 4-6 | Optional backup, reset Waydroid onto GBOS, install everything on top |
| 7 | Host services: Wi-Fi, LAN, the shared folder, Phone Hub, the GNOME menu and the network firewall |
| 8-9 | Set the main user, sign in with the Google account your phone uses |
| 10-11 | Set up and pair your phone |
| 12-13 | Pick single- or multi-window mode, run the health check |

GNOME Integration runs only the check, download (a much smaller one), prepare, host services and the two phone steps.
The sidebar also has **Update**, which brings an install up to date and redoes only what changed (the phone included),
and **Uninstall**, in stages: back to the phone link only, everything removed, or the downloads and builds deleted too.

**NixOS:** the phone link has a flake, a package and a module: [docs/NIXOS.md](docs/NIXOS.md).

**[The installer step by step, with screenshots](docs/INSTALLER.md)** ·
[the same thing as commands](docs/INSTALL.md) ·
[trying it on a machine that already runs Waydroid](docs/FIRST-TRIAL.md)

**Updating** an existing install does not need a reset: see [Updating](docs/INSTALL.md#updating).

## Security

The phone link gives a PC a lot of power over a phone, so here is what is and isn't protected today.

**Protected**

* **The phone link is encrypted.** Touch, keyboard, screen video, sound, notifications, the app list, files and PIN
  unlock all travel over TLS 1.3. Each side accepts only the other's certificate, exchanged over adb when you pair the
  phone, and there is no unencrypted fallback.
* **Only your phone and your PC.** Each proves itself to the other before anything is accepted. The phone also follows
  only a signed discovery reply, so another machine on the network can't pose as your PC.
* **Only trusted networks.** A firewall keeps the phone-link ports closed except on networks you've trusted. A
  notification asks the first time you join a new one.

**Still true**

* This is a hobby project that nobody else has audited. Someone on your network can still see that the phone and PC are
  talking, and how much, and can try the open ports.
* The keys are ordinary files in your home folder: anyone who can read them can use the link.

So still prefer networks you control. Note that GBOS itself is a development-grade Android (a userdebug build with
root `adb`, plus `frida` inside the container), and that the Phone Hub setup edits Play services' local databases to
switch on features Google has not rolled out to this device. Details:
[host/README](host/README.md#trust-model-read-this-before-exposing-the-pc-on-an-untrusted-network).

## Not finished

* **Clean installs.** During v0.6.0-pre, full GBOS and GNOME Integration were installed from scratch on a second
  machine (an HP Chromebook x360 with Ubuntu 26.04), and the uninstaller was run there. The changes after that have
  run only on the developer's long-running install.
* **The graphical installer** has had few runs outside the developer's machine. If a step fails, its Output pane shows
  the command to run in a terminal.
* **Two PCs, one phone** (a Pixel 7). Reports from other hardware are very welcome.
* **Calls are new.** Only apps that use Android's standard call notification get Answer and Decline on the banner.
  Talking on the PC needs a Bluetooth connection to the phone and has no echo cancellation yet, so headphones sound
  best. While GBOS's Bluetooth is on, the PC itself has no Bluetooth.
* **Four phone windows at a time**, counted across all your PCs: the phone helper streams no more than that.
* **After a phone restart**, GBOS Cast now starts the phone helper again by itself once the phone is unlocked and back
  on the same network as your PC. This is new and lightly tested; **Re-arm** in GBOS Cast does the same by hand.
* **Long trips:** Google's Cross-Device link inside GBOS can stay at "Looking for your nearby devices" after the phone
  has been away a long time. Restarting GBOS clears it.
* **First-run setup wizard:** only its sign-in step runs; the rest needs a Google security chip that doesn't exist here.

The official Phone Hub app streaming is refused on this device because the phone verifies a hardware attestation GBOS
cannot provide, which is why the windows above use this project's own route.

## Bring your own image

This repository contains **no Google, Lenovo, Lineage or Chromium binaries.** The installer downloads each input from its
original publisher, checks its sha256 against [`sources.lock`](sources.lock), and patches **your own copies** with small
scripts that assert the exact bytes they expect and stop on any mismatch. You are responsible for complying with the
license terms of what you download.

A few small Android programs built from this repository's sources are attached to each
[release](https://github.com/thewraith420/gbos-waydroid/releases) and checked against
[`prebuilt.sha256`](prebuilt.sha256) on download. If you'd rather not trust them, the installer can fetch the Android NDK
and build them; the core ones are reproducible.

The code is [MIT](LICENSE), except the kernel modules in [`kernel/`](kernel/README.md) (`vexemu/`, `secctx/`) and the
patch in `kernel/patches/`, which are GPL-2.0 because they link against GPL-only kernel symbols. The CPU-emulation
arithmetic is not in this repository at all (it is fetched at build time from a pinned upstream patch and checked by
sha256).

## Documentation

| | |
|---|---|
| [Installer, step by step](docs/INSTALLER.md) · [Install by command line](docs/INSTALL.md) · [adb tutorial](docs/TUTORIAL-adb.md) | getting it running |
| [Troubleshooting](docs/TROUBLESHOOTING.md) · [Hardware](docs/HARDWARE.md) · [Unsupported hardware](docs/UNSUPPORTED-HARDWARE.md) | when something is off |
| [Architecture](docs/ARCHITECTURE.md) · [Fix catalog](docs/FIX-CATALOG.md) · [Patches](recipe/PATCHES.md) · [Host services](host/README.md) | how and why it works |
| [Releasing](docs/RELEASING.md) | for maintainers |

| Folder | What's in it |
|---|---|
| [`installer/`](installer) | the graphical installer, check/fetch/prepare, backup and the health check |
| [`recipe/`](recipe) | the scripts that build and install the system |
| [`host/`](host) | services on the PC, the phone windows and the GNOME extension |
| [`android/`](android) | sources of the Android apps and the phone helper |
| [`native/`](native), [`kernel/`](kernel/README.md), [`gpu/`](gpu/README.md) | native helpers, optional kernel add-ons, optional hybrid-GPU mode |
| [`tools/`](tools) | `scrub.sh` (run before any commit) and the release script |
