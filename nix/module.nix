# NixOS module: the Phone Hub host services as systemd user services.
#
#   inputs.gbos.url = "github:randalthor17/gbos-waydroid";
#   imports = [ inputs.gbos.nixosModules.default ];
#   services.gbos = { enable = true; firewall.interfaces = [ "wlp3s0" ]; };
#
# This replaces `host/install-host.sh integration` (which writes into /usr and ~/.local) for NixOS. The units are the
# repository's own templates (host/phonehub/units), so they cannot drift from the non-Nix install.
{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.gbos;

  # The integration-mode units (host/install-host.sh: USER_UNITS minus GBOS_ONLY_UNITS) and the target each is wanted by.
  units = {
    gb-audio = "default.target";
    gb-discover = "default.target";
    gb-link-daemon = "default.target";
    gb-phone-bridge = "graphical-session.target";
    gb-phone-files = "graphical-session.target";
  }
  // lib.optionalAttrs cfg.networkTrustPrompts { gb-network-trust = "graphical-session.target"; };

  env = {
    GB_INTEGRATION_ONLY = "1";
  }
  // lib.optionalAttrs (cfg.viewPorts != null) { GB_VIEW_PORTS = "${toString cfg.viewPorts.from}-${toString cfg.viewPorts.to}"; }
  // lib.optionalAttrs (cfg.touchJar != null) { GB_TOUCH_JAR = toString cfg.touchJar; }
  // cfg.extraEnvironment;

  envLines = lib.concatStrings (lib.mapAttrsToList (k: v: "Environment=${k}=${v}\n") env);

  render =
    name:
    builtins.replaceStrings
      [ "@PYTHON@" "@PHONEHUB@" "[Service]\n" ]
      [ "${cfg.package}/bin/gbos-python" "${cfg.package}/share/gbos/phonehub" "[Service]\n${envLines}" ]
      (builtins.readFile "${self}/host/phonehub/units/${name}.service");

  tcpPorts = [
    8091 # re-arm
    8093 # notifications
    8094 # app list
    8101 # phone audio
  ];
in
{
  options.services.gbos = {
    enable = lib.mkEnableOption "the GBOS phone link (phone windows, notifications, files) as user services";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "gbos-waydroid.packages.\${system}.default";
      description = "The gbos-phonehub package.";
    };

    touchJar = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = "/path/to/gb-touch.jar";
      description = ''
        The phone helper built by `gbos-install.py prepare --gnome` (signed with a key from your machine, so it cannot be
        packaged). Null: the services look in `~/.local/share/gbos/phonehub/touch/gb-touch.jar`.
      '';
    };

    viewPorts = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.submodule {
          options = {
            from = lib.mkOption { type = lib.types.port; };
            to = lib.mkOption { type = lib.types.port; };
          };
        }
      );
      default = {
        from = 8200;
        to = 8299;
      };
      description = ''
        The range each phone window's video listener binds in (one port per open window; the phone allows four).
        Confining it lets the firewall open exactly this range. Null: any free port (then the firewall cannot be opened
        precisely).
      '';
    };

    firewall.interfaces = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "wlp3s0" ];
      description = ''
        Interfaces on which the phone-link ports are opened: TCP 8091, 8093, 8094, 8101 and the `viewPorts` range, and
        UDP 8096 for discovery. Only open an interface on a network you trust; the link is TLS with pinned certificates
        (see host/README.md, "Trust model"). Empty: no port is opened and the phone cannot reach this PC. This
        replaces the trusted-networks watcher of the Debian install (`host/system/gb-firewall.sh`).
      '';
    };

    networkTrustPrompts = lib.mkEnableOption ''
      the "trust this network?" notification (gb-network-trust). It only maintains the list the Debian install's firewall
      reads, so it does nothing useful on NixOS'' // { default = false; };

    extraEnvironment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      example = {
        GB_PHONE_IP = "192.168.1.50";
      };
      description = "Extra environment for every service (see host/config/gbos.env.example).";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    systemd.user.units = lib.mapAttrs' (
      name: wantedBy:
      lib.nameValuePair "${name}.service" {
        text = render name;
        wantedBy = [ wantedBy ];
      }
    ) units;

    networking.firewall.interfaces = lib.genAttrs cfg.firewall.interfaces (_: {
      allowedTCPPorts = tcpPorts;
      allowedUDPPorts = [ 8096 ];
      allowedTCPPortRanges = lib.optional (cfg.viewPorts != null) {
        from = cfg.viewPorts.from;
        to = cfg.viewPorts.to;
      };
    });

    # The phone's files appear in a file manager through gio's dav:// backend (gvfs).
    services.gvfs.enable = lib.mkDefault true;
  };
}
