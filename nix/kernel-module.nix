# NixOS module: the kernel support GBOS needs on a kernel nixpkgs builds without it. One switch, two out-of-tree packages built against the
# running kernel's own build tree:
#   * the legacy iptables tables (x_tables, ip_tables, iptable_*, ip6_tables, ip6table_*): Android's netd uses the legacy API
#   * gbos_secctx_generic: answers binder's secid-0 security-context lookup when no LSM provides one (keystore2 dies otherwise)
#
#   imports = [ inputs.gbos.nixosModules.kernel ];   services.gbos.kernelSupport.enable = true;
#
# A reboot is needed the first time (x_tables is already loaded in the running kernel).
{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.gbos.kernelSupport;
  kernel = config.boot.kernelPackages.kernel;
in
{
  options.services.gbos.kernelSupport = {
    enable = lib.mkEnableOption "the kernel modules GBOS (the Googlebook image in Waydroid) needs: legacy iptables tables and the binder security-context helper";
    secctx = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Load gbos_secctx_generic. Turn off when SELinux or AppArmor is the active LSM and already answers binder's lookups; it would
        otherwise only answer the lookup (secid 0) that can never succeed, but there is no reason to carry it.
      '';
    };
    vexemu = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Load gbos_vexemu: emulates GFNI/VAES/VPCLMULQDQ/AVX-VNNI/AVX-IFMA/SHA-NI in the kernel when a program executes one the CPU lacks. It is the
        run-time fallback for native libraries that live inside signed APKs, which the image-build patcher (installer/vnni_compat.py) cannot
        change without breaking the app's signature. Costs about 0.2-0.7 microseconds per trapped instruction on a Zen 4 (measured), and nothing
        unless a program actually executes one. The module is unsigned and taints the kernel.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    boot.extraModulePackages = [
      (pkgs.callPackage ./netfilter-legacy.nix { inherit kernel; })
    ]
    ++ lib.optional cfg.secctx (pkgs.callPackage ./secctx.nix { inherit kernel; })
    ++ lib.optional cfg.vexemu (pkgs.callPackage ./vexemu.nix { inherit kernel; });

    boot.kernelModules = [
      "ip_tables"
      "iptable_filter"
      "iptable_nat"
      "iptable_mangle"
      "iptable_raw"
      "ip6_tables"
      "ip6table_filter"
      "ip6table_nat"
      "ip6table_mangle"
      "ip6table_raw"
    ]
    ++ lib.optional cfg.secctx "gbos_secctx_generic"
    ++ lib.optional cfg.vexemu "gbos_vexemu";
  };
}
