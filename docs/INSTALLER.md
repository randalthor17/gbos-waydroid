# The graphical installer, step by step

Back to the [README](../README.md). The same steps as commands are in [INSTALL.md](INSTALL.md).

## Start it

Get the code and the installer's two libraries (GTK 4 and libadwaita; Debian 13, Ubuntu 24.04 and newer have recent
enough versions), then start it as your normal user:

```sh
git clone https://github.com/thewraith420/gbos-waydroid.git && cd gbos-waydroid
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1     # Fedora: python3-gobject gtk4 libadwaita
installer/gbos-installer-gui.py
```

Work down the sidebar. Each page explains its step and has one button. Every command the installer runs is printed in
the page's **Output** pane first, so nothing happens out of sight. Steps that need root ask for your password in the
normal system dialog. Close it whenever you like: it remembers where you were. Leave **Show in the app drawer** on
(first page) to open it later as **GBOS Experience**, for Update and the health check.

## What to install

The first page asks for the install type:

* **Full GBOS**: the GBOS desktop in Waydroid, linked to your phone. All the steps below.
* **GNOME Integration**: only the phone link and the GNOME top-bar menu (phone windows, Mirror, Phone Desktop,
  notifications, calls, phone files, sound, battery), for machines that cannot run full GBOS. No Waydroid and no
  Googlebook image; a 200 MB download builds the phone app and helper. The sidebar then shows only Check, Download,
  Prepare, Host services, Set up your phone and Pair your phone (plus Update and Uninstall). You can switch to full GBOS
  later by choosing it here and running the rest of the steps.

## 1. Check this machine

Pick a download folder and a work folder, then **Run the check**. It looks at your CPU, kernel, tools, disk and session
and changes nothing. If packages are missing it shows one command for all of them: **Install** runs it (or **Copy** it to
run yourself), then the check runs again. Carry on when it says **Ready to install**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/01-check-missing-dark.png">
  <img alt="The check page listing two missing packages with Copy and Install buttons" src="../assets/screenshots/01-check-missing-light.png" width="760">
</picture>

If the check says a **kernel add-on** is needed (an older CPU, or some custom kernels), the same page builds and installs it,
and installs your kernel's headers first if they are missing:
[INSTALL.md, kernel add-ons](INSTALL.md#kernel-add-ons-only-if-check-says-needed-here).

## 2. Download

About 10 GB from the original publishers (Google's recovery image, the Waydroid Android 16 images, an upstream WebView,
the Android build tools). Every file is checked against its published checksum. You can stop and start again: it
resumes. Leave the **prebuilt** option on unless you want to build the four small Android programs yourself.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/02-download-dark.png">
  <img alt="The download page after a finished download, every file verified" src="../assets/screenshots/02-download-light.png" width="760">
</picture>

## 3. Prepare

Unpacks the Googlebook image, patches what needs patching and builds the small apps, all inside the work folder
(about a minute). Leave **Phone Hub** on if you want to link a phone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/03-prepare-dark.png">
  <img alt="The prepare page with the build output ending in work folder ready" src="../assets/screenshots/03-prepare-light.png" width="760">
</picture>

## 4. Back up (optional)

If your current Waydroid holds anything you want to keep, **Back up** saves it and checks the copy. Nothing to keep?
**Nothing to keep: skip**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/04-backup-dark.png">
  <img alt="The backup page after a verified backup" src="../assets/screenshots/04-backup-light.png" width="760">
</picture>

## 5. Build and reset Waydroid

The big one, and the only destructive step. It builds the GBOS system image, resets Waydroid onto it, and starts
Android for the first time (a few minutes). It asks you to type **reset** before it does anything.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/05-build-confirm-dark.png">
  <img alt="The Reset Waydroid confirmation, with reset typed into the box" src="../assets/screenshots/05-build-confirm-light.png" width="760">
</picture>

## 6. Bake the overlay

Installs everything that makes GBOS work on top of the image: the WebView, services, boot scripts, apps and the Phone
Hub widget. It never touches your data, and it is also how updates are applied later. **The first boot afterwards is
slow**; give it several minutes.

Once GBOS runs, **Free up space** (on this page and on Update) deletes the downloads Prepare has already unpacked and
the built system image once Waydroid holds its copy. It lists everything, with sizes, before deleting anything.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/06-bake-dark.png">
  <img alt="The bake page with the overlay written and Waydroid starting" src="../assets/screenshots/06-bake-light.png" width="760">
</picture>

## 7. Host services

Gives Android Wi-Fi and a presence on your network (Phone Hub needs both) and, with Phone Hub on, installs its services
on your PC. Switch on **Share the Bluetooth adapter** if you want Android to use your PC's Bluetooth. **Shared folder**
(on by default) adds a "GBOS Shared" folder to your home folder that GBOS's Files app and file picker show too: the same
files on both sides, nothing copied. Inside GBOS only the file picker reaches it, not other apps directly. On GNOME, leave
**Phone Hub in the GNOME top bar** on to install the extension (on Wayland it appears after you log out and back in).
Leave **Open the phone link only on networks you trust** on too: it adds a firewall rule for the phone-link ports. The
network you are on at that moment is trusted, so run this step at home. When you later join a new network a
notification asks whether to trust it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/07-host-dark.png">
  <img alt="The host services page with the Bluetooth option" src="../assets/screenshots/07-host-light.png" width="760">
</picture>

## 8. Main user

Once GBOS has reached its desktop for the first time, **Set the main user** (Google services expect it). GBOS restarts
and shows a user picker with one user, **Owner**: click it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/08-mainuser-dark.png">
  <img alt="The main user page, ready" src="../assets/screenshots/08-mainuser-light.png" width="760">
</picture>

## 9. Sign in

In GBOS, sign in with the Google account **you use on your phone**, from the **Finish Googlebook setup** notification
(or Settings, Add account). Sign-in pages are slow; give each up to a minute. Then **Apply Phone Hub settings**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/09-signin-dark.png">
  <img alt="The sign-in page after the Phone Hub settings were applied" src="../assets/screenshots/09-signin-light.png" width="760">
</picture>

## 10. Set up your phone

On your Android phone (Android 14 or newer) unlock Developer options, turn on **Wireless debugging**, and leave that
screen open, with the phone on the same Wi-Fi as the PC. **Set up phone** finds the phone by itself. The first time it
shows a QR code: on the phone tap *Pair device with QR code* and scan it. If finding the phone does not work, type the
address and pairing code from the phone's screen into the fields instead.

It then installs the companion app GBOS Cast, grants the permissions it needs, allows its notification access, pairs it
with this PC so that everything between them is encrypted, and checks that each change took. Picture, sound and touch
all go through GBOS Cast's agent, so there is no screen-recording prompt and no red recording pill on the phone. Setting
up a phone that another PC already uses adds this PC; the other one stays paired.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/10-phonesetup-dark.png">
  <img alt="The set-up-your-phone page with fields for the wireless debugging address and pairing code" src="../assets/screenshots/10-phonesetup-light.png" width="760">
</picture>

## 11. Pair your phone

In GBOS Cast press **Re-arm touch forwarding** once, turn on Cross-device services **on both sides** (on the phone,
and in GBOS under Settings → Google → Devices & sharing, where it starts off on a fresh install), and scan the QR code
GBOS shows. The page lists each step. After a phone restart GBOS Cast starts the agent again by itself once the phone
is unlocked on the same network; **Re-arm** does it by hand. Keep **USB debugging** on in Developer options:
turning it off stops the agent. Then start casting from GBOS Cast or its **Quick Settings tile** (long-press the
tile to open the app), and open a phone app from App Cast in GBOS, or Mirror, Desktop or a phone app from the GNOME top
bar. The phone's sound plays on the PC while a phone window is open, and on the phone when none is. Put the **Phone Hub widget** on the GBOS desktop
to see the link and reconnect it in one click.

From then on the phone's notifications also show up as desktop notifications on the PC (the `gb-phone-bridge` user
service; GBOS Cast connects to it by itself). Every app's notifications are mirrored unless its package name is listed,
one per line, in `~/.config/gbos/notification-blocklist`, and the **Notifications** switch in the top-bar menu hides
them on this PC. Calls show a banner with **Answer** and **Decline**. To talk on the PC and use
the dialer, also pair the phone with the PC in its Bluetooth settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/11-phone-dark.png">
  <img alt="The pair-your-phone page listing the steps" src="../assets/screenshots/11-phone-light.png" width="760">
</picture>

## 12. Window mode

Choose how GBOS shows up on your desktop. **Single-window** (the default) keeps the whole Googlebook desktop in one
window. **Multi-window** puts GBOS apps in your Linux app drawer, each opening in its own window; you can still open the
full desktop any time (`waydroid show-full-ui`). Switching restarts Waydroid and never touches your apps or data.
In single-window mode the `gb-android-apps` service keeps the Android apps' launchers (`waydroid.*.desktop`) out of the
app drawer, including ones Waydroid writes later; switching to multi-window brings them back within a few seconds.
Pinned Android apps leave the dash while they are hidden (GNOME drops hidden launchers from the favourites).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/12-window-mode-dark.png">
  <img alt="The window mode page with the multi-window switch" src="../assets/screenshots/12-window-mode-light.png" width="760">
</picture>

## 13. Health check

A read-only check of the whole install. Anything it flags comes with the command that fixes it. Run it whenever
something seems off. **Start GBOS** opens it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/13-doctor-dark.png">
  <img alt="The health check reporting nothing broken" src="../assets/screenshots/13-doctor-light.png" width="760">
</picture>

## Update

Brings the install up to date with a newer version: **Check for updates** shows what changed, **Update features** pulls it with
git (as you, never as root) and re-runs only the steps the changed files feed. Your Android data, the phone pairing and
your settings stay. When GBOS Cast or the phone helper changed, the phone gets the new one (keep Wireless debugging on,
or turn it on when asked). When the GNOME extension changed, it offers to log you out at the end. **Build and reset**
is never run by an update. The same from a terminal: `installer/gbos-install.py update status`, then
`installer/gbos-install.py update`.

## Uninstall

Takes GBOS off the PC in stages, each including the ones before it:

1. **Back to the phone link**: removes the GBOS desktop, keeps the phone link and the top-bar menu, as a GNOME
   Integration install.
2. **Remove the phone link too**: nothing of GBOS left on the PC, settings and pairing included.
3. **Also delete the downloads and builds**: the folders it names.

You see everything a stage removes before confirming. The phone is only touched if you tick its box, and Android's
data is only deleted if you choose it.

The screenshots are the real installer, showing output from a real install on the developer's machine (home folders
renamed). They are from an earlier version; the What to install, Update and Uninstall pages are not pictured.
