# Nexmon CSI on a Raspberry Pi 4 with kernel 6.18

This is a test setup for the bcm43455c0, with the nexmon brcmfmac driver for
6.18 (`patches/driver/brcmfmac_6.18.y-nexmon`, not yet in seemoo-lab/nexmon:
use the `feat/kernel-6.18` branch of https://github.com/XIYO/nexmon) and the
nexmon_csi firmware 7.45.189. It was tested on a Raspberry Pi 4 Model B with
Debian 13 and kernel `6.18.60+rpt-rpi-v8`.

Nothing is installed permanently: `/lib/modules` and `/lib/firmware` are
not touched. The scripts load the modules with `insmod` from a test
directory, and point `firmware_class.path` at a directory with the patched
firmware. They also add `install` rules for the vendor modules in
`/run/modprobe.d`, which is tmpfs. A reboot, or `restore.sh`, brings back
the stock driver and firmware.

## Files

| File | Where it runs | What it does |
|---|---|---|
| `Dockerfile`, `build-fw.sh` | any host with Docker | build the CSI firmware in an i386 Debian container (the ARM toolchain in nexmon/buildtools is an x86 binary; the b43 tools need Python 2) |
| `load.sh [FW_DIR]` | Pi | replace the loaded brcmfmac with the test build, optionally with firmware from `FW_DIR` |
| `csi-start.sh <makecsiparams options>` | Pi | `load.sh` with the CSI firmware, take `wlan0` away from NetworkManager, configure the CSI extractor, create `mon0` |
| `restore.sh` | Pi | stock driver and firmware back, `wlan0` managed again |

The Pi scripts expect this layout. Set `NEXMON_TEST` to use another directory,
or `NEXUTIL` and `MAKECSIPARAMS` to use other binaries.

```
~/nexmon-test/
  load.sh restore.sh csi-start.sh
  mod/brcmfmac.ko mod/brcmfmac-cyw.ko mod/brcmfmac-wcc.ko mod/brcmfmac-bca.ko
  fw-csi/brcm/brcmfmac43455-sdio.bin
  fw-csi/brcm/brcmfmac43455-sdio.raspberrypi,4-model-b.bin
  bin/nexutil bin/makecsiparams
```

## 1. Firmware (Docker, any host)

The commands in steps 1 to 3 run in a directory with clones of nexmon and
nexmon_csi side by side (`nexmon/`, `nexmon_csi/`).

The build writes into the tree, so it runs on a scratch copy of nexmon that
contains this repository at `patches/bcm43455c0/7_45_189/nexmon_csi`.
`build-fw.sh` creates `DISABLE_STATISTICS` in that copy. Without it, nexmon's
`statistics.mk` reports build details to nexmon.org whenever wget or curl is
installed.

```bash
rsync -a --exclude .git nexmon/ /tmp/nx/
rsync -a --exclude .git nexmon_csi/ /tmp/nx/patches/bcm43455c0/7_45_189/nexmon_csi/
docker build --platform linux/386 -t nexmon-build-i386 nexmon_csi/utils/rpi-6.18
docker run --rm --platform linux/386 -v /tmp/nx:/work/nexmon \
  -e GIT_VERSION=$(git -C nexmon_csi rev-parse --short HEAD) nexmon-build-i386 \
  bash /work/nexmon/patches/bcm43455c0/7_45_189/nexmon_csi/utils/rpi-6.18/build-fw.sh
```

The result is `/tmp/nx/patches/bcm43455c0/7_45_189/nexmon_csi/brcmfmac43455-sdio.bin`.
On Apple silicon, the container runs under emulation.

## 2. Driver and tools (on the Pi)

```bash
sudo apt install linux-headers-$(uname -r) build-essential
T=~/nexmon-test; mkdir -p $T/mod $T/bin $T/fw-csi/brcm
(cd nexmon/patches/driver/brcmfmac_6.18.y-nexmon &&
 make -C /lib/modules/$(uname -r)/build M=$PWD -j4 modules &&
 cp brcmfmac.ko cyw/brcmfmac-cyw.ko wcc/brcmfmac-wcc.ko bca/brcmfmac-bca.ko $T/mod/)
(cd nexmon/utilities/nexutil && make nexutil && cp nexutil $T/bin/)
(cd nexmon_csi/utils/makecsiparams && make && cp makecsiparams $T/bin/)
cp nexmon_csi/utils/rpi-6.18/{load,restore,csi-start}.sh $T/
# firmware from step 1: the driver asks for the board-specific name first
cp brcmfmac43455-sdio.bin $T/fw-csi/brcm/brcmfmac43455-sdio.bin
cp brcmfmac43455-sdio.bin "$T/fw-csi/brcm/brcmfmac43455-sdio.raspberrypi,4-model-b.bin"
```

Build `nexutil` without `USE_VENDOR_CMD`. The nexmon driver passes the
nexmon ioctls over netlink, and that needs root.

## 3. Collect CSI

Look up the BSSID, channel and width of the access point while `wlan0` is
still connected: `iw dev wlan0 link` shows the BSSID, and `iw dev wlan0 info`
shows "channel 36 (5180 MHz), width: 80 MHz", which is `-c 36/80`. Then:

```bash
~/nexmon-test/csi-start.sh -c 36/80 -C 1 -N 1 -m <AP BSSID>
sudo tcpdump -i wlan0 -c 5 udp dst port 5500     # CSI packets arrive on wlan0
sudo nexmon_csi/utils/csi_motion/csi_motion.py --iface wlan0   # see ../csi_motion
~/nexmon-test/restore.sh                         # or reboot
```

`csi-start.sh` changes only `wlan0` and `mon0`. It runs
`nmcli dev set wlan0 managed no`, so NetworkManager stays away while the
firmware runs in CSI mode. Other interfaces are not touched.

## Notes

- **Wi-Fi is down while CSI runs.** In CSI mode, `wlan0` is not associated
  with the access point. The Pi needs another connection, such as Ethernet.
- **Clearing `firmware_class.path`.** Writing an empty string to
  `/sys/module/firmware_class/parameters/path` changes nothing: tee writes
  zero bytes, and the old path stays. The scripts write a NUL byte instead,
  and `restore.sh` warns if the path is still set.
- **Expected rate.** With `-m <BSSID>` on 36/80, the firmware sent about 35 to
  40 CSI packets per second, with no drops in a 3 minute capture. Most were
  legacy frames in the primary 20 MHz (see ../csi_motion for the packet format
  and its quirks).
