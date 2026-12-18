# Host services

Everything GBOS needs on the **host** (the PC), as opposed to inside the container. Installed by `install-host.sh`;
see its header for all options. A **GNOME Integration** install (the phone link without GBOS) uses the same files and
leaves out the parts marked *GBOS only*.

| `system/gb-lan.py` | root service `gb-lan` | Puts the container on your LAN (an ipvlan NIC, `eth1`) so a phone on the same network can see it. Phone Hub needs this. |
| `system/wifi-hwsim.sh` | root service `gb-wifi-host` | Creates a virtual Wi-Fi radio (`mac80211_hwsim`) and moves it into the container so Android believes it has Wi-Fi. Phone Hub needs this. |
| `system/gb-bt-bridge.py` | root service `gb-bt-bridge` | Optional. Shares the host's Bluetooth adapter with the container. |
| `system/gb-share.py` | root service `gb-share` | Optional, *GBOS only.* `GBOS Shared` in your home folder appears as **GBOS Shared** in the sidebar of GBOS's Files app and in every app's file picker: the same files, usable from both sides. Only the GBOS Shared app (`android/gbshared_app`) can reach the folder inside GBOS. |
| `system/gb-firewall.sh` | root service `gb-firewall` | Recommended. Keeps the phone-link ports closed except on networks you trusted (`/etc/gbos/trusted-networks`). |
| `phonehub/gb-hub-link.sh` | user service `gb-hub-link` | *GBOS only.* The Cross-Device link keeper: notices when the link to the phone is down and repairs it. |
| `phonehub/appcast_up.sh` + `injector/` | user service `gb-appcast` | *GBOS only.* The App Cast supervisor: waits for the container, frida-server and the link, then attaches the cast session and keeps it attached. |
| `injector/audio_relay.py` | user service `gb-audio` | Plays the phone's sound on this PC (port 8101). |
| `injector/discover_host.py` | user service `gb-discover` | Lets the phone find this PC without typing an IP (UDP 8096). |
| `phonehub/gb-link-daemon.py` + `gb_continuity.py`, `gb_phone_extras.py`, `gb_phone_media.py` | user service `gb-link-daemon` | Backend for the GNOME extension and the GBOS home-screen widget (port 8092): opens phone windows, Mirror and Phone Desktop, keeps the phone's battery, Bluetooth devices, media and Do Not Disturb state, the re-arm server (8091), and Android 17 Task Continuity ("Continue On", bridge port 8095). |
| `phonehub/gb-offstage-viewer.py` | started by `gb-link-daemon`, one per window | A phone window: a GTK 4 window that plays one of the phone's virtual displays and sends it touch, keys and scrolling. Restarting `gb-link-daemon` closes them. |
| `phonehub/gb-phone-bridge.py` | user service `gb-phone-bridge` | The phone's notifications as GNOME notifications, both ways (port 8093): replies, actions, dismissing, opening the exact screen, and Answer / Decline / Hang up for calls. Also carries the phone widgets on the desktop: their pictures go to `~/.cache/gbos/desk-widgets`, and the extension's requests come in on the private socket `$XDG_RUNTIME_DIR/gbos/gb-phone-bridge.sock`. |
| `phonehub/gb-phone-files.py` | user service `gb-phone-files` | The phone's storage in GNOME Files, over TLS to the phone, through a local WebDAV share (127.0.0.1:8141). |
| `phonehub/gb-android-apps.py` | user service `gb-android-apps` | *GBOS only.* In single-window mode, keeps GBOS's Android app launchers out of the app drawer. |
| `phonehub/gb_continue_dock.py`, `gb-continue-open` | part of `gb-link-daemon`; a launcher | Continue On in the taskbar: the app open on the phone appears as a "Continue *app*" launcher in the favourites, and clicking it opens that app in a phone window. |
| `gnome-extension/gbos-phonehub@thewraith420` | GNOME Shell user extension | The top-bar menu: link and cast status, the battery panel, Recent / Pinned / All Apps, Mirror, Phone Desktop, phone files, Do Not Disturb, and the Sync and Notifications switches; and the phone widgets on the desktop with their **Add widget** picker (`deskWidgets.js`; places in `~/.config/gbos/desk-widgets.json`) (`install-host.sh gnome-extension`). |
| `phonehub/gb-network-trust.py` | user service `gb-network-trust` | Asks with a notification the first time you join a network that isn't on the firewall's list: *Trust this network* or *Not this one*. `gb-network-trust.py list / trust / untrust / forget` to change it later. |
| `phonehub/gb-autostop.sh` | user service `gb-autostop` | *GBOS only.* Finishes a shutdown: stops the Waydroid session when Android powers itself off. |
| `phonehub/gb-phone-setup.sh`, `gb-phone-pair.py` | run by the installer | Phone setup: pairs over Wireless debugging (code or QR), builds and installs GBOS Cast, starts the phone helper and exchanges the TLS keys. |
| `phonehub/gb-userfixes.sh`, `set-main-user.py` | run by hand, once | *GBOS only.* First-run provisioning: the settings inside Android's data that Phone Hub needs (see [INSTALL](../docs/INSTALL.md#6-first-boot-the-main-user-then-sign-in)). |

## Requirements

`waydroid` (already set up by the recipe), `adb` ([how to set it up](../docs/TUTORIAL-adb.md)), a JDK for `jdb`
(`default-jdk-headless`), `python3-venv`, `curl`, `xz-utils`. The system part needs root; the Phone Hub part must
**not** be run as root.

## Install

```sh
host/install-host.sh phonehub --work WORKDIR                                            # full GBOS, as your user
host/install-host.sh integration --work WORKDIR                                         # or: GNOME Integration only
host/install-host.sh gnome-extension                                                    # the top-bar menu
sudo host/install-host.sh system lan wifi share firewall                               # root, full GBOS; add `bt` if wanted
sudo host/install-host.sh system firewall                                              # root, GNOME Integration (optional)
```

The installer runs these for you (its Host services step).

The Phone Hub part copies itself to `~/.local/share/gbos/phonehub`, builds a Python environment with the pinned
`frida` (`requirements.txt`), downloads the pinned `frida-server` and refuses to use it unless its sha256 matches
`sources.lock`, installs the units into `~/.config/systemd/user` and starts them. `--no-start` only enables them.
Remove with `--remove`.

## Configuration

Nothing needs configuring: the container address comes from the DHCP lease Waydroid's `dnsmasq` hands out (asking
`waydroid status` every few seconds used up its root service's file descriptors), the LAN interface from the default
route, the allowed input peers from the running container. To override, copy `config/gbos.env.example` to
`~/.config/gbos/gbos.env` (the installer writes it with everything commented out).

## State and files

* Locks, pid files, logs and the phone-agent token: `$XDG_RUNTIME_DIR/gbos` (private, mode 700, cleared at logout).
  Nothing is kept in `/tmp`.
* Persistent: `~/.cache/gbos` (last phone address, the phone-agent token with mode 600, the phone's app list,
  the downloaded frida-server).

Handy commands:

```sh
~/.local/share/gbos/phonehub/appcast_up.sh status     # one-screen state of container, frida, link, session
~/.local/share/gbos/phonehub/gb-reconnect.sh          # force a repair of the link and the cast
journalctl --user -u gb-hub-link -u gb-appcast -f     # the services' own logs
```

## Ports

| Port | Where | Purpose |
|---|---|---|
| 8098 | host, LAN, TLS | video pushed by the phone |
| 8101 | host, LAN, TLS | cast audio from the phone |
| 8091 | host, LAN, TLS | "re-arm" server the phone app's button talks to |
| 8093 | host, LAN, TLS | phone notifications (`gb-phone-bridge`) |
| 8094 | host, LAN, TLS | the phone's app list |
| a free port per window | host, LAN, TLS | video for a phone window |
| 8096/udp | host, LAN | discovery (signed replies) |
| 8099 / 8100 | Waydroid bridge only | video / input relays towards the container |
| 8140 | phone, TLS | the phone helper's control channel (touch, keys, commands), phone files, PIN unlock |
| 8110 and the gesture agent (8099+) | phone, loopback only | reached only from the phone itself |
| 8141 | host, loopback only | the local WebDAV share that GNOME Files opens |
| 8092 | Waydroid bridge and loopback | widget + GNOME extension link daemon |
| 8095 | Waydroid bridge only | Android 17 Task Continuity (`gb_continuity.py`) |

## Trust model (read this before exposing the PC on an untrusted network)

This is built for a home or office LAN, not for a hostile one.

* **Everything between the PC and the phone is TLS 1.3 with pinned certificates**, set up over adb when the phone is
  paired (`gb-phone-setup.sh`, and again with each re-arm). There is no plaintext fallback.
  * PC to phone: the PC accepts only the phone's certificate, then sends the per-install token inside TLS.
  * Phone to PC: the phone accepts only the PC's certificate, then proves itself with a secret derived from the token.
    The GBOS Cast app holds that secret, not the token, so it cannot drive the helper.
  * The greetings inside some channels still contain a fixed word from the source (`gbos-cast-v1`). Nothing relies on
    it.
* What remains in clear on the network: discovery (the phone asking where the PC is; replies are signed with the
  token), and the ordinary metadata of who talks to whom, when and how much.
* With the `firewall` part the fixed phone-link ports are open only on networks you trusted. You are asked once per
  network (`gb-network-trust`); the list is a plain file owned by your user, so no `sudo` is needed to change it.
* The keys and token live in `~/.cache/gbos/` (mode 0600/0700). Anyone who can read your files can use the link.
* The input relay (the one that can drive your phone) only accepts connections from this PC and the container,
  and the phone agent additionally checks a random per-install token.
* `gb-link-daemon` is unauthenticated and listens on the Waydroid bridge, so **any app inside GBOS** can ask it to
  reconnect or open a cast window. It cannot do anything else.
* `frida-server` runs as root inside the container and is controlled over adb. The container's `adbd` listens on
  every interface (`*:5555`) and requires an authorized key (`ro.adb.secure=1`). `gb-lan.sh` additionally drops
  port 5555 on the LAN-facing NIC (`eth1`), so the phone and other LAN machines cannot reach it. If you stop
  using `gb-lan` or change its interface, keep that rule (or an equivalent firewall rule) in place.

## Status

Run on the developer's laptop since the start. During v0.6.0-pre the full `install-host.sh` (`phonehub` and
`integration`, venv, pip, frida-server download, `systemctl enable`) also ran through the installer on a second,
freshly installed machine. Units pass `systemd-analyze verify`; `--stage` renders the files without touching the
running services.
