#!/bin/bash
# Build the nexmon_csi firmware for the bcm43455c0 (7.45.189) inside the i386
# container from the Dockerfile next to this script. Expects a scratch copy of
# the nexmon tree at /work/nexmon, with this repository at
# patches/bcm43455c0/7_45_189/nexmon_csi (the build writes into the tree).
# Output: patches/bcm43455c0/7_45_189/nexmon_csi/brcmfmac43455-sdio.bin
set -eu
cd /work/nexmon
export ARCH=arm SUBARCH=arm KERNEL=kernel7 HOSTUNAME=Linux PLATFORMUNAME=x86_64
export NEXMON_ROOT=/work/nexmon
export CC=$NEXMON_ROOT/buildtools/gcc-arm-none-eabi-5_4-2016q2-linux-x86/bin/arm-none-eabi-
export CCPLUGIN=$NEXMON_ROOT/buildtools/gcc-nexmon-plugin/nexmon.so
export ZLIBFLATE="zlib-flate -compress"
export Q=@ NEXMON_SETUP_ENV=1
# patches/common/statistics.mk sends build details (uname, paths, git remote) to
# nexmon.org whenever wget or curl is installed, unless this file exists
touch DISABLE_STATISTICS

make -C buildtools flash_patch_extractor
make -C buildtools/b43-v3/assembler
make -C buildtools/b43-v3/disassembler
make -C firmwares/bcm43455c0/7_45_189

cd patches/bcm43455c0/7_45_189/nexmon_csi
make -f Makefile.rpi clean-firmware >/dev/null 2>&1 || true
make -f Makefile.rpi GIT_VERSION="${GIT_VERSION:-local}" all
# the ucode patch is applied with "patch ... || true": check that every hunk applied
if grep -q -i -E 'FAILED|rejects|can.t find file' log/patch.log 2>/dev/null; then
  echo "ucode patch did not apply cleanly, see log/patch.log" >&2
  exit 1
fi
sha256sum brcmfmac43455-sdio.bin
