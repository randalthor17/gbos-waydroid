#!/usr/bin/env bash
# Make the working upstream WebView part of the system, REPLACING the broken Google WebView 149, and bake in the
# serviceability stub. Everything goes into the Waydroid overlay (the same place gbos-image.sh writes), so it survives a
# /data wipe/reset and is applied on every boot. It does NOT touch /data (account and apps stay).
#
#   1) WebView: the factory APK /product/app/WebViewGoogle/WebViewGoogle.apk (Google WebView 149, whose fetch()/XHR
#      never complete in this container) is SHADOWED by the upstream Chromium 158 build (package
#      com.android.webview). After this the factory 149 no longer exists on the system. The folder keeps its old
#      name only because overlayfs replaces the file at the same path; Android uses the package name, not the path.
#   2) Stub: vendor.google.desktop.serviceability (lets Task Manager / Diagnostics open) -> /system_ext/app.
#   3) gb-firstboot.sh and unlock-signin (WebView flags without --single-process) are re-installed;
#      gb-firstboot.sh also selects com.android.webview as the provider every boot, as a safety net.
#
# Usage:  1) shut Waydroid down cleanly    2) sudo bash gbos-overlay.sh    3) start Waydroid
#         sudo bash gbos-overlay.sh --remove   undoes 1) and 2) (the factory 149 comes back)
set -e
W="$(cd "$(dirname "$0")" && pwd)"
OV=/var/lib/waydroid/overlay
WV_SRC="$W/wv_test/chrome-android-desktop/apks/SystemWebView.apk"
STUB_SRC="$W/svc_stub_apk/build/serviceability-stub.apk"
WV_DIR="$OV/product/app/WebViewGoogle"
STUB_DST="$OV/system_ext/app/ServiceabilityStub"

if [ "$(id -u)" != 0 ]; then echo "run with sudo"; exit 1; fi

if [ "${1:-}" = "--remove" ]; then
    rm -rf "$WV_DIR" "$STUB_DST" "$OV/system_ext/app/GbHubWidget" "$OV/system_ext/app/GbShared"
    rm -f "$OV/vendor/etc/vintf/manifest.xml" "$OV/vendor/etc/media_codecs_c2.xml"; rmdir "$OV/vendor/etc/vintf" 2>/dev/null || true
    rm -f "$OV/system/lib64/libselinux.so" /var/lib/waydroid/overlay_rw/system/system/lib64/libselinux.so   # host-side rm: no whiteout
    rm -f "$OV/product/overlay/GbLanWifiOverlay.apk"; rmdir "$OV/product/overlay" 2>/dev/null || true
    rm -f "$OV/system/bin/gb-fakeap.sh" "$OV/system/bin/gb-fridaserver.sh" "$OV/system/bin/gb-dhcpd" "$OV/system/bin/gb-portrelay" "$OV/system/bin/gb-portrelay.sh" "$OV/system/bin/gb-zygote-stub" "$OV/system/bin/gb-wifi.sh" "$OV/system/bin/gb-storagemount.sh" "$OV/system/etc/fakewifi.apk" "$OV/vendor/etc/vintf/manifest/android.hardware.wifi.xml" "$OV/vendor/etc/init/android.hardware.cas@1.2-service.rc" "$OV/vendor/etc/init/android.hardware.media.omx@1.0-service.rc" "$OV/vendor/etc/init/android.hardware.camera.provider@2.7-external-service.rc" "$OV/vendor/etc/init/android.hardware.wifi.supplicant-service.rc" "$OV/system/etc/init/udsattestation.rc"; rmdir "$OV/vendor/etc/vintf/manifest" 2>/dev/null || true
    rm -f "$OV/system/bin/gb-helpers.sh" "$OV/system/etc/gb-helpers.jar"
    rm -f "$OV/system/lib64/berberis/arm64/libnative_bridge_vdso.so"; rmdir "$OV/system/lib64/berberis/arm64" "$OV/system/lib64/berberis" 2>/dev/null || true
    rm -f "$OV/system/bin/gb-lan.sh" "$OV/system/etc/ethcfg.apk" "$OV/system/bin/gb-nosensors.sh" "$OV/system/bin/gb-bthal.sh" "$OV/system/etc/bthal.apk" "$OV/system/bin/gb-audiofix.sh" "$OV/system/bin/gb-waydroidplatform.sh" "$OV/system/etc/waydroid-platform.jar" "$OV/system/bin/gb-continuity.sh" "$OV/system/etc/gb-continuity.jar" "$OV/system/bin/gb-surfaceflinger.sh" "$OV/system/lib64/libgb-sf-waydroid.so" "/var/lib/waydroid/overlay_rw/system/system/lib64/libgb-sf-waydroid.so" "$OV/system/lib64/vendor.waydroid.display@1.0.so" "/var/lib/waydroid/overlay_rw/system/system/lib64/vendor.waydroid.display@1.0.so" "$OV/system/bin/hw/vendor.waydroid.task@1.0-service" "/var/lib/waydroid/overlay_rw/system/system/bin/hw/vendor.waydroid.task@1.0-service" "$OV/system/bin/gb-hwcomposer.sh" "$OV/vendor/lib64/libgb-hwc-waydroid.so" "/var/lib/waydroid/overlay_rw/vendor/lib64/libgb-hwc-waydroid.so" "$OV/vendor/etc/permissions/android.hardware.bluetooth_le.xml" "$OV/vendor/etc/permissions/android.hardware.usb.host.xml" "$OV/system/etc/audioctl.apk" "$OV/system/lib64/libaudiohal@7.1.so" "/var/lib/waydroid/overlay_rw/system/system/lib64/libaudiohal@7.1.so" "$OV/system/lib64/libinputflinger.so" "/var/lib/waydroid/overlay_rw/system/system/lib64/libinputflinger.so" "$OV/system/bin/input-bridge" "/var/lib/waydroid/overlay_rw/system/system/bin/input-bridge"
    rmdir "$OV/product/app" "$OV/product" 2>/dev/null || true
    echo "Removed the GBOS overlay files. It takes effect the next time GBOS starts."
    exit 0
fi

# Parts of the overlay are patched copies of files from Google's image. On top of a system image from another build
# they break Android, so refuse. An image with no mark is from before marks existed: the first supported build.
IMG=/etc/waydroid-extra/images/system.img
if [ -f "$W/gbos-base.id" ] && [ -f "$IMG" ]; then
    have="$(cat "$IMG.base" 2>/dev/null || echo 3c4dc7f636f29a1207e71d001fd2864aa20ce8354faecd2ef1ae47582b977f6c)"
    if [ "$have" != "$(cat "$W/gbos-base.id")" ]; then
        echo "The installed GBOS is from a different base image than this work folder, so nothing was changed."
        echo "To move GBOS to this folder's base image and keep your data, run:  sudo ./gbos-image.sh upgrade"
        exit 1
    fi
fi

for f in "$WV_SRC" "$STUB_SRC" "$W/gb-firstboot.sh" "$W/unlock-signin" "$W/fix-ui.js" "$W/android.software.virtualization_framework.xml" "$W/android.hardware.usb.host.xml" "$W/android.hardware.bluetooth_le.xml"; do
    [ -f "$f" ] || { echo "missing: $f"; exit 1; }
done
# The rootfs is only populated while the container runs, so the factory path can't be checked here; it was verified on
# the device (/product/app/WebViewGoogle/WebViewGoogle.apk). Only complain if the rootfs IS present but lacks it.
if [ -d /var/lib/waydroid/rootfs/product/app ] && [ ! -f /var/lib/waydroid/rootfs/product/app/WebViewGoogle/WebViewGoogle.apk ]; then
    echo "factory WebView path not found in the mounted rootfs; aborting"; exit 1
fi
if pgrep -f "lxc-start.*waydroid" >/dev/null 2>&1; then
    echo "GBOS is running, so nothing was changed. Stop it, then run this again:"
    echo "    waydroid session stop && sudo waydroid container stop"
    exit 1
fi

install -d -m 755 "$OV/product" "$OV/product/app" "$WV_DIR" "$STUB_DST"
install -m 644 "$WV_SRC"   "$WV_DIR/WebViewGoogle.apk"      # shadows the factory 149 file at the same path
install -m 644 "$STUB_SRC" "$STUB_DST/ServiceabilityStub.apk"
# Phone Hub desktop widget (com.gbos.hub): shows the Cross-Device link state and has a Reconnect button. It talks to the host's
# gb-link-daemon (host/install-host.sh phonehub) on the Waydroid bridge, port 8092. Baked as a system app so every user has it
# and a reset of Android's data keeps it. Built only by `gbos-install.py prepare --phone-hub`.
if [ -f "$W/gbhub_widget/build/gbhub_widget.apk" ]; then
    install -D -m 644 "$W/gbhub_widget/build/gbhub_widget.apk" "$OV/system_ext/app/GbHubWidget/GbHubWidget.apk"
    echo "baked the Phone Hub widget (add it from the desktop's widget picker: 'Phone Hub')"
else
    echo "Phone Hub widget not built (prepare without --phone-hub): skipped"
fi
# "GBOS Shared" in the Files app's sidebar: the PC folder that host/system/gb-share.py mounts for it. Without that helper it shows
# nothing. A system app, so every user has it. Older work folders have not built it: then skipped.
if [ -f "$W/gbshared_app/build/gbshared.apk" ]; then
    install -D -m 644 "$W/gbshared_app/build/gbshared.apk" "$OV/system_ext/app/GbShared/GbShared.apk"
fi
install -D -m 755 "$W/gb-firstboot.sh" "$OV/system/bin/gb-firstboot.sh"
install -D -m 755 "$W/gb-audiofix.sh" "$OV/system/bin/gb-audiofix.sh"   # master-mute watcher (sound)
install -D -m 755 "$W/gb-nosensors.sh" "$OV/system/bin/gb-nosensors.sh"   # no sensors, instead of the vendor's invented ones
install -D -m 755 "$W/gb-bthal.sh" "$OV/system/bin/gb-bthal.sh"   # Bluetooth HAL launcher (real adapter via host helper, else simulated)
install -D -m 644 "$W/bthal_app/build/bthal.apk" "$OV/system/etc/bthal.apk"   # Java Bluetooth HCI HAL
install -D -m 755 "$W/gb-lan.sh" "$OV/system/bin/gb-lan.sh"   # LAN presence, container half (applies the host-chosen static IP)
install -D -m 644 "$W/ethcfg_app/build/ethcfg.apk" "$OV/system/etc/ethcfg.apk"   # Android Ethernet-manager CLI
# Fake Wi-Fi: stub Wi-Fi HAL + stub wificond (one app_process service) and the VINTF declaration of the HAL (section 3.18).
install -D -m 755 "$W/gb-wifi.sh" "$OV/system/bin/gb-wifi.sh"
install -D -m 755 "$W/fakeap/gb-fakeap.sh" "$OV/system/bin/gb-fakeap.sh"   # fake Wi-Fi access point named like the host network (section 3.20)
install -D -m 755 "$W/portrelay/gb-portrelay.sh" "$OV/system/bin/gb-portrelay.sh"   # 127.0.0.1:2222 -> Terminal VM sshd
install -D -m 755 "$W/portrelay/gb-portrelay" "$OV/system/bin/gb-portrelay"
install -D -m 755 "$W/gb-zygote-stub" "$OV/system/bin/gb-zygote-stub"   # required: the rc's zygote_secondary runs it
install -D -m 755 "$W/fakeap/gb-dhcpd" "$OV/system/bin/gb-dhcpd"        # its tiny DHCP server (static binary)
install -D -m 755 "$W/wallpaper-sync-daemon.sh" "$OV/system/bin/wallpaper-sync-daemon.sh"   # user 10 -> user 0 wallpaper/Monet sync
install -D -m 644 "$W/fakewifi_app/build/fakewifi.apk" "$OV/system/etc/fakewifi.apk"
install -D -m 644 "$W/fakewifi_app/vintf/android.hardware.wifi.xml" "$OV/vendor/etc/vintf/manifest/android.hardware.wifi.xml"
# Neutralize crashing 32-bit vendor HAL services and missing hardware daemons
install -D -m 644 "$W/hal-stubs/android.hardware.cas@1.2-service.rc" "$OV/vendor/etc/init/android.hardware.cas@1.2-service.rc"
install -D -m 644 "$W/hal-stubs/android.hardware.media.omx@1.0-service.rc" "$OV/vendor/etc/init/android.hardware.media.omx@1.0-service.rc"
install -D -m 644 "$W/hal-stubs/android.hardware.camera.provider@2.7-external-service.rc" "$OV/vendor/etc/init/android.hardware.camera.provider@2.7-external-service.rc"
install -D -m 644 "$W/hal-stubs/android.hardware.wifi.supplicant-service.rc" "$OV/vendor/etc/init/android.hardware.wifi.supplicant-service.rc"
install -D -m 644 "$W/hal-stubs/udsattestation.rc" "$OV/system/etc/init/udsattestation.rc"
install -D -m 755 "$W/gb-storagemount.sh" "$OV/system/bin/gb-storagemount.sh"
# frida-server supervisor for App Cast: starts /data/local/tmp/frida-server at boot and keeps it alive, so the
# host no longer has to start the instrumentation daemon after every Waydroid restart (see gb-fridaserver.sh).
install -D -m 755 "$W/gb-fridaserver.sh" "$OV/system/bin/gb-fridaserver.sh"
# LAN NIC as Wi-Fi (retry 2026-10-20, now that the fake Wi-Fi in section 3.18 makes Wi-Fi "enabled"): static overlay on the connectivity resources that sets
# config_ethernet_interfaces to "eth1;...;;1" (transport 1 = WIFI), so apps see eth1 (the host-LAN ipvlan link) as a connected Wi-Fi network.
# Phone Hub's setup asks for "both devices on the same Wi-Fi network". Read once at boot; to drop it, delete the file below and bake again.
install -D -m 644 "$W/lan_wifi_overlay/build/lan-wifi-overlay.apk" "$OV/product/overlay/GbLanWifiOverlay.apk"
# unlock-signin rewrites the WebView flags file every second; this build no longer forces --single-process/--no-sandbox
# (with WebView 158 single-process made com.anthropic.claude abort: render_process_host_impl.cc InSameStoragePartition).
install -D -m 755 "$W/unlock-signin" "$OV/system/bin/unlock-signin"
install -D -m 644 "$W/audioctl_app/build/audioctl.apk" "$OV/system/etc/audioctl.apk"   # tiny audio-service CLI used by gb-firstboot.sh (master-mute fix)
# waydroidplatform + Continue On bridge + eth1 hold share one process (gb-helpers). Their old standalone jars/scripts are removed
# (the .rc no longer starts them) so a baked image can't end up running both.
rm -f "$OV/system/bin/gb-waydroidplatform.sh" "$OV/system/etc/waydroid-platform.jar" "$OV/system/bin/gb-continuity.sh" "$OV/system/etc/gb-continuity.jar"
if [ -f "$W/gb-helpers.sh" ] && [ -f "$W/gb_helpers/build/gb-helpers.jar" ]; then
    install -D -m 755 "$W/gb-helpers.sh" "$OV/system/bin/gb-helpers.sh"
    install -D -m 644 "$W/gb_helpers/build/gb-helpers.jar" "$OV/system/etc/gb-helpers.jar"
fi
if [ -f "$W/gb-surfaceflinger.sh" ]; then
    install -D -m 755 "$W/gb-surfaceflinger.sh" "$OV/system/bin/gb-surfaceflinger.sh"
fi
# services.jar with the companion-device race fixed (patch-services-cdm-race.py, built by derive_patched.py): a Cross-Device
# reconnect no longer crashes system_server. The image's precompiled services.odex no longer matches, so ART runs this jar
# through the JIT (correct, a little slower to start). An older work dir without it simply keeps the stock jar.
if [ -f "$W/services-gb.jar" ]; then
    install -D -m 644 "$W/services-gb.jar" "$OV/system/framework/services.jar"
fi
if [ -f "$W/libgb-sf-waydroid.so" ]; then
    install -D -m 644 "$W/libgb-sf-waydroid.so" "$OV/system/lib64/libgb-sf-waydroid.so"
fi
if [ -f "$W/donor-task/vendor.waydroid.display@1.0.so" ]; then
    install -D -m 644 "$W/donor-task/vendor.waydroid.display@1.0.so" "$OV/system/lib64/vendor.waydroid.display@1.0.so"
fi
if [ -f "$W/donor-task/vendor.waydroid.task@1.0-service" ] && [ -f "$W/patch-waydroid-task.py" ]; then
    python3 "$W/patch-waydroid-task.py" "$W/donor-task/vendor.waydroid.task@1.0-service" "$OV/system/bin/hw/vendor.waydroid.task@1.0-service"
    chmod 755 "$OV/system/bin/hw/vendor.waydroid.task@1.0-service"
fi
if [ -f "$W/gb-hwcomposer.sh" ]; then
    install -D -m 755 "$W/gb-hwcomposer.sh" "$OV/system/bin/gb-hwcomposer.sh"
fi
if [ -f "$W/libgb-hwc-waydroid.so" ]; then
    install -D -m 644 "$W/libgb-hwc-waydroid.so" "$OV/vendor/lib64/libgb-hwc-waydroid.so"
fi
# ARM apps: Google's translator needs a table that its companion library in this image lacks (native/vdso-arm64.S). Android's
# init mounts this folder over /system/lib64/arm64 when that translator is selected, so one copy is enough.
if [ -f "$W/libnative_bridge_vdso.so" ]; then
    install -D -m 644 "$W/libnative_bridge_vdso.so" "$OV/system/lib64/berberis/arm64/libnative_bridge_vdso.so"
fi
install -D -m 644 "$W/fix-ui.js" "$OV/system/etc/fix-ui.js"   # sign-in page injection (incl. focused-input paint fix); gb-firstboot copies it to /data if absent
# Linux Terminal (AVF): the framework only registers VirtualMachineManager when this feature is declared; the stripped vendor image omits it.
# USB host: without this feature UsbService never creates its UsbHostManager, so Android cannot enumerate or open any USB device
# (no UsbManager device list, no USB passthrough to apps or to the Linux Terminal VM). The container already has /dev/bus/usb
# nodes (660 root:usb, created by ueventd, hotplug included since the container is privileged).
# Bluetooth LE: the stack here brings up LE (BLE_ON) but the system only declares android.hardware.bluetooth, not bluetooth_le.
# Google Nearby / Quick Share, Fast Pair, Companion Device and phone-integration components gate on the LE feature.
install -D -m 644 "$W/android.hardware.bluetooth_le.xml" "$OV/vendor/etc/permissions/android.hardware.bluetooth_le.xml"
install -D -m 644 "$W/android.hardware.usb.host.xml" "$OV/vendor/etc/permissions/android.hardware.usb.host.xml"
install -D -m 644 "$W/android.software.virtualization_framework.xml" "$OV/vendor/etc/permissions/android.software.virtualization_framework.xml"
install -D -m 644 "$W/zzz-googlebook-waydroid.rc" "$OV/system_ext/etc/init/zzz-googlebook-waydroid.rc"
# Linux Terminal (AVF) needs libselinux getprevcon() to work: virtmgr calls it during createVm, and it reads
# /proc/thread-self/attr/prev, which this container's kernel (AppArmor, no SELinux) always answers with EINVAL, so
# every VM creation failed with "getprevcon failed: Invalid argument". Patch ONE instruction in a copy of the stock
# libselinux.so: getprevcon's reference to the string "prev" is redirected to the existing string "current", so it
# returns the process's AppArmor label (non-NULL) instead of failing. SELinux is disabled in this container, so no
# SELinux enforcement is affected. The original is kept as libselinux.orig.so; undo with --remove.
python3 - "$W/libselinux.orig.so" "$OV/system/lib64/libselinux.so" <<'PYEOF'
import hashlib, struct, sys
src, dst = sys.argv[1], sys.argv[2]
b = bytearray(open(src, "rb").read())
assert len(b) == 151920 and hashlib.md5(b).hexdigest() == "2be75f3ef761ab1da05a35f5a00730cb", "unexpected libselinux.orig.so"
INS = 0x17483                                   # lea rdx,[rip+disp32] inside getprevcon (file offset == vaddr here)
assert b[INS:INS+3] == bytes([0x48, 0x8d, 0x15]), "unexpected opcode"
cur = struct.unpack("<i", b[INS+3:INS+7])[0]
assert INS + 7 + cur == 0x3fd4 and b[0x3fd4:0x3fd9] == b"prev\0", "getprevcon does not reference 'prev'"
assert b[0x4968:0x4970] == b"current\0", "'current' string not at expected address"
b[INS+3:INS+7] = struct.pack("<i", 0x4968 - (INS + 7))
orig = open(src, "rb").read()
diff = [i for i, (x, y) in enumerate(zip(orig, b)) if x != y]
assert len(orig) == len(b) and diff and all(INS + 3 <= i < INS + 7 for i in diff), "unexpected bytes changed"
import os
os.makedirs(os.path.dirname(dst), exist_ok=True)
open(dst, "wb").write(b); os.chmod(dst, 0o644)
print("patched libselinux.so")
PYEOF
# Hosts with no active LSM (NixOS default): getcon()/getpidcon() fail with EINVAL and keystore2 then fails every call, so
# system_server dies. Make them succeed (recipe/patch-libselinux-getcon.py). Harmless where an LSM is active.
python3 "$W/patch-libselinux-getcon.py" "$OV/system/lib64/libselinux.so" "$OV/system/lib64/libselinux.so" || exit 1
# Fullscreen / display-resize crash: Waydroid's input-bridge presents the host pointer as an absolute PEN that is held "in
# range" forever (BTN_TOOL_PEN is set once and never released), so Android keeps a permanent stylus hover. When the display
# size changes (e.g. hiding the host's top panel so the window goes fullscreen) the touch mapper is reconfigured and
# forgets that hover WITHOUT sending HOVER_EXIT; the next event is HOVER_ENTER while InputDispatcher still holds the old
# hover, which trips LOG(FATAL) "Expected ACTION_HOVER_MOVE instead of ..." (InputDispatcher.cpp:741) and aborts
# system_server (= whole Android session dies). The dispatcher already copes with stale hovering windows right after that
# check (it synthesizes the HOVER_EXITs), so only the abort is wrong here. Patch the severity argument of that one
# LogMessage constructor in a copy of libinputflinger.so: `mov ecx,r12d` (44 89 e1) -> `push 4; pop rcx` (6a 04 59), i.e.
# the message is logged as ERROR instead of FATAL. Original kept as libinputflinger.orig.so; undo with --remove.
python3 - "$W/libinputflinger.orig.so" "$OV/system/lib64/libinputflinger.so" <<'PYEOF'
import hashlib, os, sys
src, dst = sys.argv[1], sys.argv[2]
b = bytearray(open(src, "rb").read())
assert len(b) == 4494696 and hashlib.md5(b).hexdigest() == "4eae715a4fd1006bc0c0b7ad558734b3", "unexpected libinputflinger.orig.so"
OFF = 0x323760                                  # file offset == vaddr in this R+E segment
assert bytes(b[OFF-5:OFF]) == bytes.fromhex("bae5020000"), "line number 741 (0x2e5) not loaded just before the patch site"
assert bytes(b[OFF:OFF+3]) == bytes.fromhex("4489e1"), "unexpected patch-site bytes"
assert bytes(b[OFF+3:OFF+9]) == bytes.fromhex("41b9ffffffff"), "unexpected code after patch site"
assert bytes(b[OFF+9:OFF+10]) == b"\xe8", "LogMessage constructor call not where expected"
orig = bytes(b)
b[OFF:OFF+3] = bytes.fromhex("6a0459")
diff = [i for i, (x, y) in enumerate(zip(orig, b)) if x != y]
assert len(orig) == len(b) and diff and all(OFF <= i < OFF + 3 for i in diff), "unexpected bytes changed"
os.makedirs(os.path.dirname(dst), exist_ok=True)
open(dst, "wb").write(b); os.chmod(dst, 0o644)
print("patched libinputflinger.so")
PYEOF
# Pointer range vs fullscreen: the stock-layout input-bridge declared a 1920x1045 window (Y range 0..1044), which Android scales
# onto the display, so with the host panel hidden (display 1920x1080) the pointer vanished in the bottom strip. native/input-bridge.c
# is built with PTR_H=1080 (Y range 0..1079) instead, so no byte-patch is needed here: install the rebuilt binary.
# Trade-off: with the panel visible (1045-high window) the mapping is ~3% stretched the other way.
install -D -m 755 "$W/input-bridge" "$OV/system/bin/input-bridge"
# A copy of these in the writable upper layer (overlay_rw) SHADOWS the lower-layer copy installed above, so the container
# would keep running the old file. Drop stale upper copies so the lower (baked) ones take effect. Paths in overlay_rw:
# system/system/..., system/system_ext/..., system/product/... and vendor/... (no second "vendor"). MEASURED 2026-12-09:
# with vendor/vendor/... here, a stale libgb-hwc-waydroid.so from 11-26 kept shadowing every newer bake.
for f in system/system/bin/unlock-signin system/system/bin/gb-firstboot.sh system/system/bin/gb-audiofix.sh system/system/bin/gb-waydroidplatform.sh system/system/etc/waydroid-platform.jar system/system/bin/gb-continuity.sh system/system/etc/gb-continuity.jar system/system/bin/gb-helpers.sh system/system/etc/gb-helpers.jar system/system/bin/gb-surfaceflinger.sh system/system/lib64/libgb-sf-waydroid.so system/system/lib64/vendor.waydroid.display@1.0.so system/system/bin/hw/vendor.waydroid.task@1.0-service system/system/bin/gb-hwcomposer.sh vendor/lib64/libgb-hwc-waydroid.so system/system/lib64/berberis/arm64/libnative_bridge_vdso.so system/system/bin/gb-nosensors.sh system/system/bin/gb-bthal.sh system/system/bin/gb-lan.sh system/system/bin/gb-wifi.sh system/system/bin/gb-fakeap.sh system/system/bin/gb-dhcpd system/system/bin/gb-storagemount.sh system/system/bin/gb-portrelay system/system/bin/gb-portrelay.sh system/system/bin/gb-zygote-stub system/system/bin/gb-fridaserver.sh system/system/etc/fakewifi.apk system/system/etc/ethcfg.apk system/system/etc/bthal.apk system/system/etc/fix-ui.js system/system/etc/audioctl.apk system/system/lib64/libselinux.so system/system/lib64/libinputflinger.so system/system/bin/input-bridge system/system_ext/etc/init/zzz-googlebook-waydroid.rc system/system/etc/init/udsattestation.rc system/system/etc/init/magisk.rc vendor/etc/init/android.hardware.cas@1.2-service.rc vendor/etc/init/android.hardware.media.omx@1.0-service.rc vendor/etc/init/android.hardware.camera.provider@2.7-external-service.rc vendor/etc/init/android.hardware.wifi.supplicant-service.rc system/product/etc/permissions/android.hardware.biometrics.face.xml; do
    rm -f "/var/lib/waydroid/overlay_rw/$f"
done
rm -rf "$OV/system/etc/init/magisk" "/var/lib/waydroid/overlay_rw/system/system/etc/init/magisk" "$OV/product/etc/permissions/android.hardware.biometrics.face.xml"
# Made for the Android 16 vendor image and wrong on this one: a replacement VINTF manifest (it declared the old HIDL
# audio HAL) and a patched libaudiohal@7.1 (the audio HAL is AIDL now). An upgraded GBOS still has them, so remove both.
rm -f "$OV/vendor/etc/vintf/manifest.xml" /var/lib/waydroid/overlay_rw/vendor/etc/vintf/manifest.xml \
      "$OV/system/lib64/libaudiohal@7.1.so" "/var/lib/waydroid/overlay_rw/system/system/lib64/libaudiohal@7.1.so"
# Codec list. Android builds the list of codecs apps can use (MediaCodecList) from /vendor/etc/media_codecs_c2.xml. This vendor
# image only ships the software Codec2 list under another name (media_codecs_google_c2.xml, which includes the audio and video
# lists), and its media_codecs.xml is an empty template; there are no usable OMX codecs. Without this link the list is EMPTY
# ("MediaCodecList generated and serialized (56 bytes)"): no app can find a decoder or encoder, so video and audio playback,
# recording and calls fail inside apps.
ln -sfn media_codecs_google_c2.xml "$OV/vendor/etc/media_codecs_c2.xml"

# Storage fix (fstab + loop device + fstab-suffix rc): also written into the persistent overlay layer, because
# `waydroid init -f` (run by gbos-image.sh) deletes overlay_rw, where it used to live.
bash "$W/fix-storage-persist.sh" >/dev/null && echo "storage fix written to the persistent overlay layer"

# The PC's halves of the network (host/install-host.sh lan, wifi) are not restarted under a running GBOS, so an update
# installs their new copy for "the next boot", and a PC that only ever suspends kept running the old one for good
# (FOUND 2026-12-17: an x360 ran a 5-day-old gb-lan that looked in the wrong data folder, so GBOS had no LAN). GBOS is
# stopped here: restart each one that started before its installed file changed.
for s in gb-lan:gb-lan.py gb-wifi-host:wifi-hwsim.sh; do
    unit=${s%%:*} file=/usr/local/sbin/${s#*:}
    started=$(systemctl show -p ActiveEnterTimestamp --value --timestamp=unix "$unit" 2>/dev/null | tr -d @)
    if [ -f "$file" ] && [ -n "$started" ] && [ "$started" -lt "$(stat -c %Y "$file")" ] && systemctl -q is-active "$unit"; then
        systemctl restart "$unit" && echo "restarted $unit: it was still running the copy from before the last update"
    fi
done

echo "Done. The overlay is in place; it applies the next time GBOS starts."
