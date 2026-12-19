# Fix catalog

Everything that did not work when Googlebook OS first ran in a Waydroid container, why, and what fixed it. It is a
reference for anyone debugging the same system, so it is organized by **symptom**. Each entry gives the cause, the fix, where
the fix lives in this repository, and how far it has been checked.

**Status words.** *Verified*: seen working on the developer's machine, including across a reboot unless noted.
*Written, not verified*: the fix exists in the recipe but nobody has recorded it working. *Workaround*: it avoids the
problem without removing the cause. The sections *Found on a second machine*, *Found during v0.6.0-pre* and *Found on the Android 17 vendor image* say where their entries came
from; the rest were found on the developer's machine. Android internals are
quoted from the Android 17 Googlebook build `17.CL3B.260622.271.R1`; class and method names in Google's apps are
obfuscated and change between versions.

| I see... | Entry |
|---|---|
| Black screen after the boot animation; `system_server` dies every few seconds | [2](#2-black-screen-system_server-crash-loop-profcollect), [3](#3-android-never-boots-after-waydroid-upgrade) |
| Google sign-in: "Something went wrong", Next does nothing, typed text invisible | [4](#4-google-sign-in-never-completes) |
| Play Store error 1047, Settings, Storage crashes | [5](#5-play-store-error-1047-and-the-storage-crash) |
| Task Manager / Diagnostics crash | [6](#6-task-manager-and-diagnostics-crash) |
| Linux Terminal: "Failed to start VM" | [7](#7-linux-terminal-failed-to-start-vm) |
| No sound, or silence after boot | [8](#8-no-sound) |
| Every install leaves a `dex2oat` tombstone; apps are slow to start | [9](#9-dex2oat-tombstones-on-every-install) |
| Fullscreen (hiding the host panel) kills Android | [10](#10-fullscreen-crashes-android) |
| Quick Share / Nearby find nothing; Bluetooth scans return nothing | [11](#11-bluetooth-simulated-controller-suspended-radio), [13](#13-android-has-no-wi-fi) |
| Android shows no Wi-Fi, or "Networks unavailable" after a restart | [13](#13-android-has-no-wi-fi), [14](#14-wi-fi-does-not-join-after-a-restart) |
| Phones, Chromecasts or printers on the LAN cannot find Android | [15](#15-the-android-side-is-invisible-to-the-lan) |
| Phone Hub: "Looking for your nearby devices", link drops, no app streaming | [16](#16-phone-hub-never-starts-discovery), [17](#17-link-will-not-reconnect-after-a-restart), [18](#18-link-stays-on-ble-and-drops), [19](#19-app-streaming-is-refused-by-the-phone) |
| Hardware services crash-loop or spam the log | [20](#20-dead-hardware-services) |
| Waydroid starts but no window ever appears; container RUNNING then STOPPED within a second | [21](#21-the-first-process-dies-with-sigill-cpu-too-old) |
| After `gbos-image.sh` the system is the old Android, or VINTF `manifest.version` errors appear | [22](#22-waydroid-init-ignores-the-images-you-installed) |
| Keyboard/mouse/touch dead after restarting the input bridge; `dumpsys input` shows only "Virtual" | [24](#24-after-restarting-gb-inputbridge-keyboardmousetouch-all-stop-working) |
| Bare wallpaper, no shelf; `pm list users` shows only `0:Owner`; Login screen is the home app | [25](#25-desktop-shows-only-a-wallpaper-no-shelf-no-launcher-owner-user-login-screen-stuck-as-home) |
| Google sign-in: email accepted, **Next does nothing**; `fix-ui.out` shows `reading 'Ea'` | [26](#26-sign-in-next-never-reaches-the-password-screen-on-a-slow-machine-typeerror--reading-ea) |
| Stuck at the boot animation / black screen; `odsign` aborts in a loop; kernel log: `failed to get security context` | [23](#23-boot-stops-at-the-boot-animation-odsign-aborts-failed-to-get-security-context) |
| Fresh install: Wi-Fi on but never connects; `gb-fakeap.log` repeats `hostapd started`; `adb` stays `unauthorized` | [27](#27-fresh-install-no-wi-fi-and-adb-unauthorized) |
| Apps cannot play video/audio (empty codec list, `MediaCodecList generated and serialized (56 bytes)`); host journal flooded with `SELinux: Multiple same specifications` / face `virtualhal` lines | [28](#28-fresh-install-no-codecs-for-apps-and-a-flood-in-the-host-journal) |
| Phone link never connects; the keeper logs `Gate forced 0 time(s)` every round (after the cross-device app updated) | [29](#29-phone-link-never-comes-up-after-the-cross-device-app-updated-itself) |
| A video app makes GBOS close and restart to its boot animation; Waydroid's log: `Unsupported buffer format` | [30](#30-a-video-app-makes-gbos-restart-to-the-boot-animation) |
| Touches land short of the finger, more so toward the right and bottom | [31](#31-touches-land-short-of-the-finger) |
| "There's an internal problem with your device" at every boot | [32](#32-theres-an-internal-problem-with-your-device-at-every-boot) |
| Play services shows "System update: Couldn't update" by itself | [33](#33-system-update-couldnt-update) |
| Fresh install: the phone link stays at "Waiting for connections"; logcat: `Main Tidepool status toggle not enabled` | [34](#34-fresh-install-the-phone-link-waits-for-connections-forever) |
| GBOS will not stop or restart; `waydroid.log`: "Too many open files" | [35](#35-too-many-open-files-in-waydroids-container-service) |
| Hundreds of apps killed in the first minutes after a start or wake, with swap nearly empty | [36](#36-android-kills-apps-all-through-startup-while-swap-is-nearly-empty) |
| Memory use grows to ~100 background processes after boot | [37](#37-background-apps-pile-up-after-boot) |
| `system_server` crashes after a wake: `ArrayIndexOutOfBoundsException` in `DevicePresenceProcessor` | [38](#38-system-crash-when-the-phone-reconnects-after-sleep) |
| A closed app's window stays on the PC, frozen; `waydroid.open_windows` is 1 with no app open | [39](#39-a-closed-apps-window-stays-on-the-pc-frozen) |
| Phone link drops every 45 s ("Looking for your nearby devices") while Wi-Fi socket stays up | [41](#41-phone-link-drops-every-45-seconds-looking-for-your-nearby-devices) |
| Starting GBOS breaks the PC's network folders, Flatpak file access or AppImages ("Transport endpoint is not connected") | [42](#42-starting-gbos-cuts-off-the-pcs-own-fuse-mounts) |
| GBOS has no LAN (no `eth1`) after an update; `gb-lan` logs `No such file or directory: '/root/.local/share/waydroid/...'` | [43](#43-after-an-update-the-pc-keeps-running-the-old-network-services) |
| On a touchscreen, a small finger movement flings or drags far; taps register as drags | [44](#44-touchscreen-fingers-move-ten-times-too-far) |
| Multi-window mode: an app opened from the PC's app menu shows only its title bar, the rest see-through | [45](#45-multi-window-apps-show-only-their-title-bar) |

---

## Boot and platform

### 1. Why the container needs a donor `init`
*Symptom:* Android 17's stock `init` aborts in first stage inside an LXC container.
*Cause and fix:* the Android 16 `init`, `servicemanager`, `hwservicemanager` and `netbpfload` from the WayDroid-ATV
image, with their library closure under a private path (`/system/lib64/wdinit`, via RUNPATH) replace them; `bionic` stays
Googlebook's. `hwservicemanager` matters: Googlebook's is a dangling link, so without it HIDL looks unsupported and every
HIDL vendor HAL fails. ATV's `netbpfload` tolerates the container's read-only `/proc/sys` and honours
`ro.bpf.kver_override`; Googlebook's rejects non-LTS kernels.
*Where:* `recipe/prep-donor.sh`, `recipe/gbos-image.sh`, `recipe/build-system-img.sh`. *Status:* verified.

### 2. Black screen, `system_server` crash loop (profcollect)
*Symptom:* boot animation, then black; `system_server` dies every ~5 s; no network, no adb.
*Cause:* Google's flag sync set `DeviceConfig profcollect_native_boot/enabled = true`. Then
`ProfcollectForwardingService.onBootPhase(500)` calls `UsbManager.getCurrentFunctions()`, `UsbService` has no device
manager because `/sys/class/android_usb` does not exist in a container, and the resulting `IllegalStateException` kills
`system_server`. The flag arrives from Google at any time, so any later reboot can trigger it.
*Fix:* `device_config set_sync_disabled_for_tests persistent` (Google stops pushing flags) and
`device_config put profcollect_native_boot enabled false`, both at every boot. Side effect: Google apps stop receiving
server-side flag updates (`device_config set_sync_disabled_for_tests none` undoes it).
*Recovery if it already happened:* with the container stopped, the flag is in the data directory,
`system/users/0/settings_config.xml` (Android binary XML); the value `true` is length-prefixed and can be flipped to `false`.
*Where:* `recipe/gb-firstboot.sh`. *Status:* verified.

### 3. Android never boots after `waydroid upgrade`
*Symptom:* boot animation, black screen, `netd` aborting, `init` killing the zygotes.
*Cause:* `waydroid init` / `waydroid upgrade` regenerate the container config and properties, dropping four edits the
image needs: a dummy file bind-mounted over the read-only `/proc/sys/kernel/unprivileged_bpf_disabled` (the Android 17 `netbpfload`
treats the failed write as fatal and reboots), `cgroup:rw` (Android 17 creates its own cgroups), a writable tmpfs over
`/metadata`, and the `bpf` capability (`netd` needs CAP_BPF). `ro.debuggable=1` and `ro.build.type=userdebug` are also lost.
*Fix:* `restore-container-tweaks.sh` re-applies exactly those, keeping backups; `installer/gbos-doctor.py` detects it.
*Where:* `recipe/restore-container-tweaks.sh`, `recipe/gbos-image.sh`. *Status:* verified.

---

## Accounts, Play and storage

### 4. Google sign-in never completes
*Symptoms, in the order they appeared:* "Checking info... Something went wrong", then Next never advancing, then typed text
invisible, then Next doing nothing again. Several independent causes.
1. **Google's own WebView builds (149/155/156) never complete `fetch()`/XHR in this container.** The upstream Chromium
   158 `AndroidDesktop_x64` snapshot (package `com.android.webview`) does. The recipe shadows the factory
   `/product/app/WebViewGoogle/WebViewGoogle.apk` with it and selects it at every boot (Google's is first in the provider order).
2. **WebView command-line flags** (the build is `userdebug`, so WebView reads `/data/local/tmp/webview-command-line`):
   `--no-sandbox --enable-features=NetworkServiceInProcess --disable-features=WebViewSandboxedRenderer,BackgroundResourceFetch,ScriptStreaming,ConsumeCompileHints --blink-settings=scriptStreamingEnabled=false`.
   Never add `--single-process` (it makes some Chromium-based apps abort: `render_process_host_impl.cc InSameStoragePartition`),
   and never `--disable-gpu` (WebView `CHECK`s against it). Which of `--no-sandbox` / `NetworkServiceInProcess` is the necessary one is untested.
3. **The sign-in page needs help.** `unlock-signin` (a root daemon) injects `fix-ui.js` over the WebView DevTools
   socket: dismisses the "Checking info" overlay (`window.mm.showView()`), enables the native Next button, handles Enter, and works around
   a focused `<input>` that WebView 158 does not repaint here (`will-change: transform` gives each input its own compositing layer). It only injects scripts that
   are missing from the page's resource-timing entries after 8 s; earlier versions re-ran every script and broke the page's module system.
   Rule learned: never open a DevTools WebSocket while the page title is empty.
*Where:* `recipe/gbos-overlay.sh`, `recipe/gb-firstboot.sh`, `recipe/fix-ui.js`, `native/unlock-signin.c`. *Status:* verified. On a slow machine see also [26](#26-sign-in-next-never-reaches-the-password-screen-on-a-slow-machine-typeerror--reading-ea) (the grace period mattered).

### 5. Play Store error 1047 and the storage crash
*Symptoms:* every Play install failed with `InstallerException 1047` (reads like "not enough space") with hundreds of GB free;
Settings, Storage crashed.
*Two causes:*
1. **Storage totals.** vold had no fstab (`ro.hardware=unknown`), so `getTotalBytes()` threw; pointed at a small loop
   device it reported 1 GB. *Fix:* `ro.boot.fstab_suffix=unknown`, a `/vendor/etc/fstab.unknown` mapping `/data` to `/dev/block/loop63`, and an init
   service that attaches a sparse image to it before vold starts, so vold reports a realistic ~1 TB.
2. **The real cause of 1047.** Play requires `Environment.getExternalStorageState()` to be `"mounted"`; otherwise it computes free space as -1.
   Android reports "unmounted, system locked" until `StorageManagerService` unlocks users, and that thread was blocked forever inside
   `MediaCodecList -> IOmxStore::getService`: the vendor VINTF manifest *declares* the OMX codec-store HAL, whose binary is 32-bit only and cannot
   run on this 64-bit image, so the HIDL lookup waits indefinitely. *Fix:* the manifest without that one `<hal>` block.
*Where:* `recipe/fix-storage-persist.sh`, `recipe/gb-storagemount.sh`. *Status:* verified. The OMX part was a replacement vendor manifest (`vintf-manifest.no-omx.xml`) while the vendor image was Android 16; the Android 17 vendor image does not declare OMX, so it is gone.
*Dead ends:* FUSE `ENOTCONN` and project-quota/`allocateBytes` theories were tested and rejected.

### 6. Task Manager and Diagnostics crash
*Cause:* both bind `vendor.google.desktop.serviceability.VendorServiceabilityService`, a vendor service for hardware (EC/VPD) that does not exist here.
*Fix:* a stub APK of the same package that implements all 18 AIDL methods from `/proc` and `/sys` (battery from the host's power supply, storage type, ...), so the
apps show real data. It is built without the Android SDK (`javac` + R8 `d8` + `aapt2` + `apksig`). A separate native stub, `vpd-stub`, registers the missing
`IVpdExecutor` service so `DesktopRepairModeService.onBootPhase()` stops blocking `system_server`'s main thread.
*Where:* `android/svc_stub_apk`, `native/vpd-stub.c`. *Status:* verified.

### 7. Linux Terminal: "Failed to start VM"
The app hides the real error. Four stacked causes, found one at a time:

| # | Cause | Fix |
|---|---|---|
| 1 | the vendor image does not declare `android.software.virtualization_framework`, so `VirtualMachineManager` is not registered and the app dereferences null | `android.software.virtualization_framework.xml` in `/vendor/etc/permissions/` |
| 2 | `virtualizationservice` runs as `system` with no capabilities and no SELinux to grant any; `virtmgr` panics on the memlock rlimit | redefine the service as `user root` |
| 3 | the host module `vhost_vsock` is not loaded, so there is no `/dev/vhost-vsock` | `modprobe vhost_vsock` and persist it in `/etc/modules-load.d/` |
| 4 | `createVm` fails with *getprevcon failed: Invalid argument*: `getprevcon()` reads `/proc/thread-self/attr/prev`, which AppArmor always answers with `EINVAL` | patch one instruction of a copy of `libselinux.so` so `getprevcon` reads the existing string `current` (the AppArmor label) instead of `prev` |

*How the real error was found:* run the same config through the CLI (`/apex/com.android.virt/bin/vm run --name dbg --console ... config.json`), which prints the
service-specific error text. *Where:* `recipe/gbos-overlay.sh` (patch 4, in-line; the base patches are `recipe/patch-libselinux-*.py`),
`recipe/zzz-googlebook-waydroid.rc`. *Status:* VM boots and guest networking works (verified); graphical guest apps, the shared folder and VM restart are untested.
*Gotcha:* never `rm` a file from inside the container that also exists in the lower overlay layer: the whiteout hides both.

---

## Hardware

### 8. No sound
*Symptom:* nothing reaches the host's PipeWire although Android believes audio works; a 3 s tone is consumed in 0.7 s.
*Applies to the Android 16 vendor image only. The Android 17 one has an AIDL audio HAL with its own PulseAudio support, and neither fix below is used with it.*
*Cause, part 1:* the audio HAL runs **in-process** in `audioserver` (the 32-bit standalone service cannot run here, so the manifest declares it passthrough). Android 17's
`libaudiohal` asks a HAL 7.x stream for its process id through `IBase::getDebugInfo()` after `prepareForWriting()` and returns `NAME_NOT_FOUND` when the answer
is `NO_PID (-1)`, which is always the answer for an in-process object. The failure is silent; every later write then fails with `prepareForWriting twice (-61)`.
*Fix 1:* NOP the five bytes of that compare-and-jump in `libaudiohal@7.1.so` (`83 f8 ff 74 07`). The pid is only used for an optional priority request that is off by default.
*Cause, part 2:* `libasound` has `/vendor/lib/hw/` (32-bit) compiled in as its plugin directory. *Fix 2:* `ALSA_PLUGIN_DIR=/vendor/lib64/hw` for `audioserver`.
*Cause, part 3 (the one that fooled the first verification):* AudioFlinger's output threads start with **master mute on** at boot, while `AudioService` believes it is off, so
`setMasterMute(false)` is a no-op. Cycling **true then false** makes AudioFlinger rewrite every thread. A one-shot at boot completion ran too early; the `gb-audiofix` service polls
`dumpsys media.audio_flinger` every 5 s and cycles whenever it still reads `Master mute: on`.
*Lesson:* a PipeWire stream only proves the connection. Verify by ear or by a non-zero signal.
*Where:* `recipe/gbos-overlay.sh` (patch), `recipe/gb-audiofix.sh`, `android/audioctl_app`, `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified, including across a reboot. The microphone path was
verified with a level-only probe. Unexplained log lines left alone: `invalid volume index range in the curve`, `no device found for strategy 8`.

### 9. `dex2oat` tombstones on every install
*Cause:* the system is 64-bit only but `dalvik.vm.dex2oat64.enabled` is unset, so ART picks the 32-bit `dex2oat32`, which cannot run. Apps stay at `status=verify` (JIT only).
*Fix:* `setprop dalvik.vm.dex2oat64.enabled true` at `early-init`. An ordinary property, so no reboot is needed. Already-installed apps stay `verify` until compiled
(`cmd package compile -m speed-profile -a`). *Where:* `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified.

### 10. Fullscreen crashes Android
*Symptom:* hiding the host's top panel so the window goes fullscreen kills the Android session (`system_server` SIGABRT).
*Cause:* Waydroid's `input-bridge` presents the host pointer as a pen that is held "in range" forever (`BTN_TOOL_PEN` is set once and never released), so Android keeps a permanent hover. When the
window resizes, the touch mapper is reconfigured and forgets the hover without sending `HOVER_EXIT`; the next `HOVER_ENTER` trips `LOG(FATAL) Expected ACTION_HOVER_MOVE`
(`InputDispatcher.cpp:741`).
*Fix:* the check is only a sanity assertion and the code after it already synthesizes the `HOVER_EXIT`s, so one `LogMessage` severity argument in a copy of `libinputflinger.so` is changed from FATAL
to ERROR (`mov ecx,r12d` -> `push 4; pop rcx`). Separately, `input-bridge` hard-coded a 1045-pixel Y range, so with the panel hidden the pointer vanished in the bottom strip; the
source now uses 1080.
*Where:* `recipe/gbos-overlay.sh`, `native/input-bridge.c`. *Status:* written, not verified (no recorded confirmation after the bake).

### 11. Bluetooth: simulated controller, suspended radio
*Symptoms:* Quick Share / Fast Pair find nothing; scans return nothing.
*Causes and fixes, in order of discovery:*
1. **The container cannot open the host's Bluetooth adapter** (`AF_BLUETOOTH` sockets only work in the initial network namespace), so Android ran AOSP's simulated controller. A host helper
   (`gb-bt-bridge`) takes the adapter exclusively through the kernel HCI *user channel*, and a Java HAL in the container forwards raw H4 packets to it over TCP on the Waydroid bridge. While Android
   Bluetooth is on, the host's Bluetooth is unavailable; turning it off hands the adapter back to BlueZ.
2. **`android.hardware.bluetooth_le` was not declared**, so the Nearby/Companion components did not initialise. `android.hardware.bluetooth_le.xml`.
3. **The stack was permanently "suspended" because the container's lid is "closed"** (no lid sensor, committed device state `CLOSED`), so `AdapterSuspend` dropped ACLs, disabled scan mode and paused advertising.
   *Fix:* `bluetooth.power.suspend.{disconnect_acl,pause_advertisement,scan_mode_none,stop_le_scan}.enabled=false` at `early-init`.
4. **The HAL launcher ran before the container had a network** and fell back to the simulation: it now retries its probe. The host helper also learned to find the adapter by itself (it
   moves between `hci0` and `hci1` when the dongle re-enumerates) and to take it over in 0.03 s instead of 33 s. A slow takeover makes Android's HCI client give up after ~3 s and crash-loop
   to "Reached maximum retry to restart Bluetooth".
5. **A laptop would not stay asleep while Android Bluetooth was on**: with the adapter held, every suspend woke again within seconds, lid closed, until the battery ran down. The host helper now
   delays sleep (logind inhibitor), turns Android Bluetooth off so the adapter goes back to the host, and turns it on again after a wake with the lid open.
6. **Bluetooth sat at `TURNING_ON` forever on the Android 17 vendor image**: its audio APEX declares `IBluetoothAudioProviderFactory/default` but nothing serves it, and the stack waits indefinitely for a
   declared HAL (`Waited one second for android.hardware.bluetooth.audio...` once a second in logcat). `gb-bthal.sh` bind-mounts an empty manifest over that one declaration before the stack starts.
7. **GBOS locked itself whenever another window was used** (Android 17 vendor image; not Bluetooth, noted here with its sibling): the new hwcomposer sends `KEY_SLEEP` after the window has been unfocused for
   `persist.waydroid.unfocused_doze_ms` (default 10000). `gb-firstboot.sh` sets it to `0`, which disables the feature.
8. **Invented sensors** (same image; also noted here): its sensors HAL is AOSP's example implementation, with an accelerometer, proximity, hinge angle and more that do not exist. `gb-nosensors.sh` covers the
   declaration and stops the service before the framework starts, so GBOS has no sensors, as before.
*Where:* `host/system/gb-bt-bridge.py`, `android/bthal_app`, `recipe/gb-bthal.sh`, `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified (a real adapter works, Quick Share confirmed). A cold boot can still lose the race
described in 4; restarting `vendor.bluetooth-1-1` after boot picks the real adapter.

### 12. USB host
*Cause:* the container sees the host's USB bus, but `android.hardware.usb.host` is not declared, so `UsbService` never creates a host manager. *Fix:* `android.hardware.usb.host.xml`. A missing USB HAL cannot crash
`system_server` this way (unlike the gadget-mode path in entry 2). *Status:* host support verified; an app opening a device and passthrough into the Terminal VM are untested. Devices the host is using (camera, Bluetooth) are
claimed by host drivers.

---

## Networking

### 13. Android has no Wi-Fi
*Cause:* the image has no `android.hardware.wifi` HAL and no working `wificond`, so Android's Wi-Fi service never reaches "enabled" (`WifiHal: mWifiHal is null`) and Quick Share refuses to send.
*Fix:* a virtual radio (`mac80211_hwsim`) moved into the container's network namespace as `wlan0`, plus a stub Wi-Fi HAL (one Java app: `IWifi`, one chip in station mode, one interface) declared in the VINTF
manifest. Android 17 does not use `wificond` for this (it uses an in-process `Nl80211Native`), so the stubbed `wificond` is registered but never called.
*Gotchas that crashed `system_server` on the way:* the stub HAL must never return a null parcelable (`getApfPacketFilterCapabilities` returned `null` and every connect attempt restarted all of Android's userspace);
the debug method that found it was capturing `logcat` to a file and reading `dumpsys dropbox --print system_server_crash`, which survives the restart.
*Where:* `host/system/wifi-hwsim.sh`, `android/fakewifi_app`, `recipe/gb-wifi.sh`. *Status:* verified.

### 14. Wi-Fi does not join after a restart
*Cause:* a second virtual radio acts as an access point named like the host's network, so Android reports "connected to <your network>" (the Phone Hub setup insists on "the same Wi-Fi network"). The container's
LAN interface (`eth1`) is *labelled* as Wi-Fi so apps see a Wi-Fi network; when it comes up before `wlan0` has joined, it already satisfies Android's Wi-Fi request, the Wi-Fi stack gets no request and never joins.
*Fix:* `gb-fakeap.sh` takes `eth1` down, connects `wlan0`, waits for "connected", brings `eth1` back up. By hand: `ip link set eth1 down`, `cmd wifi connect-network "<ssid>" open`, wait, `ip link set eth1 up`.
*Related gotchas:* hairpin NAT through the virtual radio does not work (`mac80211_hwsim` copies skbs *with* their conntrack), so traffic is routed by firewall-mark policy routing out the real interfaces. `hostapd` drops to the `wifi` user;
a root-owned `ctrl_interface` directory makes it exit silently and the supervisor restarts it every 5 s.
*Where:* `recipe/fakeap/gb-fakeap.sh`, `recipe/gb-wifi.sh`. *Status:* verified.

### 15. The Android side is invisible to the LAN
*Goal:* make the container a peer on the home network so mDNS, Cast, Quick Share's Wi-Fi mediums and direct phone connections work.
*Design:* an `ipvlan` (mode l2) interface on the host's uplink, moved into the container as `eth1`. ipvlan reuses the parent's MAC, which is why it works on a Wi-Fi station (macvlan does not). No DHCP: sharing the MAC would
make the router hand back the host's lease, so the host daemon picks a free static address (ARP probe from the top of the subnet down) and the container applies it through `IEthernetManager`.
*Gotchas:* Android tears down a network that no request needs, and the validated NAT interface wins every request, so the address was cleared 5 s after being set. *Fix:* a root `app_process` holds one explicit
`requestNetwork` for `eth1` (`ethcfg hold`). The container's `adbd` listens on all interfaces, so `gb-lan.sh` drops tcp/5555 arriving on `eth1`. The host cannot reach the container's LAN address (an ipvlan parent
limitation); it uses the NAT address instead.
*Where:* `host/system/gb-lan.py`, `recipe/gb-lan.sh`, `android/ethcfg_app`. *Status:* verified.
*Also needed for Nearby to see the Wi-Fi name:* Android hides the SSID from every app when location is off for user 0 (`no_share_location` restriction, `location_mode 0`). `host/phonehub/gb-userfixes.sh` clears it.

---

## Phone Hub

### 16. Phone Hub never starts discovery
*Symptom:* the Cross-device popup stays on the QR code; `ForegroundDiscoveryService` is stopped by the app itself within ~50 ms.
*Causes, peeled one at a time:*
1. A server-side rollout flag (`45815550`, default false) gates discovery. The `FLAG_OVERRIDE` broadcast is refused by Play services' security gate (allowlist is `com.google.android.play.games`; the build must be a test
   build), so **the override rows are written directly into `phenotype.db`**.
2. Even then the flag stayed false in the live process. The app reads flags from a snapshot kept by **Play services in its own shared storage, tried before the app's local snapshot**, and that one predates the
   override. Editing the app's own snapshot changes nothing. *Fix:* move the shadowing shared snapshot aside, `am force-stop`, and refresh the app's local snapshot with a `phenotype.UPDATE` broadcast
   carrying `PACKAGE_NAME`.
3. **Root cause identified and eliminated (`DeviceLidStateProvider` / `ncq`):** the seventh input of the discovery gate (`ncq`) watches `DeviceStateManager` and stays `false` whenever `deviceState.hasProperty(101)` (`PROPERTY_LAPTOP_HARDWARE_CONFIGURATION_LID_CLOSED`) is true. Without an `SW_LID` input switch, `InputManagerService.getSwitchState()` returns `-1` (`LID_ABSENT`), so `DesktopDeviceStateProvider` sets `mBaseState = CLOSED (0)` with physical property `101`. `cmd device_state state 2` only sets an *override* state while Android still merges `mBaseState`'s physical property `101` onto it, so `ncq` stayed false.
   *Root fix:* `native/input-bridge.c` creates a virtual `waydroid_lid` uinput switch (`EV_SW` / `SW_LID=0`, OPEN), making `mBaseState = OPEN (2)` with no lid-closed physical property (`Override Request active: false`, `Master mute: off`), so discovery succeeds natively without `jdb`. *Legacy fallback:* on older images whose `mBaseState` is still `CLOSED`, `gb-hub-link.sh` still falls back to `jdb` during the ~15 s handshake (`disconnect` then immediately; leaving `jdb` attached starves Nearby sockets and causes GATT/UKEY2 loops).
*Where:* `native/input-bridge.c` (`waydroid_lid`), `recipe/65-waydroid-input-ignore.rules`, `recipe/gb-firstboot.sh`, `host/phonehub/gb-userfixes.sh`, `host/phonehub/gb-hub-link.sh`. *Status:* verified live on `1.0.1392` with zero `jdb` processes.

### 17. Link will not reconnect after a restart
*Symptom:* "Looking for your nearby devices" forever, although radios, mDNS and BLE advertisements all work.
*Cause:* Play services holds a stale view of the account's cross-device state and answers `DtdiService getApiAvailability: false` to every poll, so no presence exchange is ever started.
*Fix, order matters:* toggle *Cross-device services* **on the phone first**, then restart the cross-device app and Play services in the container. A Play services restart *before* the account-side change leaves availability
false. After a Play services restart wait about a minute before kicking the gate: kicking at 15 s lands in the same trap.
*Automated:* the keeper refreshes Play services when a gate kick yields no link (at most every 10 minutes) and backs off 4, 8, 16, 30 minutes after failed kicks. A stale cast lock file makes the keeper stand down silently,
which looks identical from outside. *Where:* `host/phonehub/gb-hub-link.sh`. *Status:* verified.

### 18. Link stays on BLE and drops
*Symptom:* connects but drops every few minutes; bandwidth stays LOW; the phone logs a failed read of the `ConnectionRequestFrame` from sockets that come from the *laptop*, not the container.
*Cause:* after a Play services update the container pins Play services (and Messages) to the NAT interface with a per-app network preference (`ip rule ... fwmark ... lookup eth0`), so Nearby's Wi-Fi LAN upgrade
leaves through the host's NAT and the phone hangs up.
*Fix:* `ip rule add to <LAN subnet> uidrange <gms uid> lookup eth1` plus an exception for the host's own address (the ipvlan interface cannot reach its parent). Re-applied every loop (the rules live in the container's
kernel and vanish on restart) **and before every connect the keeper triggers**; applying it after a reconnect left that connection BLE-only.
*Where:* `host/phonehub/gb-hub-link.sh` (`ensure_gms_lan_route`). *Status:* verified.

### 19. App streaming is refused by the phone
*Symptom:* the link and notifications work, but the App Cast popup shows only "Cast your phone's apps / Get started".
*Cause:* the **phone** logs `Attestation verification failed` for GBOS and never advertises `AppCastService`. The phone verifies GBOS's key-attestation chain against Google's trust anchors; a software KeyMint with no verified-boot state
cannot produce one. The decision is made on the phone, and a stock phone's flags cannot be overridden (no root, the override receiver is allowlisted), so no GBOS-side change helps.
*Workaround, the route this project takes:* do not use the official stream. A companion app on the phone records its screen as H.264 and pushes it to the PC; a relay hands it to the container, where a frida script injected into
the cross-device app feeds it to the app's own cast window through an NDK `AMediaCodec` decoder created from native code (the app's own decoder path loses its surface and freezes). Input goes back to a small agent on the phone.
*Where:* `host/phonehub/` (all of it), `android/gbcast_app`, `android/touch_injector`. *Status:* works; latency is noticeable and bounded by the phone-side encoder.

---

## Hardware-less services

### 20. Dead hardware services
Several vendor and system services exist for hardware that is not there and either crash-loop or poll:
* **32-bit vendor HALs** (`android.hardware.cas@1.2-service`, `...media.omx@1.0-service`, `...camera.provider@2.7-external-service`): the system is 64-bit only, so they cannot exec; replaced by disabled stubs.
* **`udsattestation`** polled the security chip every second; **`gscd`, `pinweaver_storaged`, the Trusty VM launchers**: replaced by no-ops. The first-run setup wizard is disabled because it blocks forever on the
  security-chip HAL `IGsc`; a logging stand-in showed its only client is `udsattestation` and that `IGsc.transmit` is a chip-command passthrough, so a real wizard flow is not feasible.
* **Wake alarms** (`CLOCK_REALTIME_ALARM`/`CLOCK_BOOTTIME_ALARM` timers) need CAP_WAKE_ALARM: a patched `libalarm_jni` makes AlarmManager's native driver open as plain realtime/boottime timers (otherwise it falls back to a buggy
  Java handler that throws an NPE), and a patched `libbluetooth_jni` stops the Bluetooth app crash-looping into a RescueParty reboot.
* **Memory-pressure kills:** `gb-oomguard` keeps `system_server` and `surfaceflinger` at OOM score -1000; `host/phonehub/gb-userfixes.sh` tunes `lmkd`.
* **Hardware composer:** two null dereferences in Waydroid's `hwcomposer.waydroid.so` (`get_buffer_metadata_cros`, `create_buffer_cros`) took the container down ("crash to boot logo"); both are byte-patched with a null check.
* **GPU memory maps:** `getGpuTotalUsageKb`/`getGpuPrivateMemoryKb`, `ReadPerProcessGpuMem` and `isVmapStack` all abort `system_server` (minutes after boot, or ~14 s after the first draw) when a BPF map or `/proc/config.gz` is missing; each is stubbed.
*Where:* `recipe/PATCHES.md` lists every binary patch, its input and its status; `recipe/hal-stubs/`, `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified.

---

## Found on a second machine

### 21. The first process dies with SIGILL: CPU too old
*Symptom:* `gbos-image.sh` finishes, Waydroid reports the container RUNNING, then STOPPED within about 0.3 s. No window, empty `logcat`, no
tombstones (nothing is up long enough to write them).
*Cause:* the Googlebook userland is compiled for a recent CPU baseline and uses GFNI, VAES, VPCLMULQDQ, AVX-VNNI and SHA-NI in its first
processes. Running the dynamic linker under `gdb` on the failing machine stops at `vgf2p8affineqb` (a GFNI instruction) inside
`ElfReader::Load`. The image's binaries contain these in bulk (`linker64`, `init`, `surfaceflinger`, `libcrypto`, `libhwui`).
The development laptop (13th-gen Intel) has all of them; an 8th-gen Intel (Amber Lake) has none of the five.
*Fix:* a CPU that has them, or emulating the instructions with the `gbos_vexemu` module (see [kernel/README](../kernel/README.md)).
`gbos-install.py check` fails fast on this. *Where:* `installer/gbos-install.py` (`CPU_NEED`), `kernel/gbos-vexemu.py`. *Status:* detection verified;
the module passes its QEMU tests and booted GBOS to the desktop on the second machine (a Pixel Slate), slowly.

### 22. `waydroid init` ignores the images you installed
*Symptom:* after `gbos-image.sh`, Android 13 or an A17/A13 hybrid boots: VINTF errors such as `Unrecognized manifest.version 9.0`, repeating HAL aborts.
*Cause:* `gbos-image.sh` copied the new images to `/etc/waydroid-extra/images/` and ran `waydroid init -f` **without `-i`**. Without it Waydroid
takes `/var/lib/waydroid/images`, which on a machine that already ran Waydroid holds the *old* images, and `gbos-overlay.sh` then laid Android 17
overlays over an Android 13 base. The development laptop's `waydroid.cfg` already pointed at `waydroid-extra`, which hid the bug.
Two related bugs hid the same way: `/etc/waydroid-extra/images` did not exist on a fresh machine, and `lxc_tweaks` (the cgroup, bpf-sysctl,
`/metadata` and capability settings) was defined but never called.
*Fix:* `waydroid init -f -i /etc/waydroid-extra/images`, `mkdir -p`, and the call. *Where:* `recipe/gbos-image.sh`. *Status:* verified
(the slate then initialised from the right images).

### 23. Boot stops at the boot animation: odsign aborts, `failed to get security context`
*Symptom:* Android reaches `zygote`-less boot; `waydroid logcat` shows `odsign` receiving SIGABRT over and over (`Binder transaction failure ... BR_FAILED_REPLY, error: -22`)
and the host kernel log says `binder: ... failed to get security context`. Also `vold` aborts once, early.
*Cause:* keystore2 sets `FLAT_BINDER_FLAG_TXN_SECURITY_CTX`, so binder must turn the caller's secid into a context string. With AppArmor as the only LSM
nothing implements `cred_getsecid`, so the secid is always 0, which AppArmor never allocates, and `apparmor_secid_to_secctx(0)` returns -EINVAL. The development
laptop's kernel carries a patch for this; the second machine's kernel was built before it existed.
*Fix:* the kernel patch, or `kernel/gbos-secctx.py` (no rebuild). *Where:* `kernel/gbos-secctx.py`, `kernel/secctx/`, `kernel/patches/`. *Status:* verified on the second machine
(`zygote`, `system_server` and `surfaceflinger` start after loading it).

### 24. After restarting `gb-inputbridge`, keyboard/mouse/touch all stop working
*Symptom:* `setprop ctl.restart gb-inputbridge` (as the docs suggest after changing `persist.gbos.display`) leaves Android with no input; `dumpsys input` lists only the
built-in "Virtual" device, although the bridge logs `created uinput device`.
*Cause:* the old instance's `/dev/input/event16..18` nodes stay behind; the new uinput devices get the same numbers, `mknod` fails with EEXIST (unchecked), so no inotify
`IN_CREATE` reaches EventHub and it never registers the devices. A container restart hides it because `/dev` is recreated.
*Fix:* `unlink()` the node before `mknod()`. Until a rebuilt binary is in use: `rm /dev/input/event1[6-8]` inside the container, then restart the service. *Where:* `native/input-bridge.c`.
*Status:* diagnosed and worked around on the second machine. The fixed bridge is rebuilt (NDK r27c, reproducible, pinned in `prebuilt.sha256`) but has not yet been run on a device.

### 25. Desktop shows only a wallpaper: no shelf, no launcher, "Owner" user, Login screen stuck as home
*Symptom:* Android boots and Settings works, but the home screen is a bare wallpaper behind `com.google.android.desktop.identity.login/.LoginLauncherActivity`.
`pm list users` shows a single full user `0:Owner`; `dumpsys user` says `Is headless-system mode: false` and `Type: full.SYSTEM`, although `ro.fw.mu.headless_system_user=true`.
A working install shows `0:System User` (HEADLESS) plus `10:<name>`.
*Cause:* the machine had run stock Waydroid before. `waydroid init -f` does not touch `~/.local/share/waydroid/data` (it is per-user, not under `/var/lib/waydroid`), so GBOS booted on
the old Android 13 data and kept its full-Owner user layout. Googlebook creates its headless user 0 and real user 10 only on a fresh `/data`.
*Fix:* move the old data aside before the first GBOS boot (`recipe/gbos-image.sh` now does: renamed to `data.before-gbos-<time>`, never deleted). To repair an existing install: stop Waydroid, rename that directory,
start again, wait for the first boot, then set the main user and sign in (INSTALL, section 6). *Where:* `recipe/gbos-image.sh` (`set_aside_data`). *Status:* diagnosed on the second machine;
the repair is being applied there. The docs previously claimed `waydroid init -f` wipes the data; it does not.

### 26. Sign-in: Next never reaches the password screen on a slow machine (`TypeError ... reading 'Ea'`)
*Symptom:* the Google sign-in page loads and renders, the email can be typed, **Next stays pale and does nothing**. `/data/local/tmp/fix-ui.out` (the injector's page report)
shows `TypeError: Cannot read properties of undefined (reading 'Ea')` from `boq-identity.AccountsSignInUi`, then `cancel: cc...` errors, and `injectedCount: 1`; `/data/local/tmp/fetched.js` (about 1.3 MB) exists.
*Cause:* `fix-ui.js` decided what to inject by looking at which scripts had finished loading. The page's own `base-js` was not "loaded" yet at the injector's first poll (on a
slow CPU it has barely started), so the injector fetched `base-js` and ran a **second copy** on top of the page's own, which breaks Google's module system. Entry 4 already warned that running
scripts twice breaks the page, but its 8-second grace period covered only the secondary scripts; `base-js` had none, and a loop over `<script>` elements injected anything unfinished at once.
*Fix:* one grace period (`GRACE`, default 45 s, `window._graceMs` to change) applied to **every** script including `base-js`, and a script that is only slow to load is no longer treated as failed. WebView 158 loads and runs all of
Google's scripts itself, so on a healthy page the injector now injects nothing. `gb-firstboot.sh` also refreshes `/data/local/tmp/fix-ui.js` when the image's copy differs (it used to copy only if absent, so an updated image kept a stale script).
To repair a running install without rebooting: push the new `fix-ui.js` to `/data/local/tmp/fix-ui.js` (the daemon rereads it every cycle), then **restart the sign-in page**: the damaged page must be thrown away
(kill the `com.google.android.gms.ui` process, reopen Settings, tap Sign in), because fixing the script does not repair a page that already ran twice.
*Where:* `recipe/fix-ui.js`, `recipe/gb-firstboot.sh`. *Status:* verified on the second machine (a Pixel Slate): sign-in completed and the account registered, with nothing injected.
Note for reproducibility: the `unlock-signin` binary on that machine is a different build from the laptop's (different sha256); the script is byte-identical on both.

### 27. Fresh install: no Wi-Fi, and adb "unauthorized"
Two bugs found by the first clean end-to-end install. Both were hidden on the developer's machine by state left over from earlier hand work in its
long-lived Android `/data`, which a fresh install does not have.

*Symptom A:* Wi-Fi is switched on but never connects; `wlan1` has no `10.77.0.1`; `/data/local/tmp/gb-fakeap.log` repeats `hostapd started (pid N)` /
`join requested` every few seconds and `hostapd.out` is empty. Running hostapd by hand also prints nothing; logcat says
`hostapd: Could not open configuration file '/data/misc/wifi/gb-ap.conf' for reading`.
*Cause:* `gb-fakeap.sh` (root) wrote `gb-ap.conf` as `root 0600`; hostapd switches to the `wifi` user before reading it. The old `/data` had a copy
made world-readable by hand, and `cat >` keeps an existing file's mode, so it never showed.
*Fix:* `gb-fakeap.sh` sets `root:wifi 0640` on the file before every start. By hand: `chown root:wifi /data/misc/wifi/gb-ap.conf; chmod 640` it; the
script's loop starts hostapd and joins within a minute.

*Symptom B:* `adb connect` to the container answers `unauthorized`, no "Allow USB debugging?" prompt ever appears, and every Phone Hub script stops
with "not reachable or not booted".
*Cause:* a fresh `/data` has no trusted keys **and** `adb_enabled=0`; Android only shows the authorization prompt while debugging is on.
*Fix:* `recipe/gb-adb-authorize.sh` writes the sudo user's `~/.android/adbkey.pub` into `/data/misc/adb/adb_keys` and sets `adb_enabled=1`;
`gbos-image.sh` runs it after the first boot. Run `sudo ./gb-adb-authorize.sh` from the work folder after any other reset of Android's data.
*Where:* `recipe/fakeap/gb-fakeap.sh`, `recipe/gb-adb-authorize.sh`, `recipe/gbos-image.sh`. *Status:* both verified on a clean install.

### 28. Fresh install: no codecs for apps, and a flood in the host journal
Found by reading the logs of the first clean install. The developer's install had hand-made fixes for all three in Waydroid's writable
layer (`overlay_rw`), which `waydroid init -f` throws away; they had never been written into the recipe.

*Symptom A:* apps find no video or audio codec at all (`MediaCodecList generated and serialized (56 bytes)`, i.e. an empty list).
*Cause:* on a desktop GPU (gralloc `gbm`) Waydroid writes `debug.stagefright.ccodec=0` into `waydroid.prop`/`waydroid_base.prop`, which
switches Codec2 off and leaves only OMX codecs. This image has no usable OMX (removed with the 32-bit OMX HAL, see the VINTF entry), so
nothing is left. *Fix:* `gbos-image.sh` sets it to `4` (Android's default: Codec2 for everything) and `gbos-overlay.sh` links
`/vendor/etc/media_codecs_c2.xml` to the vendor's software Codec2 list. Result: 96 codecs; YouTube plays through
`c2.ffmpeg.av1.decoder` (hardware path) with sound. `gbos-doctor.py` fails if `ccodec=0` comes back (`waydroid init` or an upgrade
rewrites the prop files).

*Symptom B:* the host's kernel journal (`journalctl -k`) grows by roughly 800 lines a minute at idle: `servicemanager ... Tried to start
aidl service android.hardware.biometrics.face.virtualhal.IVirtualHal/virtual` and `SELinux: Multiple same specifications for ...`.
Android writes these to `/dev/kmsg`, which is the host's.
*Cause:* the image declares the face-unlock feature, so `FaceService` registers face sensors at boot; on a userdebug build it also asks
for a "virtual" test HAL with `waitForService`, which never returns: a `BiometricServiceRegistry` thread in system_server stays blocked
and retries every second. Each retry also reloads the service contexts, and `system_ext_service_contexts` repeats six entries from
`plat_service_contexts`, each reported every time.
*Fix:* `build-system-img.sh` removes `/product/etc/permissions/android.hardware.biometrics.face.xml` (there is no face hardware) and drops
system_ext service-context lines that exactly duplicate a platform line. Verified: 0 such lines afterwards, the blocked thread is gone.

Not fixable here (expected noise): `IptablesRestoreController ... IDLETIMER ... --send_nl_msg` (only Android's kernel implements that
option; mainline refuses it), `Failed to enable fs-verity` (the host filesystem backing `/data` has no fs-verity), `keystore2 ... rkpd`
(no remote key provisioning), `WifiDataStall ... newStats: null` (the virtual radio has no link statistics), and Play services'
`Failed to find update_engine` (no A/B system updates in a container).
*Where:* `recipe/gbos-image.sh`, `recipe/gbos-overlay.sh`, `recipe/build-system-img.sh`, `installer/gbos-doctor.py`. *Status:* A verified on a clean
install (YouTube); B verified with the same two changes applied through the writable layer (the rebuilt image itself not booted yet).

### 29. Phone link never comes up after the cross-device app updated itself
*Symptom:* the Cross-device link stays down for good, also after Reconnect, a phone-side toggle and Play services restarts. Every
round of the keeper logs `Gate forced 0 time(s)`; GBOS's discovery service shows "Waiting for connections"; the phone is reachable.
*Cause:* the keeper forces the discovery gate (entry 16, step 3) with a debugger breakpoint on the gate's class, and that class name is
R8-obfuscated. Play Store updated `com.google.ambient.streaming` to 1.0.1387 on 2026-11-15, which renamed `lin` to `myr` (same fields,
same method, same log strings). jdb answered `Unable to set deferred breakpoint lin.b : No method b in lin`, nothing was forced, and
the link stayed down. The last forced gate in the journal is the evening before the update; every round after it forced 0. The App
Cast feeder's three obfuscated classes were renamed too (`kjq`, `kkp`, `xil` became `map`, `mbo` plus a new variant `lyy`, and `zlf`).
*Fix:*
1. `host/phonehub/injector/resolve_cds_names.py` parses `classes*.dex` directly from the container's `base.apk`, extracts exact Dalvik `const-string` references and JVM method signatures, and caches the resolved symbols per `versionCode` in `~/.cache/gbos/cds-names-<versionCode>.json`. `appcast_session.py` injects the resolved table as `globalThis.GB_CDS_NAMES` (with built-in `1.0.1392` `versionCode=100144420` defaults: `gate=nbh`, `stall=[mbl,mec]`, `conn=mdd`, `unit=xlo`, `jys=lmn`, `codecs=lkv` [`e`/`f`/`g`], `display=lox`, `connect=net`, `link=nev`). `gb-hub-link.sh` and `hub_try.sh` also resolve `GATE` automatically via `resolve_cds_names.py` on legacy images where `jdb` fallback is active.
2. Method hooks remain pinned to argument types with `.overload(...)` so any signature shift fails safely with a warning rather than corrupting moving GC roots.
*Where:* `host/phonehub/injector/resolve_cds_names.py`, `host/phonehub/injector/appcast_session.py`, `host/phonehub/injector/appcast_loopback.js`, `host/phonehub/injector/feed_live.js`, `host/phonehub/gb-hub-link.sh`, `host/phonehub/hub_try.sh`, `docs/TROUBLESHOOTING.md`. *Status:* verified on `1.0.1387` and automated on `1.0.1392` (`100144420`).

## Found during v0.6.0-pre

Entry 30 was found on the developer's machine; 31 to 35 came from fresh installs on a second one, an HP Chromebook x360
(Intel N305, Ubuntu 26.04). The developer's machine had hand-made fixes for some of them that never made it into the
recipe.

### 30. A video app makes GBOS restart to the boot animation
*Symptom:* starting a video in one particular app closes GBOS's window and Android starts again from the boot animation.
Waydroid's log shows the compositor dropping the connection: `Unsupported buffer format 926497081`.
*Cause:* the app's video frames use Android's flexible `YCbCr_420_888` format. The display shim (`libgb-hwc-waydroid.so`)
passed the compositor minigbm's placeholder code for it (`'9997'`) instead of a real format. Mutter treats an unknown
format as a fatal protocol error and disconnects Waydroid; Waydroid's hwcomposer thread aborts and Android restarts.
*Fix:* the shim reads the real format from the gralloc buffer handle, sends YV12 as I420 with the U and V planes
swapped (Mutter 48 takes NV12, P010, YUYV and YUV420, not YVU420 or NV21), and skips any frame whose format is still
unknown or unsupported instead of sending it. `gbos-overlay.sh` also removes stale copies of the vendor libraries from
Waydroid's writable layer (it had been looking under the wrong paths, so an old shim kept shadowing every newer bake),
and Update re-bakes when a release brings new binaries.
*Where:* `native/hwc-waydroid-shim.c`, `recipe/gbos-overlay.sh`, `installer/gbos_update.py`. *Status:* verified: the app no
longer restarts GBOS. Whether its video then plays is a separate question.

### 31. Touches land short of the finger
*Symptom:* a touch or click lands up and to the left of where it should, more so toward the right and bottom edge.
*Cause:* the input bridge's pointer and touch range was fixed at 1920x1080 unless `persist.gbos.display` was set by hand.
On a 1920x1080 screen at 125 % scaling with a side dock, Android's display is 1836x1040.
*Fix:* Waydroid's hwcomposer publishes the display size as `waydroid.display_width` / `waydroid.display_height` on every
change (resize, fullscreen, dock, rotation). The bridge reads them about twice a second and rebuilds its pointer and
touch devices with the new range when they change. Precedence: the live size, then `persist.gbos.display`, then
1920x1080.
*Where:* `native/input-bridge.c`, `installer/gbos-doctor.py`. *Status:* written; `gbos-doctor.py` reports whether the
bridge follows the display.

### 32. "There's an internal problem with your device" at every boot
*Symptom:* a dialog, "There's an internal problem with your device. Contact your manufacturer", after every boot.
*Cause:* Android's VINTF check requires `kernel-sepolicy-version` 30 or later; the container's kernel reports 0 because
SELinux is off. `recipe/fix-vintf-dialog.sh` fixed it through the overlay, but only when run by hand.
*Fix:* the image build lowers the requirement to 0 in `compatibility_matrix.device.xml` (in place, keeping the file's
extended attributes, with the XML checked afterwards).
*Where:* `recipe/build-system-img.sh`. *Status:* the overlay version verified on the developer's machine; the image
build change written.

### 33. "System update: Couldn't update"
*Symptom:* Play services opens "System update: Couldn't update" by itself.
*Cause:* its Android system updater runs although there is no `update_engine` in the container, so it can only fail;
`ota_disable_automatic_update=1` does not stop it.
*Fix:* `gb-userfixes.sh` (step 8) disables Play services' `.update.*` components (`SystemUpdate*`, `OtaSuggestion*`,
`PopupDialog`, `UpdateFromSdCard`) for users 0 and 10. Each `pm disable` restarts Play services, so only components that
are not already disabled are touched. Cross-device services do not use them.
*Where:* `host/phonehub/gb-userfixes.sh`. *Status:* written, not verified on a second fresh install.

### 34. Fresh install: the phone link waits for connections forever
*Symptom:* the phone works with another PC, but GBOS's link stays at "Waiting for connections"; logcat shows
`Main Tidepool status toggle not enabled`.
*Cause:* GBOS's own *Cross-device services* switch starts off on a fresh install, so Play services has no presence
credentials and the phone never learns about the new device.
*Fix:* turn it on in GBOS (Settings → Google → Devices & sharing → Cross-device services), then Reconnect. The install
guide says so and `gb-userfixes.sh` warns when logcat shows the message.
*Where:* `docs/INSTALL.md`, `host/phonehub/gb-userfixes.sh`. *Status:* workaround (the switch is not turned on for you).

### 35. "Too many open files" in Waydroid's container service
*Symptom:* GBOS will not stop or restart; `/var/lib/waydroid/waydroid.log` says "Too many open files" or "Couldn't get
LXC status", and `waydroid status` says STOPPED while Android still runs.
*Cause:* Waydroid's root container service leaks file descriptors on every `waydroid status` while a session runs
(measured on Waydroid 1.6: about 500 calls fill its 1024). The PC's services asked it for the container's address, the
link keeper every 5 s while Android was booting or on the login screen: an hour of setup and sign-in was enough.
*Fix:* the services read the address from the DHCP lease Waydroid's `dnsmasq` hands the container (newest expiry wins);
`waydroid status` remains only as a fallback without a lease file, cached for two minutes. Recovery for an affected
service: [TROUBLESHOOTING](TROUBLESHOOTING.md#sound-memory-shutdown).
*Where:* `host/phonehub/lib/gbos_env.py`, `host/phonehub/lib/gbos-env.sh`. *Status:* verified on the developer's machine.

## Found on the Android 17 vendor image

### 36. Android kills apps all through startup while swap is nearly empty
*Symptom:* for the first minutes after a start (and after a laptop wakes) Android kills hundreds of apps (220 in the first
six minutes, 254 in one minute after a wake), the login screen is started over and over, and the system is
unresponsive. The kill reason is "watermark breached ... swap is low" with tens of GB of swap free.
*Cause:* `lmkd` treats swap as compressed RAM (`ro.lmk.swap_compression_ratio`, default 1), so it counts no more free swap than
there is free RAM. On a PC with a swap partition and swap file that reads as "out of swap" whenever RAM is tight. The
`swap_free_low_percentage` override in `gb-firstboot.sh` was an earlier workaround for the same misreading.
*Fix:* `ro.lmk.swap_compression_ratio 0` at `early-init`, which makes it use the real free swap.
*Where:* `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified on one machine (8 GB RAM, zram + partition + file swap): kills in
the first six minutes 220 -> 0, login screen starts 26 -> 1. Machines with only zram are unchanged.

### 37. Background apps pile up after boot
*Symptom:* a few minutes after boot about 100 background processes hold 1.5 GB, and the container's kernel memory is
about 770 MB (4,000+ threads: stacks and page tables).
*Cause:* Android's cached-process limit is 1024 here, and with the killer fixed (36) nothing else reclaims them. Boot
broadcasts start apps such as Docs, Sheets, Slides, Fitbit and Photos, and they stay.
*Fix:* `device_config put activity_manager max_cached_processes 50`. Android applies it 10 minutes after boot
(`no_kill_cached_processes_post_boot_completed_duration_millis`, 600000). 32 was tried first; 50 felt better.
*Where:* `recipe/gb-firstboot.sh`. *Status:* verified on one machine: 97 processes / 4.9 GB (RAM + swap, the container's cgroup)
a few minutes after boot, 26 / 3.8 GB after the trim, no apps reloading in daily use.

### 38. System crash when the phone reconnects after sleep
*Symptom:* after a laptop woke, `system_server` died with `ArrayIndexOutOfBoundsException` in `HashMap.keysToArray`, called from
`DevicePresenceProcessor.setOnDevicePresenceEventListener`; the desktop restarted and came back half logged in.
*Cause:* the patch for the companion-device race ([PATCHES](../recipe/PATCHES.md)) replays presence over a *copy* of the live set,
and the copy itself can fail when the set changes under it. It only caught `ConcurrentModificationException`.
*Fix:* the handler catches `RuntimeException`.
*Where:* `recipe/patch-services-cdm-race.py` (and the pinned result in `installer/derive_patched.py`). *Status:* built and
installed; a race, so not provoked on purpose. It affects the Android 16 vendor image the same way.

### 39. A closed app's window stays on the PC, frozen
*Symptom:* an app opened from the PC's app menu (the Play Store, for example) is closed with its X, and its last frame stays
on screen for good. Android has no window for it any more (`dumpsys activity` shows no standard task) but the
compositor reports `waydroid.open_windows=1`, and logs `Making inactive window snapshot for <task>` over and over.
*Cause:* launching an app from the PC sets `waydroid.active_apps` to its package. Stock Waydroid's framework clears that
when the app's last window closes; Googlebook's does not (both vendor images), so the compositor keeps the window's
last frame as a snapshot. App Cast windows were never affected because the link daemon resets the property for them.
*Fix:* the in-container watcher in `gb-link-daemon.py` resets `waydroid.active_apps` to `none` once the named app has had
a window and no app windows are left (it waits for the first window so it cannot fire between "launch" and "window"). The
ghost goes about a second after Android removes the window. By hand: `setprop waydroid.active_apps none`.
*Where:* `host/phonehub/gb-link-daemon.py` (`_HEADS_UP_SCRIPT`). *Status:* verified on one machine (Play Store, twice reproduced, once fixed).
With another app window still open the leftover may stay until that one closes; not tested.

### 40. ARM apps crash or hang
*Symptom:* since recovery `17.CL3B.260622.301.R2`, ARM-only apps do not run. With Google's translator selected they abort on opening
(`jni_trampolines.cc:319: CHECK failed: 0 != 0` in the crash log). With Intel's, a Unity game opens, then hangs with about 11 CPU cores busy.
*Cause:* this image has two ARM translators. `ro.dalvik.vm.native.bridge` picks one.
Google's (`libndk_translation.so`) looks up the table `native_bridge_jni_trampolines` in `libnative_bridge_vdso.so`, and the copy of
that library in the image does not have it, so any app whose ARM library has `JNI_OnLoad` aborts. Intel's Houdini
(`libhoudini.so`, the image's default) loads the game, but translates the same few code blocks over 100,000 times, fills
its 132 MB code cache, and deadlocks while clearing it: one thread holds the only translator and waits for all others to pause, and
others wait for the translator. Why it repeats them is unknown. The Android 16 vendor image selects Google's translator and the
Android 17 one selects none, so the first should fail the first way (not tried) and the second fails the second way.
*Fix:* build `libnative_bridge_vdso.so` from AOSP's source with the table added (415 stubs of 8 bytes; the translator hooks each
address, so their code never runs), and select Google's translator in the vendor `build.prop`. Keep the image's
`ro.berberis.is_2nd_native_bridge=true`: with it, `init` mounts Google's ARM libraries over Houdini's. With it set to `false`, ARM apps crash at once.
*Where:* `native/vdso-arm64.S`, `recipe/gbos-overlay.sh`, `build_vendor` in `recipe/gbos-image.sh`. *Status:* verified on one machine (Intel,
Android 17 vendor): a JNI test fails with the image's library and passes with this one, and Tetris and Digimon Alysion (both Unity) run. Not tested: AMD, and the Android 16 vendor image.

### 41. Phone link drops every 45 seconds ("Looking for your nearby devices")
*Symptom:* the Cross-device notification flips between "Connected" and "Looking for your nearby devices" every ~45–60 s even though Play services' LAN socket to the phone stays established. `logcat` shows `[nbz] Connection upgrade timed out for device ... Timed out waiting for 45000 ms`, `More callbacks remain for device ... ignoring disconnect request`, and `Buffering the received message; no callbacks registered ... appPackageName=com.google.ambient.streaming`.
*Cause:* both Play services (`com.google.android.gms`) and the Cross-device app (`com.google.ambient.streaming`) share Play services' `DtdiConnections` connection. When Play services upgrades the link to `WIFI_LAN` (`HIGH`) before `com.google.ambient.streaming` registers its capability listener (at boot, after `refresh_gms`, or when the service is restarted on a live connection), `DtdiConnections` sees bandwidth is requested as `ANY` (`Bandwidth is ANY; registering monitor but not upgrading`) and never emits a new `HIGH` event; `[nbz]` times out after 45 s, tries to disconnect, Play services refuses because its own channel is still open, and `[nbz]` retries in a permanent loop while `dumpsys notification` still reports `Connected` between timeouts.
*Fix:* `gb-hub-link.sh` skips kicking `ForegroundDiscoveryService` when `phone_transport_up` sees an established Play services LAN socket (`kick_fail_streak + cast_repair_streak == 0`), and when no cast window is open (`maybe_recover_upgrade_loop` / `recover_upgrade_loop`), detects fresh `[nbz]` upgrade timeouts or unrouted `com.google.ambient.streaming` buffers on an active socket and resets both `com.google.ambient.streaming` and `com.google.android.gms` together so `ForegroundDiscoveryService` catches the fresh `LOW -> HIGH` upgrade cleanly (rate-limited to at most once every 300 s).
*Where:* `host/phonehub/gb-hub-link.sh`. *Status:* verified live on one machine (dual reset re-established `com.google.ambient.streaming` channel and cleared the 45 s timeout loop).

### 42. Starting GBOS cuts off the PC's own FUSE mounts
*Symptom:* 10 to 20 seconds after GBOS starts, the PC's FUSE file systems die: `/run/user/<uid>/gvfs` answers "Transport endpoint
is not connected" (network folders opened in GNOME Files), `xdg-document-portal` exits with status 21 (Flatpak apps lose file
access), and a running AppImage would lose its files too. Seen on every start since at least 2026-12-09, so not tied to an image update.
*Cause:* Android's `init.rc` mounts the kernel's list of FUSE connections (`mount fusectl none /sys/fs/fuse/connections`), and
`vold` aborts every connection on that list when the framework starts (`abortFuse`, "Aborting fuse connection entry"). In a
container that list is the whole machine's, so Android also aborts the PC's connections.
*Fix:* `umount /sys/fs/fuse/connections` at `on init`, right after `init.rc` mounts it. With the folder empty, vold aborts nothing.
Android's own storage does not need the list: its connections end by themselves when the process holding them exits.
*Where:* `recipe/zzz-googlebook-waydroid.rc`. *Status:* verified on one machine (Intel, Android 17 vendor): the document portal and
GNOME's network folder mount survived two GBOS starts. To bring them back after an older GBOS broke them:
`systemctl --user restart xdg-document-portal`, and log out and in for the network folder.

### 43. After an update the PC keeps running the old network services
*Symptom:* the health check's Network test fails: the container has `eth0`, `wlan0` and `wlan1` but no `eth1`, while the phone
link still works over the other routes. `journalctl -u gb-lan` repeats `No such file or directory:
'/root/.local/share/waydroid/data/local/tmp/gb-lan.conf.tmp'` every few seconds, from a process started days before the update.
*Cause:* `host/install-host.sh` does not restart `gb-lan` and `gb-wifi-host` under a running GBOS (it would pull the network
away), and leaves the new copy for the next boot. A PC that only ever suspends never gets there, so it kept a copy from before the
fix that reads Waydroid's data folder from `config_session`.
*Fix:* `gbos-overlay.sh` runs with GBOS stopped (Update's bake and Upgrade GBOS both go through it), so it restarts each of the two
that started before its installed file changed.
*Where:* `recipe/gbos-overlay.sh`. *Status:* the restart condition tested with a stand-in `systemctl`; not yet run on a PC.
By hand: stop GBOS, `sudo systemctl restart gb-lan gb-wifi-host`, start GBOS (or reboot).

### 44. Touchscreen fingers move ten times too far
*Symptom:* on a PC with a touchscreen, scrolling the app drawer flings hard from a tiny movement, and apps that need precise
taps can ignore them (the slight jitter of a tap is enough to become a drag). Touchpad two-finger scroll is fine.
*Cause:* hwcomposer turns touchpad scroll into a one-finger swipe on the touchscreen device, moving
`persist.waydroid.scroll_sensitivity` x display scale pixels per scroll step. The rc set it to `1.0` (parsed as 1), about one pixel
per step, too little to scroll, so `input-bridge` multiplied every touch position by 10 from where the gesture started. Real fingers
arrive on the same device, so they were multiplied too (a second finger even relative to the first finger's start).
*Fix:* the rc sets `scroll_sensitivity` to 10, the same touchpad speed, made by hwcomposer itself, and `input-bridge` passes
positions through unchanged. Both vendor images read the property (it is set at every boot, not stored in `/data`).
*Where:* `recipe/zzz-googlebook-waydroid.rc`, `native/input-bridge.c`. *Status:* touchpad scroll checked on a laptop without a
touchscreen (same feel as before); the touchscreen itself not yet tested.

### 45. Multi-window apps show only their title bar
*Symptom:* in multi-window mode, an app opened from the PC's app menu (Calendar, YouTube, Tetris) gets its own PC window
showing only Android's title bar (and sometimes the app's toolbar); below it the desktop shows through, while the app
runs and plays sound. Apps without Android's title bar draw. The full GBOS window is fine. `dumpsys SurfaceFlinger` lists
the app's layers as `CLIENT`, and hwcomposer's layer-set log marks them `[skip]`.
*Cause:* since Googlebook 17.CL3B.260622.301.R2, a desktop window has rounded corners and a box shadow. The composer cannot
draw either, so SurfaceFlinger draws those layers itself, into the one full-screen picture. Multi-window mode builds each
PC window from that app's own layers and never shows the full-screen picture, so the content was missing. SystemUI's
`persist.wm.debug.desktop_use_rounded_corners` and `..._use_window_shadows` switch the two off. Turning the shadow off as
well broke something else: the shadowed task layer is how `libgb-sf-waydroid.so` names a layer's task, so a new window's
first frames got a made-up task id (`900000` + a hash of the package), and the PC kept a second, frozen copy that took no
input.
*Fix:* in multi-window mode the rc sets `persist.wm.debug.desktop_use_rounded_corners false` (and `true` again in
single-window mode); the shadow stays on. The task layer still goes to the full-screen picture, which only costs the
shadow a PC window doesn't need. Closing such a window also lagged: entry 39's watcher looked every 2 s, and now wakes on
Android's `wm_task_removed` event, so the window goes about half a second after its X.
*Where:* `recipe/zzz-googlebook-waydroid.rc`, `host/phonehub/gb-link-daemon.py` (`_HEADS_UP_SCRIPT`). *Status:* drawing and
input verified on one machine (Photos, Calendar) with the property set by hand; the rc line and the faster close not yet
through a restart.

---

### 46. The mouse wheel does nothing

*Symptom:* scrolling with a mouse wheel does nothing in any app. Touchpad two-finger scrolling works.
*Cause:* `waydroid_pointer` is an absolute, pen-like device (`ABS_X`/`ABS_Y`, no `REL_X`/`REL_Y`), which Android drives through a touch mapper in POINTER
mode (`dumpsys input`: `Touch Input Mapper (mode - POINTER)`, `Sources: KEYBOARD | MOUSE | STYLUS`). Only a real relative mouse gets Android's cursor mapper, which is
the one that turns `REL_WHEEL` into scroll events. The wheel events do arrive (hwcomposer writes `REL_WHEEL`), Android just ignores them on this device.
Touchpad scrolling works because hwcomposer sends it as a one-finger swipe on the touchscreen stream.
*Fix:* `input-bridge` swallows `REL_WHEEL` and turns it into the same kind of swipe: one virtual finger goes down at the pointer, glides toward a target that each notch
moves by 90 px, and lifts 55 ms after it has been still (Android's VelocityTracker treats a pointer silent for more than 40 ms as stopped, so there is no fling).
It runs from the main loop (8 ms tick), so nothing blocks.
*The trap:* the bridge asserts `BTN_TOOL_PEN` again on the next pointer event whenever no touch is active, and a pen in range makes Android's palm rejection drop all
touchscreen events. The glide has to count as a touch: the pen is not put back while it is active (`!vs_on`). A first version that missed this scrolled nothing at all.
*Tried and dropped:* a second, relative uinput mouse so Android's own cursor mapper would scroll. The Android cursor drifted away from the host cursor (Android scales relative
deltas and applies its own pointer speed), which is why the project uses the absolute model. It is still in the source as `persist.gbos.pointer=rel` (experimental, off by default).
*Where:* `native/input-bridge.c` (needs the NDK build: `gbos-install.py prepare --ndk`; the prebuilt `input-bridge` from the release does not have it).
*Status:* checked by hand on one machine with a mouse wheel; direction, speed and smoothness are `WHEEL_PX` / `WHEEL_HOLD_MS` in the source.

## Things that did not work (and why they are worth knowing)

* **Android's app freezer** (`cached_apps_freezer`, which stops cached apps using CPU and pulling pages back out of swap): always off, `Freezer: Unable to read freezer info: Invalid argument`. The kernel's binder driver records a process by its kernel-wide id (`proc->pid = current->tgid`) while Android inside the container asks by its own namespace's id, so the lookup never matches. It needs a kernel change, so no setting fixes it.
* **Overriding a Google flag with the documented broadcast** (`FLAG_OVERRIDE`): always "Successfully set flag overrides? false", on any package name. The security gate rejects it on a `release-keys` build.
* **Editing the cross-device app's own flag snapshot** while Play services' shared snapshot exists: no effect (entry 16, step 2).
* **Hairpin NAT through the virtual Wi-Fi radio:** broken by `mac80211_hwsim` copying conntrack state.
* **A debugger left attached to the cross-device app:** freezes all threads on each breakpoint evaluation and kills the link (entry 16, step 3). A suspend of more than ~15 s drops the phone link as well; batch reads and `resume`.
* **Labelling the LAN interface as Wi-Fi without the fake access point:** Android decided the Wi-Fi request was satisfied and never joined anything (entry 14).
* **Swapping `libfmq` to fix audio:** the duplicate `libfmq`/`libhidlbase` (system 17 vs older vendor copies) looked guilty and was not.
* **The physical `base-state` override** (`cmd device_state` with a base state) crashes Android's userspace. The "lid" is closed at every start because there is no lid sensor; `cmd device_state state 2` marks it open but flips
  the master mute as a side effect.
* **A framework-only restart** (`setprop ctl.restart zygote`) exposed latent crashes and took the whole UI down once. Stop and start the container instead. Restarting only `audioserver` is safe.
* **`input tap`** is often dropped by the input dispatcher on these windows ("dropping inconsistent event"); a short `input swipe X Y X Y 120` works more often. Reading an app's own log is more reliable than clicking.
* **Plain `strace` from the host** cannot attach to the container; root inside the container can `ptrace`, so push a static tracer. Detaching can kill the tracee (`PTRACE_O_EXITKILL`).
* **Trusting "the stream exists" as proof of sound,** or "the notification text says Connected" as proof of a link: the keeper's first version matched mirrored phone notifications and took healthy links apart. Match the app's own
  ongoing record (`id=1`, channel `device_link_channel_id`).
