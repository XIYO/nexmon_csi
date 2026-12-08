#!/bin/bash
# Non-persistent swap of the stock brcmfmac for the nexmon test build.
# Usage: load.sh [FW_DIR]
#   NEXMON_TEST: test directory (default ~/nexmon-test) with mod/brcmfmac.ko,
#                mod/brcmfmac-{cyw,wcc,bca}.ko from brcmfmac_6.18.y-nexmon
#   FW_DIR: directory searched first for firmware (firmware_class.path),
#           containing brcm/brcmfmac43455-sdio*.bin etc. Empty = stock firmware.
# Everything set here is volatile: /run/modprobe.d is tmpfs and
# firmware_class.path resets on reboot; /lib/modules and /lib/firmware are
# never touched. Undo with restore.sh (or reboot).
set -u
T=${NEXMON_TEST:-$HOME/nexmon-test}
MOD=$T/mod
FW_DIR=${1:-}
log() { echo "[load] $*"; echo "nexmon-test: $*" | sudo tee /dev/kmsg >/dev/null; }

for m in brcmfmac.ko brcmfmac-cyw.ko brcmfmac-wcc.ko brcmfmac-bca.ko; do
  [ -f "$MOD/$m" ] || { echo "missing $MOD/$m" >&2; exit 1; }
done

log "start (fw_dir=${FW_DIR:-stock})"
sudo mkdir -p /run/modprobe.d
sudo tee /run/modprobe.d/nexmon-test.conf >/dev/null <<EOF
# nexmon test (volatile): vendor modules requested by brcmfmac come from $MOD
install brcmfmac_cyw /usr/sbin/insmod $MOD/brcmfmac-cyw.ko
install brcmfmac_wcc /usr/sbin/insmod $MOD/brcmfmac-wcc.ko
install brcmfmac_bca /usr/sbin/insmod $MOD/brcmfmac-bca.ko
EOF

if [ -n "$FW_DIR" ]; then
  echo -n "$FW_DIR" | sudo tee /sys/module/firmware_class/parameters/path >/dev/null
else
  # an empty write never reaches sysfs; a NUL byte clears a stale path
  printf '\0' | sudo tee /sys/module/firmware_class/parameters/path >/dev/null
fi
echo "firmware_class.path='$(cat /sys/module/firmware_class/parameters/path)'"

for m in brcmfmac_cyw brcmfmac_wcc brcmfmac_bca; do
  grep -q "^$m " /proc/modules && sudo rmmod $m
done
grep -q '^brcmfmac ' /proc/modules && sudo rmmod brcmfmac
sleep 1
log "insmod $MOD/brcmfmac.ko"
sudo insmod "$MOD/brcmfmac.ko" || { log "insmod failed"; exit 1; }
for _ in $(seq 1 20); do
  ip link show wlan0 >/dev/null 2>&1 && break
  sleep 0.5
done
sleep 2
log "loaded"
echo "--- lsmod"; grep -E '^brcm|^cfg80211' /proc/modules
echo "--- taint/srcversion"; cat /sys/module/brcmfmac/taint /sys/module/brcmfmac/srcversion
echo "--- links"; ip -br link | grep -v -E '^(eth0|lo) '
echo "--- dmesg"; sudo dmesg | sed -n '/nexmon-test: start/,$p' | tail -40
