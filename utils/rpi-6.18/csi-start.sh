#!/bin/bash
# Volatile CSI test: nexmon brcmfmac + nexmon_csi firmware, then configure the
# extractor and create mon0. Undo with restore.sh (or reboot).
# Usage: csi-start.sh <makecsiparams options>, e.g. -c 36/80 -C 1 -N 1 -m <mac>
# Layout (NEXMON_TEST, default ~/nexmon-test): load.sh, restore.sh, mod/*.ko,
# fw-csi/brcm/brcmfmac43455-sdio*.bin, bin/nexutil, bin/makecsiparams
set -u
T=${NEXMON_TEST:-$HOME/nexmon-test}
N=${NEXUTIL:-$T/bin/nexutil}
MCP=${MAKECSIPARAMS:-$T/bin/makecsiparams}
IW="sudo /usr/sbin/iw"
log() { echo "[csi] $*"; echo "nexmon-test: csi: $*" | sudo tee /dev/kmsg >/dev/null; }

P=$("$MCP" "$@" 2>&1)
case "$P" in ""|*" "*) echo "makecsiparams failed: $P"; exit 1;; esac

bash "$T/load.sh" "$T/fw-csi" >/dev/null || { log "load failed"; exit 1; }
# keep NetworkManager off wlan0 (the device object is new after the reload)
sudo nmcli dev set wlan0 managed no
sudo ip link set wlan0 up
sleep 1
log "fw: $(sudo "$N" -V | head -1)"
log "params: $P ($*)"
sudo "$N" -Iwlan0 -s500 -b -l34 -v"$P" || log "WARNING: nexutil -s500 failed"
PHY=$(/usr/sbin/iw dev wlan0 info | awk '/wiphy/{print "phy"$2}')
$IW phy "$PHY" interface add mon0 type monitor && sudo ip link set mon0 up
sleep 0.5
log "$(sudo "$N" -k)"
echo "csi_collect (ioctl 501):"; sudo "$N" -g 501 -l 2
ip -br link show wlan0; ip -br link show mon0
