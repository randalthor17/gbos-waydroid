# gbos_vexemu: emulate GFNI / VAES / VPCLMULQDQ / AVX-VNNI / AVX-IFMA / SHA-NI on #UD, as an out-of-tree module for the running kernel
# (kernel/vexemu/gbos_vexemu.c, kernel/README.md). It is the run-time FALLBACK for code the static patcher cannot reach, for example native libraries that live
# inside signed APKs: they are not modified, and a trapped instruction costs microseconds instead of crashing the app with SIGILL.
#
# The arithmetic is not in this repository: it is taken from a pinned third-party GPL-2.0 patch, fetched with a fixed hash, and cut out by
# the same function the project's own builder uses (kernel/gbos-vexemu.py extract_math), which re-checks the patch hash and the hash of the extracted text.
{
  lib,
  stdenv,
  fetchurl,
  python3,
  kernel,
}:
let
  kdir = "${kernel.dev}/lib/modules/${kernel.modDirVersion}/build";
  patch = fetchurl {
    url = "https://raw.githubusercontent.com/alesimula/project-churro/5ab6a61282623971dbf92e81f3687d3eb15d1a2a/kmod/patches/vex-emulate.patch";
    sha256 = "d8decdcffc7a87aea0386ec3ca8476e607f5a26f0ef127e4f051f65ab84e8e0f";
  };
in
stdenv.mkDerivation {
  pname = "gbos-vexemu";
  version = kernel.version;
  dontUnpack = true;
  __structuredAttrs = true;
  nativeBuildInputs = kernel.moduleBuildDependencies ++ [ python3 ];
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
    cp ${../kernel/vexemu/gbos_vexemu.c} gbos_vexemu.c
    python3 - ${../kernel/gbos-vexemu.py} ${patch} <<'PY'
    import importlib.util, sys
    spec = importlib.util.spec_from_file_location("gbos_vexemu_builder", sys.argv[1])
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    open("churro_math.inc", "w").write(m.extract_math(open(sys.argv[2], "rb").read()))
    PY
    echo 'obj-m += gbos_vexemu.o' > Makefile
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" -j$NIX_BUILD_CORES modules
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    make -C ${kdir} M=$PWD "''${makeFlags[@]}" INSTALL_MOD_PATH=$out INSTALL_MOD_DIR=extra modules_install
    runHook postInstall
  '';
  meta = {
    description = "Emulates GFNI/VAES/VPCLMULQDQ/AVX-VNNI/AVX-IFMA/SHA-NI on #UD (fallback for code the static VNNI patcher cannot reach)";
    license = lib.licenses.gpl2Only;
    platforms = [ "x86_64-linux" ];
  };
}
