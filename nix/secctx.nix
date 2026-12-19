# gbos_secctx_generic: binder security contexts on a kernel with no active LSM that provides one (see kernel/secctx/gbos_secctx_generic.c).
{
  lib,
  stdenv,
  kernel,
}:
let
  kdir = "${kernel.dev}/lib/modules/${kernel.modDirVersion}/build";
in
stdenv.mkDerivation {
  pname = "gbos-secctx-generic";
  version = kernel.version;
  dontUnpack = true;
  __structuredAttrs = true;
  nativeBuildInputs = kernel.moduleBuildDependencies;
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
    cp ${../kernel/secctx/gbos_secctx_generic.c} gbos_secctx_generic.c
    echo 'obj-m += gbos_secctx_generic.o' > Makefile
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" -j$NIX_BUILD_CORES modules
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" INSTALL_MOD_PATH=$out INSTALL_MOD_DIR=extra modules_install
    runHook postInstall
  '';
  meta = {
    description = "Answers binder's secid-0 security-context lookups when no LSM provides one (Android keystore2 in Waydroid)";
    license = lib.licenses.gpl2Only;
    platforms = lib.platforms.linux;
  };
}
