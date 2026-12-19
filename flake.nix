{
  description = "GBOS Experience Stack for Linux: Nix/NixOS support";

  inputs.nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Everything the installer's `check` looks for, by nixpkgs attribute. Kept in one place so the dev shell and the
      # packaged services (nix/package.nix) cannot drift apart.
      hostTools =
        pkgs: with pkgs; [
          # build/prepare (installer/gbos-install.py: HOST_TOOLS)
          erofs-utils
          unzip
          patchelf
          e2fsprogs
          gnumake
          gcc
          glibc.static # native/unlock-signin is linked -static
          jdk21_headless # R8 8.5.35 reads class files up to Java 21; gbcast_app/build.sh also clamps --release to 21
          zstd
          xz
          curl
          openssl
          # phone link
          android-tools # adb
          libnotify # notify-send
          zenity
          networkmanager # nmcli, for the trusted-networks firewall
          glib # gio
          gvfs # WebDAV mount of the phone's files (gio mount dav://)
        ];

      guiLibs =
        pkgs: with pkgs; [
          gtk4
          libadwaita
          gdk-pixbuf
          glib
          gst_all_1.gstreamer
          gst_all_1.gst-plugins-base
          gst_all_1.gst-plugins-bad # h264parse
          gst_all_1.gst-plugins-rs # gtk4paintablesink
          gst_all_1.gst-libav # avdec_h264
        ];

      python = pkgs: pkgs.python3.withPackages (ps: [
        ps.pygobject3
        ps.pycairo
        ps.qrcode
        ps.websockets
        ps.capstone # installer/vnni_compat.py (CPUs with AVX512_VNNI but no AVX-VNNI)
        ps.pyelftools
      ]);
    in
    {
      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          name = "gbos";
          nativeBuildInputs = [
            pkgs.gobject-introspection
            pkgs.pkg-config
          ];
          buildInputs = (hostTools pkgs) ++ (guiLibs pkgs) ++ [ (python pkgs) ];
          shellHook = ''
            export PATH="${python pkgs}/bin:$PATH"
            # GI_TYPELIB_PATH / GST_PLUGIN_SYSTEM_PATH_1_0 come from the setup hooks above. GIO needs gvfs' modules for dav://.
            export GIO_EXTRA_MODULES="${pkgs.gvfs}/lib/gio/modules''${GIO_EXTRA_MODULES:+:$GIO_EXTRA_MODULES}"
            export XDG_DATA_DIRS="${pkgs.gvfs}/share:${pkgs.gtk4}/share/gsettings-schemas/${pkgs.gtk4.name}:${pkgs.libadwaita}/share/gsettings-schemas/${pkgs.libadwaita.name}''${XDG_DATA_DIRS:+:$XDG_DATA_DIRS}"
            echo "gbos dev shell: python3 installer/gbos-install.py check --gnome"
          '';
        };
      });

      packages = forAllSystems (pkgs: rec {
        gbos-phonehub = pkgs.callPackage ./nix/package.nix { };
        default = gbos-phonehub;
      });

      nixosModules.default = import ./nix/module.nix { inherit self; };
      nixosModules.kernel = import ./nix/kernel-module.nix { inherit self; };
      # Needs the kernel it is built for: pkgs.callPackage ./nix/netfilter-legacy.nix { kernel = config.boot.kernelPackages.kernel; } (and ./nix/secctx.nix)
      lib.netfilterLegacy = pkgs: kernel: pkgs.callPackage ./nix/netfilter-legacy.nix { inherit kernel; };
      lib.secctx = pkgs: kernel: pkgs.callPackage ./nix/secctx.nix { inherit kernel; };

      # Evaluates the NixOS module in a minimal system and dumps what it generates (nothing is built or booted).
      checks = forAllSystems (pkgs: {
        module-eval =
          let
            sys = nixpkgs.lib.nixosSystem {
              inherit (pkgs.stdenv.hostPlatform) system;
              modules = [
                self.nixosModules.default
                {
                  boot.loader.grub.enable = false;
                  fileSystems."/" = {
                    device = "none";
                    fsType = "tmpfs";
                  };
                  system.stateVersion = "26.05";
                  services.gbos = {
                    enable = true;
                    firewall.interfaces = [ "wlan0" ];
                  };
                }
              ];
            };
            c = sys.config;
          in
          pkgs.writeText "gbos-module-eval.json" (
            builtins.toJSON {
              units = builtins.mapAttrs (_: u: u.text) (
                nixpkgs.lib.filterAttrs (n: _: nixpkgs.lib.hasPrefix "gb-" n) c.systemd.user.units
              );
              wantedBy = builtins.mapAttrs (_: u: u.wantedBy) (
                nixpkgs.lib.filterAttrs (n: _: nixpkgs.lib.hasPrefix "gb-" n) c.systemd.user.units
              );
              firewall = c.networking.firewall.interfaces.wlan0;
            }
          );
      });

      formatter = forAllSystems (pkgs: pkgs.nixfmt-rfc-style);
    };
}
