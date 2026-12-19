# The Phone Hub host services ("GNOME Integration": the phone link without GBOS), packaged for Nix.
#
# Nothing is built: the scripts are copied into the store unchanged and run through `gbos-python`, a wrapper that provides
# what a Debian install gets from apt (PyGObject + GTK 4 + libadwaita + GStreamer, and the command-line tools the scripts
# call). The phone apps (GBOS Cast, the phone helper) are NOT part of this package: they are signed with a key made on
# your machine, see README-NIX.md.
{
  lib,
  stdenv,
  python3,
  makeWrapper,
  wrapGAppsHook4,
  gobject-introspection,
  gtk4,
  libadwaita,
  glib,
  gdk-pixbuf,
  gvfs,
  gst_all_1,
  android-tools,
  openssl,
  libnotify,
  zenity,
  networkmanager,
  curl,
  xz,
  openjdk21_headless,
  bash,
  coreutils,
  gnugrep,
  gnused,
  gawk,
  procps,
  util-linux,
  iproute2,
  netcat-openbsd,
  pipewire,
  systemd,
}:

let
  python = python3.withPackages (ps: [
    ps.pygobject3
    ps.pycairo
    ps.qrcode
    ps.websockets
  ]);

  runtimeTools = [
    python
    bash
    coreutils
    gnugrep
    gnused
    gawk
    procps # pkill, pgrep
    util-linux # setsid, flock
    iproute2 # ip, ss
    netcat-openbsd # nc
    android-tools # adb
    openjdk21_headless # jdb
    openssl
    libnotify # notify-send
    zenity
    networkmanager # nmcli
    glib # gio, gsettings, gdbus
    curl
    xz
    pipewire # pw-cat
    systemd # systemctl, loginctl
  ];
in
stdenv.mkDerivation {
  pname = "gbos-phonehub";
  version = lib.removeSuffix "\n" (builtins.readFile ../VERSION);

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../VERSION
      ../host/phonehub
      ../host/config
      ../host/gnome-extension
    ];
  };

  nativeBuildInputs = [
    makeWrapper
    wrapGAppsHook4
    gobject-introspection
  ];
  buildInputs = [
    gtk4
    libadwaita
    glib
    gdk-pixbuf
    gvfs # gio's dav:// backend, for the phone's files
    gst_all_1.gstreamer
    gst_all_1.gst-plugins-base
    gst_all_1.gst-plugins-bad # h264parse
    gst_all_1.gst-plugins-rs # gtk4paintablesink
    gst_all_1.gst-libav # avdec_h264
  ];

  # The scripts say `#!/usr/bin/env python3`; leave that alone so it resolves to gbos-python's environment through PATH.
  dontPatchShebangs = true;
  dontWrapGApps = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p $out/share/gbos $out/bin
    cp -r host/phonehub $out/share/gbos/phonehub
    cp -r host/config $out/share/gbos/config
    cp -r host/gnome-extension $out/share/gbos/gnome-extension
    cp VERSION $out/share/gbos/VERSION

    makeWrapper ${python}/bin/python3 $out/bin/gbos-python
    makeWrapper ${bash}/bin/bash $out/bin/gbos-phone-setup \
      --add-flags $out/share/gbos/phonehub/gb-phone-setup.sh
    makeWrapper ${python}/bin/python3 $out/bin/gbos-phone-pair \
      --add-flags $out/share/gbos/phonehub/gb-phone-pair.py
    runHook postInstall
  '';

  preFixup = ''
    for w in gbos-python gbos-phone-setup gbos-phone-pair; do
      wrapProgram $out/bin/$w \
        "''${gappsWrapperArgs[@]}" \
        --prefix PATH : ${lib.makeBinPath runtimeTools} \
        --set GBOS_PYTHON ${python}/bin/python3
    done
  '';

  meta = {
    description = "GBOS Phone Hub host services (phone windows, notifications, files) without Android on the PC";
    homepage = "https://github.com/thewraith420/gbos-waydroid";
    license = lib.licenses.mit;
    platforms = [ "x86_64-linux" ];
    mainProgram = "gbos-python";
  };
}
