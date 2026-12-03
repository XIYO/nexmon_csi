# csi_motion: real-time motion detection and subcarrier visualization

`csi_motion.py` reads the CSI packets that the nexmon_csi firmware sends to
UDP port 5500. It reads them live from a network interface, or from a pcap file
or stream. It detects motion from how much the CSI amplitude varies, and serves
a web dashboard or prints one status line per second. It uses the Python 3
standard library only. Nothing needs to be installed, on the Raspberry Pi or
anywhere else.

It decodes the int16 CSI format of the bcm43455c0 (Raspberry Pi 3B+/4/5) and
the bcm4339. It was tested on a Raspberry Pi 4 with kernel 6.18 (see
[../rpi-6.18](../rpi-6.18)).

![dashboard](dashboard.png)

## Usage

Start the CSI extraction first (`makecsiparams` + `nexutil -s500 ...`, or
[../rpi-6.18/csi-start.sh](../rpi-6.18/csi-start.sh)). Then, on the Raspberry Pi:

```bash
sudo ./csi_motion.py --iface wlan0                  # dashboard on 127.0.0.1:8550
sudo ./csi_motion.py --iface wlan0 --text --http 0  # status lines only
```

The dashboard listens on `127.0.0.1` only. To watch it from another machine,
run the tool through an SSH tunnel and open http://localhost:8550/. One
command starts both, and Ctrl-C stops both:

```bash
ssh -t -L 8550:127.0.0.1:8550 pi 'sudo nexmon_csi/utils/csi_motion/csi_motion.py --iface wlan0'
```

Offline, or on another machine:

```bash
./csi_motion.py --pcap capture.pcap              # replay at the recorded speed (--speed 0: as fast as possible)
ssh pi "sudo tcpdump -i wlan0 -U -s0 -w - udp dst port 5500" | ./csi_motion.py --pcap -
sudo ./csi_motion.py --iface wlan0 --record csi.pcap   # analyze and keep the packets
```

`--iface` needs root, or CAP_NET_RAW, for its packet socket. Use the
interface that receives the CSI packets (`wlan0` with nexmon_csi), not the
monitor interface.

## Dashboard

- **Tiles:** motion state, score ratio, CSI frames per second, and RSSI of the analyzed stream.
- **Motion score, last 60 seconds:** the ratio to the still baseline, with the threshold and the periods with motion.
- **Subcarrier amplitude:** the latest frame and a 10 s mean, in dB relative to the mean amplitude of the frame.
- **Subcarrier phase:** the latest frame, after removing the linear part (timing offset and common phase).
- **Amplitude deviation over time:** a heatmap. Each row is one frame, newest at the top, showing the amplitude minus the 10 s mean, from −3 dB (blue) to +3 dB (red).
- **Motion events and streams:** two tables.

Every chart has a tooltip that follows the pointer or the arrow keys. The
charts also have table views. The page follows the system light or dark
setting. The browser loads nothing from other hosts.

The server publishes Server-Sent Events on `/events`, so other clients can
use the data too:

- `meta` describes the analyzed stream.
- `stats` comes once per second.
- `frame` comes once per analyzed frame, at most `--ui-rate` per second, and only while a client is connected.

## What is analyzed

**Packet format.** Each UDP payload is an 18-byte header followed by `nfft`
complex values, each an int16 real part and an int16 imaginary part, little
endian. The header holds:

- magic 0x1111 (u16)
- RSSI (i8)
- frame control byte (u8)
- source MAC (6 bytes)
- sequence number (u16; the sequence is the value >> 4)
- core and spatial stream (u16; core = value & 7, stream = (value >> 3) & 7)
- chanspec (u16)
- chip (u16; 101 = bcm43455c0)

`nfft` is 64, 128 or 256 for 20, 40 or 80 MHz channels. The tool reads the
payload up to the UDP length, because some frames carry 4 extra bytes.

**Firmware quirks** of the bcm43455c0 (firmware 7.45.189) that the tool works around:

- **PHY status in the buffer.** The first three complex values of each buffer
  hold six 16-bit words of PHY receive status instead of CSI. On 20 MHz
  chanspecs these are values 28 to 30. The tool skips them.
- **Value order and constant bins.** The values are in FFT order: value 0 is DC,
  and the negative subcarriers come in the upper half. The DC and guard bins
  hold constants.
- **Legacy frames in wide channels.** In an 80 MHz channel, legacy (non-HT)
  frames such as beacons occupy only the primary 20 MHz, for example
  subcarriers −122 to −70 for 36/80 with DC at −96. VHT80 frames occupy ±2 to
  ±122.

**Stream classes.** Frames are grouped by transmitter, core, spatial stream,
FFT size and occupied band. The band is found from the energy per 20 MHz
sub-band. Example classes are "20 MHz @ ch36" and "80 MHz (36/80)". One class
is analyzed at a time: by default the most frequent class of the last 10
seconds, or the one chosen with `--class`.

**Motion detector:**

1. `x` is the amplitude per subcarrier divided by the mean amplitude of the
   frame, which cancels gain control steps.
2. One-off frames are skipped. This costs one frame of delay. A one-off frame
   differs from both of its neighbours by more than 4 times the typical
   frame-to-frame change, while the two neighbours agree with each other (3
   times closer). In our captures these were mostly the access point's non-QoS
   data frames (frame control 0x08), which are probably sent with a different
   antenna or rate setting. Left in, a single such frame raises the variance
   for a whole window and causes a false motion event.
3. `score` is the mean, over the subcarriers, of the standard deviation of
   `x` over the last `--window` seconds.
4. `baseline` is the median score of the first `--calib` seconds; keep still
   during them. After that it is the 20th percentile of the scores of the last
   `--base-window` seconds. So it follows slow changes of the room, and long
   periods of motion do not raise it.
5. `ratio` is score / baseline. Motion is reported when the ratio has stayed
   above `--threshold` for `--min-duration` seconds. It ends when the ratio
   has been below 0.75 x threshold for more than 1 s.

**What to expect.** In a home with one access point at about 35 CSI frames per
second, the ratio hovered between 1 and 2 in quiet periods, and peaked between
3 and 13 during motion events.

- For fewer false events, raise `--threshold` (e.g. 3) or `--min-duration`
  (e.g. 1). The detector then also ignores brief movements.
- More frames give a steadier score. The frames come from the transmitter's own
  traffic: beacons at about 10 per second, plus the frames it sends to its
  clients.
- Detection works best when people move near the line between the transmitter
  and the Raspberry Pi.

**Load.** On a Raspberry Pi 4 at about 35 frames per second, with a dashboard
connected, the tool uses about 5% of one core and 21 MB of memory.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--iface IF` / `--pcap FILE` | | live interface, or pcap file (`-` = stdin) |
| `--csi-port` | 5500 | CSI UDP port |
| `--speed` | 1 | pcap replay speed, 0 = as fast as possible |
| `--http` | 8550 | dashboard port, 0 = off |
| `--bind` | 127.0.0.1 | dashboard address |
| `--text` | off | one status line per second |
| `--class` | auto | stream class, e.g. `'20 MHz @ ch36'` |
| `--mac`, `--fc` | all | only these transmitters / frame control bytes (comma separated) |
| `--core`, `--ss` | 0, 0 | receive core and spatial stream |
| `--window` | 1.0 | moving variance window, seconds |
| `--threshold` | 2.0 | ratio for motion |
| `--min-duration` | 0.5 | seconds above the threshold before motion is reported |
| `--calib` | 10 | initial calibration, seconds |
| `--base-window` | 120 | baseline window, seconds |
| `--ui-rate` | 20 | frames per second sent to the dashboard |
| `--record FILE` | | also write the CSI packets to a pcap file |
