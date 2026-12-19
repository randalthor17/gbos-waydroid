#!/usr/bin/env bash
# Build gb-touch.jar (a jar holding classes.dex) for `app_process`, with the same local toolchain as gbcast_app.
set -e
cd "$(dirname "$0")"
# R8/D8 8.5.35 reads class files up to Java 21; a newer JDK (25 on current Ubuntu) would otherwise emit a version it rejects.
REL=$(javac -version 2>&1 | awk '{split($2,v,"."); print (v[1]>21 ? 21 : v[1])}')
CP="${CP:-../storprobe/android-all-16-robolectric-13921718.jar}"
R8="${R8:-../storprobe/r8-8.5.35.jar}"
rm -rf build && mkdir -p build/classes build/dex
javac --release $REL -nowarn -cp "$CP" -d build/classes $(find src -name "*.java") 2>&1 | grep -v "^Note:" || true
java -cp "$R8" com.android.tools.r8.D8 --min-api 34 --lib "$CP" --output build/dex $(find build/classes -name "*.class")
# assets/lock_prompt/*.png: images the helper draws (see art/make_lock_prompt.py), read back via getResourceAsStream.
# In the repository they are two levels up; in a work folder made by gbos-install.py prepare, one.
ART=../../assets/lock_prompt
[ -d ../assets/lock_prompt ] && ART=../assets/lock_prompt
python3 -c "import sys,zipfile,glob,os
art=sorted(glob.glob(sys.argv[1]+'/*.png'))
if not art: sys.exit('no lock prompt images in '+sys.argv[1])
z=zipfile.ZipFile('build/gb-touch.jar','w',zipfile.ZIP_DEFLATED);z.write('build/dex/classes.dex','classes.dex')
[z.write(f,os.path.basename(f)) for f in art];z.close()" "$ART"
ls -la build/gb-touch.jar
