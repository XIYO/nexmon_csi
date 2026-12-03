#!/bin/bash
# Put the stock brcmfmac and firmware back (same as a reboot would).
set -u
log() { echo "[restore] $*"; echo "nexmon-test: $*" | sudo tee /dev/kmsg >/dev/null; }
log "start"
for i in $(ip -br link | awk '/^mon[0-9]/ {print $1}'); do sudo /usr/sbin/iw dev "$i" del 2>/dev/null; done
for m in brcmfmac_cyw brcmfmac_wcc brcmfmac_bca; do
  grep -q "^$m " /proc/modules && sudo rmmod $m
done
grep -q '^brcmfmac ' /proc/modules && sudo rmmod brcmfmac
# An empty write never reaches sysfs (tee writes nothing); a NUL byte clears it.
printf '\0' | sudo tee /sys/module/firmware_class/parameters/path >/dev/null
FWP=$(tr -d '\n' < /sys/module/firmware_class/parameters/path)
[ -n "$FWP" ] && log "WARNING: firmware_class.path still set: $FWP"
sudo rm -f /run/modprobe.d/nexmon-test.conf
sudo modprobe brcmfmac
for i in $(seq 1 20); do
  ip link show wlan0 >/dev/null 2>&1 && break
  sleep 0.5
done
sleep 2
sudo nmcli dev set wlan0 managed yes 2>/dev/null
log "done"
echo "--- lsmod"; grep -E '^brcm' /proc/modules
echo "--- srcversion"; cat /sys/module/brcmfmac/srcversion; cat /sys/module/brcmfmac/taint
echo "--- firmware_class.path='$(tr -d '\n' < /sys/module/firmware_class/parameters/path)'"
echo "--- dmesg"; sudo dmesg | sed -n '/nexmon-test: start/,$p' | tail -15
