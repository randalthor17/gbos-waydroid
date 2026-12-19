# The legacy iptables tables Android's netd needs, as out-of-tree modules for a kernel that was built without them
# (nixpkgs' kernels leave IP_NF_IPTABLES_LEGACY and friends off). Same approach and module list as kernel/gbos-netfilter-legacy.py:
# `x_tables` has a switch, NETFILTER_XTABLES_LEGACY, that compiles in a few more exported functions. It changes no struct and no
# existing export, so a rebuilt x_tables.ko is a strict superset of the one in the kernel. It is rebuilt together with ip_tables,
# ip6_tables and the eight iptable_* / ip6table_* modules, with that switch defined, against the kernel's own build tree.
#
# The build fails unless every export x_tables already has keeps its CRC. Modules go to updates/gbos-netfilter/, which depmod
# prefers over kernel/, so `modprobe x_tables` loads this one. A reboot is needed (x_tables is in use).
{
  lib,
  stdenv,
  kmod,
  kernel,
}:

let
  mods = [
    "net/netfilter/x_tables"
    "net/ipv4/netfilter/ip_tables"
    "net/ipv4/netfilter/iptable_filter"
    "net/ipv4/netfilter/iptable_nat"
    "net/ipv4/netfilter/iptable_mangle"
    "net/ipv4/netfilter/iptable_raw"
    "net/ipv6/netfilter/ip6_tables"
    "net/ipv6/netfilter/ip6table_filter"
    "net/ipv6/netfilter/ip6table_nat"
    "net/ipv6/netfilter/ip6table_mangle"
    "net/ipv6/netfilter/ip6table_raw"
  ];
  extraFiles = [ "net/netfilter/xt_repldata.h" ]; # included by relative path from ip_tables.c / ip6_tables.c
  kdir = "${kernel.dev}/lib/modules/${kernel.modDirVersion}/build";
in
stdenv.mkDerivation {
  pname = "gbos-netfilter-legacy";
  version = kernel.version;

  # No `src` attribute: it would be exported as an environment variable named `src`, which Kbuild uses internally and misreads.
  dontUnpack = true;
  __structuredAttrs = true; # makeFlags must be a bash array: "${makeFlags[@]}" below

  nativeBuildInputs = kernel.moduleBuildDependencies ++ [ kmod ];
  hardeningDisable = [
    "pic"
    "format"
  ];
  makeFlags = kernel.commonMakeFlags ++ [
    "KBUILD_OUTPUT=${kdir}"
    "DEPMOD=true"
    "INSTALL_MOD_STRIP=1"
  ];

  buildPhase = ''
    runHook preBuild
    mkdir work && cd work
    # only the sources of these modules: the full tarball would unpack to over a gigabyte
    tar -xf ${kernel.src} --strip-components=1 --wildcards \
      ${lib.concatMapStringsSep " " (m: "'*/${m}.c'") mods} \
      ${lib.concatMapStringsSep " " (f: "'*/${f}'") extraFiles}
    cat > Makefile <<'MK'
    # The directory layout mirrors the kernel tree: some sources include siblings by relative path.
    obj-m += ${lib.concatMapStringsSep " " (m: "${m}.o") mods}
    ccflags-y += -DCONFIG_NETFILTER_XTABLES_LEGACY=1
    MK
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" -j$NIX_BUILD_CORES modules
    runHook postBuild
  '';

  # Refuse to produce a module set that could disagree with the running kernel's x_tables.
  checkPhase = ''
    runHook preCheck
    old=$(mktemp); new=$(mktemp)
    awk -F'\t' '$3=="net/netfilter/x_tables"{print $2, $1}' ${kdir}/Module.symvers | sort > $old
    awk -F'\t' '$3=="net/netfilter/x_tables"{print $2, $1}' Module.symvers | sort > $new
    echo "x_tables exports: $(wc -l < $old) in the kernel, $(wc -l < $new) after the rebuild"
    changed=$(join $old $new | awk '$2!=$3{print $1}')
    if [ -n "$changed" ]; then echo "export checksums changed: $changed"; exit 1; fi
    # every kernel export must still be there
    missing=$(join -v1 $old $new | awk '{print $1}')
    if [ -n "$missing" ]; then echo "exports lost: $missing"; exit 1; fi
    for m in ${lib.concatMapStringsSep " " (m: "${m}.ko") mods}; do
      vm=$(modinfo -F vermagic $m | cut -d' ' -f1)
      [ "$vm" = "${kernel.modDirVersion}" ] || { echo "$m: vermagic $vm, kernel is ${kernel.modDirVersion}"; exit 1; }
    done
    runHook postCheck
  '';
  doCheck = true;

  # modules_install (not a plain `install`): it also writes the .ko.cer certificate files the NixOS module aggregator expects.
  installPhase = ''
    runHook preInstall
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" INSTALL_MOD_PATH=$out INSTALL_MOD_DIR=updates/gbos-netfilter modules_install
    runHook postInstall
  '';

  meta = {
    description = "Legacy iptables tables for kernels built without them (needed by Android's netd, e.g. in Waydroid)";
    license = lib.licenses.gpl2Only;
    platforms = lib.platforms.linux;
  };
}
