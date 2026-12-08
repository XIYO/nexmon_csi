#!/usr/bin/env python3
"""Real-time motion detection and subcarrier visualization for Nexmon CSI.

Reads the UDP/5500 CSI packets of the nexmon_csi firmware (int16 CSI format of
the bcm43455c0 and bcm4339) live from a network interface or from a pcap file
or stream, detects motion from the variation of the CSI amplitude and serves a
web dashboard (Server-Sent Events) and/or prints one status line per second.
Python 3 standard library only.

  sudo ./csi_motion.py --iface wlan0                 # dashboard on 127.0.0.1:8550
  sudo ./csi_motion.py --iface wlan0 --text --http 0 # status lines only
  ./csi_motion.py --pcap capture.pcap                # replay a capture
  ssh pi "sudo tcpdump -i wlan0 -U -s0 -w - udp dst port 5500" | ./csi_motion.py --pcap -
"""

import argparse
import array
import bisect
import collections
import json
import math
import os
import queue
import socket
import statistics
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CSI_MAGIC = 0x1111
CHIPS = {1: "bcm4339", 3: "bcm4358", 101: "bcm43455c0", 106: "bcm4366c0"}
INT16_CHIPS = {1, 101}          # chips sending int16 real/imaginary pairs
ETH_P_IP = 0x0800
LINKTYPE_ETHERNET, LINKTYPE_LINUX_SLL, LINKTYPE_LINUX_SLL2 = 1, 113, 276
HERE = os.path.dirname(os.path.abspath(__file__))


# --------------------------------------------------------------------------
# packet sources: yield (timestamp, linktype, frame)

def live_frames(iface, stop):
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_IP))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind((iface, 0))
    sock.settimeout(0.5)
    try:
        while not stop.is_set():
            try:
                data = sock.recv(65535)
            except socket.timeout:
                continue
            yield time.time(), LINKTYPE_ETHERNET, data
    finally:
        sock.close()


def _read_exact(f, n):
    buf = b""
    while len(buf) < n:
        chunk = f.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def pcap_frames(path, speed, stop):
    """pcap (not pcapng) from a file or '-' (stdin). Files are replayed at
    'speed' x real time (0 = as fast as possible); stdin is consumed live."""
    f = sys.stdin.buffer if path == "-" else open(path, "rb")
    hdr = _read_exact(f, 24)
    if hdr is None:
        return
    magic = hdr[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end = ">"
    else:
        raise SystemExit("%s: not a pcap file (pcapng is not supported, "
                         "use 'tcpdump -w' or 'editcap -F pcap')" % path)
    tdiv = 1e9 if magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d") else 1e6
    linktype = struct.unpack(end + "I", hdr[20:24])[0] & 0x0FFFFFFF
    pace = speed > 0 and path != "-"
    t0 = w0 = None
    while not stop.is_set():
        rec = _read_exact(f, 16)
        if rec is None:
            break
        sec, frac, incl, _orig = struct.unpack(end + "IIII", rec)
        data = _read_exact(f, incl)
        if data is None:
            break
        ts = sec + frac / tdiv
        if pace:
            if t0 is None:
                t0, w0 = ts, time.monotonic()
            delay = (ts - t0) / speed - (time.monotonic() - w0)
            if delay > 0 and stop.wait(delay):
                break
        yield ts, linktype, data


class PcapWriter:
    def __init__(self, path, linktype):
        self.f = open(path, "wb")
        self.f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype))

    def write(self, ts, data):
        sec, usec = divmod(int(round(ts * 1e6)), 1000000)
        self.f.write(struct.pack("<IIII", sec, usec, len(data), len(data)))
        self.f.write(data)

    def close(self):
        self.f.close()


# --------------------------------------------------------------------------
# CSI packet parsing

def chanspec_info(cs):
    """d11ac chanspec -> (center channel, bandwidth MHz, control channel, label)."""
    chan = cs & 0xFF
    bw = {0x1000: 20, 0x1800: 40, 0x2000: 80, 0x2800: 160}.get(cs & 0x3800, 0)
    sb = (cs >> 8) & 0x7
    ctl = {20: chan, 40: chan - 2 + 4 * sb, 80: chan - 6 + 4 * sb,
           160: chan - 14 + 4 * sb}.get(bw, chan)
    return chan, bw, ctl, "%d/%d" % (ctl, bw) if bw else "0x%04x" % cs


class CsiFrame:
    __slots__ = ("ts", "rssi", "fc", "mac", "seq", "core", "ss", "chanspec", "chip",
                 "n", "re", "im", "bad", "phy", "raw")


class ParseStats:
    def __init__(self):
        self.ok = self.not_csi = self.unsupported = 0
        self.unsupported_chip = None


def ip_offset(linktype, frame):
    if linktype == LINKTYPE_ETHERNET:
        if len(frame) < 14:
            return None
        etype, off = struct.unpack_from("!H", frame, 12)[0], 14
        if etype == 0x8100 and len(frame) >= 18:
            etype, off = struct.unpack_from("!H", frame, 16)[0], 18
    elif linktype == LINKTYPE_LINUX_SLL:
        if len(frame) < 16:
            return None
        etype, off = struct.unpack_from("!H", frame, 14)[0], 16
    elif linktype == LINKTYPE_LINUX_SLL2:
        if len(frame) < 20:
            return None
        etype, off = struct.unpack_from("!H", frame, 0)[0], 20
    else:
        return None
    return off if etype == ETH_P_IP else None


def parse_csi(ts, linktype, frame, port, pstats):
    off = ip_offset(linktype, frame)
    if off is None or len(frame) < off + 28 or frame[off] >> 4 != 4 or frame[off + 9] != 17:
        pstats.not_csi += 1
        return None
    u = off + (frame[off] & 0xF) * 4
    if len(frame) < u + 8:
        pstats.not_csi += 1
        return None
    _sport, dport, ulen = struct.unpack_from("!HHH", frame, u)
    end, p = min(len(frame), u + ulen), u + 8
    if dport != port or end - p < 18:
        pstats.not_csi += 1
        return None
    magic, rssi, fc = struct.unpack_from("<HbB", frame, p)
    if magic != CSI_MAGIC:
        pstats.not_csi += 1
        return None
    seq, csiconf, chanspec, chip = struct.unpack_from("<HHHH", frame, p + 10)
    n = (end - p - 18) // 4
    if chip not in INT16_CHIPS or n not in (64, 128, 256):
        pstats.unsupported += 1
        pstats.unsupported_chip = chip
        return None
    vals = array.array("h")
    vals.frombytes(frame[p + 18:p + 18 + 4 * n])
    if sys.byteorder != "little":
        vals.byteswap()
    f = CsiFrame()
    f.ts, f.rssi, f.fc, f.mac = ts, rssi, fc, frame[p + 4:p + 10]
    f.seq, f.core, f.ss = seq >> 4, csiconf & 7, (csiconf >> 3) & 7
    f.chanspec, f.chip, f.n, f.raw = chanspec, chip, n, frame
    f.re, f.im = vals[0::2], vals[1::2]
    # The firmware overwrites three CSI values with the PHY RX status words,
    # at index 28 on 20 MHz channels and at index 0 otherwise.
    po = 28 if (chanspec & 0x3800) == 0x1000 else 0
    f.phy = struct.unpack_from("<6H", frame, p + 18 + 4 * po)
    f.bad = (po, po + 1, po + 2)
    pstats.ok += 1
    return f


# --------------------------------------------------------------------------
# subcarrier geometry

def sc_of(i, n):
    return i if i < n // 2 else i - n


def classify(f):
    """Which part of the channel the frame occupies, from the energy per
    20 MHz sub-band: (width in bins, center subcarrier)."""
    n = f.n
    nsb = n // 64
    if nsb == 1:
        return 64, 0
    e = [0.0] * nsb
    re, im, bad, half = f.re, f.im, f.bad, n // 2
    for i in range(n):
        if i in bad:
            continue
        sc = i if i < half else i - n
        if sc > half - 6 or sc < -half + 6:       # guard band, firmware constants
            continue
        e[(sc + half) >> 6] += re[i] * re[i] + im[i] * im[i]
    top = max(e)
    if top <= 0:
        return n, 0
    occ = [k for k in range(nsb) if e[k] > 0.15 * top]
    if len(occ) == 1:
        return 64, -half + 32 + 64 * occ[0]
    if len(occ) == 2 and occ[0] % 2 == 0 and occ[1] == occ[0] + 1:
        return 128, -half + 64 + 128 * (occ[0] // 2)
    return n, 0


def tone_offsets(width):
    """Used subcarriers relative to the center of a 20/40/80 MHz signal."""
    lim, dc = {64: (26, 1), 128: (58, 2), 256: (122, 2)}[width]
    return [k for k in range(-lim, lim + 1) if abs(k) >= dc]


class StreamClass:
    """Frames of one transmitter/core/stream occupying the same bandwidth."""

    def __init__(self, f, width, center):
        self.mac, self.core, self.ss, self.n = f.mac, f.core, f.ss, f.n
        self.chanspec, self.chip = f.chanspec, f.chip
        self.width, self.center = width, center
        self.sc = [center + k for k in tone_offsets(width)]
        self.idx = [s % f.n for s in self.sc]
        cchan, bw, _ctl, self.chan_label = chanspec_info(f.chanspec)
        sub_bw = width * bw // f.n if bw else 0
        # channel number of the occupied part (20 MHz channels are 4 apart)
        ch = cchan + (center * bw // f.n) // 5 if bw else 0
        if not bw:
            self.label = "%d bins" % width
        elif width == f.n:
            self.label = "%d MHz (%s)" % (bw, self.chan_label)
        else:
            self.label = "%d MHz @ ch%d" % (sub_bw, ch)
        self.key = (self.mac, self.core, self.ss, self.n, width, center, f.chanspec)

    def info(self):
        return {"label": self.label, "mac": ":".join("%02x" % b for b in self.mac),
                "core": self.core, "ss": self.ss, "nfft": self.n,
                "chanspec": "0x%04x" % self.chanspec, "channel": self.chan_label,
                "chip": CHIPS.get(self.chip, str(self.chip)), "sc": self.sc}


# --------------------------------------------------------------------------
# motion detection

def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


class MotionDetector:
    """Moving variance of the normalized CSI amplitude.

    score  = mean over subcarriers of the standard deviation of the amplitude
             (divided by the frame's mean amplitude to cancel AGC steps) over
             the last 'window' seconds
    base   = score while still: median of the first 'calib' seconds, then the
             'quantile' of the scores of the last 'base_window' seconds
    ratio  = score / base; motion once the ratio has stayed above threshold for
             'min_on' seconds, until it falls below 0.75 x threshold for longer
             than 'hold' seconds
    """

    def __init__(self, ntones, window, threshold, calib, base_window, quantile=0.2,
                 min_frames=5, hold=1.0, mean_tau=10.0, min_on=0.5):
        self.nt, self.window, self.threshold = ntones, window, threshold
        self.calib, self.base_window, self.quantile = calib, base_window, quantile
        self.min_frames, self.hold, self.mean_tau = min_frames, hold, mean_tau
        self.min_on = min_on
        self.above_since = None                # start of the current run above threshold
        self.above_peak = 0.0
        self.win = collections.deque()
        self.s1 = [0.0] * ntones
        self.s2 = [0.0] * ntones
        self.adds = 0
        self.scores = collections.deque()      # (ts, score), 4 per second
        self.sorted_scores = []
        self.next_sample = 0.0
        self.t_start = None
        self.base = None
        self.score = self.ratio = None
        self.motion = False
        self.last_above = -1e9
        self.mean = None
        self.last_ts = None
        self.events = collections.deque(maxlen=50)
        self.event = None

    @property
    def calibrating(self):
        return self.base is None

    def _recompute_sums(self):
        self.s1 = [0.0] * self.nt
        self.s2 = [0.0] * self.nt
        for _t, x in self.win:
            for k, v in enumerate(x):
                self.s1[k] += v
                self.s2[k] += v * v

    def add(self, ts, x):
        if self.t_start is None:
            self.t_start = ts
        # display mean (exponential, time constant mean_tau)
        if self.mean is None:
            self.mean = list(x)
        else:
            a = 1.0 - math.exp(-max(ts - self.last_ts, 0.0) / self.mean_tau)
            self.mean = [m + a * (v - m) for m, v in zip(self.mean, x)]
        self.last_ts = ts
        # sliding window sums
        self.win.append((ts, x))
        s1, s2 = self.s1, self.s2
        for k, v in enumerate(x):
            s1[k] += v
            s2[k] += v * v
        while self.win and ts - self.win[0][0] > self.window:
            _t, old = self.win.popleft()
            for k, v in enumerate(old):
                s1[k] -= v
                s2[k] -= v * v
        self.adds += 1
        if self.adds % 2000 == 0:
            self._recompute_sums()
        n = len(self.win)
        if n < self.min_frames:
            self.score = None
            return
        acc = 0.0
        for a1, a2 in zip(s1, s2):
            m = a1 / n
            var = a2 / n - m * m
            if var > 0:
                acc += math.sqrt(var)
        self.score = acc / self.nt
        # baseline
        if ts >= self.next_sample:
            self.next_sample = ts + 0.25
            self.scores.append((ts, self.score))
            bisect.insort(self.sorted_scores, self.score)
            while self.scores and ts - self.scores[0][0] > max(self.base_window, self.calib):
                _t, old = self.scores.popleft()
                del self.sorted_scores[bisect.bisect_left(self.sorted_scores, old)]
            if self.base is None:
                if ts - self.t_start >= self.calib:
                    self.base = percentile(self.sorted_scores, 0.5)
            else:
                self.base = percentile(self.sorted_scores, self.quantile)
        if self.base:
            self.ratio = self.score / self.base
            if self.ratio > self.threshold:
                self.last_above = ts
                if self.above_since is None:
                    self.above_since, self.above_peak = ts, self.ratio
                self.above_peak = max(self.above_peak, self.ratio)
                # a single noisy frame can lift a 1 s variance over the threshold;
                # only a run of min_on seconds counts as motion
                if not self.motion and ts - self.above_since >= self.min_on:
                    self.motion = True
                    self.event = {"start": self.above_since, "end": ts, "peak": self.above_peak}
            else:
                self.above_since = None
                if self.motion and self.ratio < 0.75 * self.threshold \
                        and ts - self.last_above > self.hold:
                    self.motion = False
                    self.event["end"] = ts
                    self.events.append(self.event)
                    self.event = None
            if self.event:
                self.event["end"] = ts
                self.event["peak"] = max(self.event["peak"], self.ratio)


def mean_abs_diff(a, b):
    return sum(abs(p - q) for p, q in zip(a, b)) / len(a)


def residual_phase(sc, re, im, idx):
    """Phase across the subcarriers with the linear part (timing offset and
    common phase) removed by a least squares fit."""
    ph = []
    prev = None
    off = 0.0
    for i in idx:
        p = math.atan2(im[i], re[i])
        if prev is not None:
            d = p + off - prev
            if abs(d) > math.pi:
                off -= 2 * math.pi * round(d / (2 * math.pi))
        p += off
        ph.append(p)
        prev = p
    n = len(ph)
    mx = sum(sc) / n
    my = sum(ph) / n
    sxx = sum((x - mx) ** 2 for x in sc)
    sxy = sum((x - mx) * (y - my) for x, y in zip(sc, ph))
    slope = sxy / sxx if sxx else 0.0
    res = []
    for x, y in zip(sc, ph):
        r = y - (my + slope * (x - mx))
        res.append((r + math.pi) % (2 * math.pi) - math.pi)
    return res


# --------------------------------------------------------------------------
# processing pipeline

class Processor:
    def __init__(self, args, hub):
        self.args, self.hub = args, hub
        self.classes = {}
        self.recent = collections.deque()       # (ts, key), last 10 s
        self.counts = collections.Counter()
        self.selected = None
        self.det = None
        self.next_select = 0.0
        self.mac_filter = None
        if args.mac:
            self.mac_filter = {bytes(int(b, 16) for b in m.split(":"))
                               for m in args.mac.split(",")}
        self.fc_filter = {int(v, 0) for v in args.fc.split(",")} if args.fc else None
        self.total = 0
        self.sec_frames = collections.deque()   # ts of all CSI frames, last 1 s
        self.sec_sel = collections.deque()
        self.rssi = collections.deque(maxlen=50)
        self.last_ui = 0.0
        self.last_stats = 0.0
        self.now = 0.0
        self.history = collections.deque(maxlen=600)   # (ts, ratio, motion) 1 Hz
        self.outliers = 0
        self.reset_gate()

    def reset_gate(self):
        """Outlier gate state, per analyzed stream."""
        self.held = None                        # (frame, x) waiting for its successor
        self.prev_x = None                      # last frame passed to the detector
        self.steps = collections.deque(maxlen=256)   # distances between those frames
        self.nsteps = 0
        self.step_med = None

    def stream_key(self, f):
        width, center = classify(f)
        key = (f.mac, f.core, f.ss, f.n, width, center, f.chanspec)
        sc = self.classes.get(key)
        if sc is None:
            sc = self.classes[key] = StreamClass(f, width, center)
        return sc

    def select(self, ts):
        want = None
        if self.args.cls != "auto":
            for sc in self.classes.values():
                if sc.label.replace(" ", "").lower() == self.args.cls.replace(" ", "").lower():
                    want = sc
                    break
        elif self.counts:
            top_key, top_n = self.counts.most_common(1)[0]
            cur = self.counts.get(self.selected.key, 0) if self.selected else 0
            if self.selected is None or cur < 0.5 * top_n:
                want = self.classes[top_key]
        if want is not None and want is not self.selected:
            self.selected = want
            a = self.args
            self.det = MotionDetector(len(want.idx), a.window, a.threshold, a.calib,
                                      a.base_window, min_on=a.min_duration)
            self.reset_gate()
            self.hub.publish("meta", dict(want.info(), window=a.window,
                                          threshold=a.threshold, calib=a.calib))

    def feed(self, f):
        a = self.args
        if self.mac_filter and f.mac not in self.mac_filter:
            return
        if self.fc_filter and f.fc not in self.fc_filter:
            return
        if f.core != a.core or f.ss != a.ss:
            return
        ts = self.now = f.ts
        self.total += 1
        self.sec_frames.append(ts)
        sc = self.stream_key(f)
        self.recent.append((ts, sc.key))
        self.counts[sc.key] += 1
        while self.recent and ts - self.recent[0][0] > 10.0:
            _t, k = self.recent.popleft()
            self.counts[k] -= 1
            if self.counts[k] <= 0:
                del self.counts[k]
        if ts >= self.next_select:
            self.next_select = ts + 1.0
            self.select(ts)
        if sc is self.selected:
            self.process_selected(f, sc)
        while self.sec_frames and ts - self.sec_frames[0] > 1.0:
            self.sec_frames.popleft()
        while self.sec_sel and ts - self.sec_sel[0] > 1.0:
            self.sec_sel.popleft()
        if not self.history or ts - self.history[-1][0] >= 1.0:
            d = self.det
            self.history.append((ts, d.ratio if d else None, bool(d and d.motion)))
        wall = time.monotonic()
        if wall - self.last_stats >= 1.0:
            self.last_stats = wall
            self.hub.publish("stats", self.stats())

    def process_selected(self, f, sc):
        self.sec_sel.append(f.ts)
        self.rssi.append(f.rssi)
        amp = [math.hypot(f.re[i], f.im[i]) for i in sc.idx]
        m = sum(amp) / len(amp)
        if m <= 0:
            return
        x = [v / m for v in amp]
        # One frame of delay: a frame is judged once its successor is known.
        held, self.held = self.held, (f, x)
        if held is None:
            return
        f, x = held
        p, nxt = self.prev_x, self.held[1]
        if p is not None:
            a = mean_abs_diff(x, p)
            if self.step_med is not None:
                b = mean_abs_diff(x, nxt)
                if min(a, b) > 4 * self.step_med and min(a, b) > 3 * mean_abs_diff(p, nxt):
                    # Far from both neighbours while they agree with each other: a
                    # one-off frame (another antenna or rate setting), not a change of
                    # the channel. Left in, it would lift the variance for a whole window.
                    self.outliers += 1
                    return
            self.steps.append(a)
            self.nsteps += 1
            if self.nsteps >= 32 and self.nsteps % 16 == 0:
                self.step_med = statistics.median(self.steps)
        self.prev_x = x
        re, im = f.re, f.im
        d = self.det
        d.add(f.ts, x)
        wall = time.monotonic()
        if self.hub.clients and wall - self.last_ui >= 1.0 / self.args.ui_rate:
            self.last_ui = wall
            db = [20 * math.log10(v) if v > 1e-6 else -120.0 for v in x]
            mdb = [20 * math.log10(v) if v > 1e-6 else -120.0 for v in d.mean]
            self.hub.publish("frame", {
                "t": round(f.ts, 3), "seq": f.seq, "rssi": f.rssi, "fc": f.fc,
                "amp": [round(v, 2) for v in db],
                "mean": [round(v, 2) for v in mdb],
                "phase": [round(v, 3) for v in residual_phase(sc.sc, re, im, sc.idx)],
                "score": d.score, "base": d.base, "ratio": d.ratio,
                "motion": d.motion, "calibrating": d.calibrating})

    def stats(self):
        d = self.det
        classes = sorted(((self.counts[k], self.classes[k]) for k in self.counts),
                         key=lambda c: -c[0])
        events = list(d.events)[-10:] if d else []
        if d and d.event:
            events.append(dict(d.event, ongoing=True))
        return {
            "t": round(self.now, 3), "pps": len(self.sec_frames), "pps_sel": len(self.sec_sel),
            "total": self.total,
            "rssi": round(sum(self.rssi) / len(self.rssi), 1) if self.rssi else None,
            "classes": [{"label": c.label, "mac": ":".join("%02x" % b for b in c.mac),
                         "pps": round(n / 10.0, 1), "selected": c is self.selected}
                        for n, c in classes[:6]],
            "score": d.score if d else None, "base": d.base if d else None,
            "ratio": d.ratio if d else None, "motion": bool(d and d.motion),
            "calibrating": d.calibrating if d else True,
            "threshold": self.args.threshold,
            "outliers": self.outliers,
            "events": [{"start": round(e["start"], 3), "end": round(e["end"], 3),
                        "peak": round(e["peak"], 2), "ongoing": e.get("ongoing", False)}
                       for e in events],
            "history": [[round(t, 3), None if r is None else round(r, 3), m]
                        for t, r, m in list(self.history)[-60:]],
            "parse": {"csi": self.hub.pstats.ok, "other": self.hub.pstats.not_csi,
                      "unsupported": self.hub.pstats.unsupported},
            "source": self.args.source_label,
        }


# --------------------------------------------------------------------------
# web server (Server-Sent Events)

class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = set()
        self.last = {}
        self.pstats = ParseStats()

    def subscribe(self):
        q = queue.Queue(maxsize=200)
        with self.lock:
            for ev in ("meta", "stats"):
                if ev in self.last:
                    q.put_nowait(self.last[ev])
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def publish(self, event, data):
        msg = ("event: %s\ndata: %s\n\n" % (event, json.dumps(data, separators=(",", ":")))).encode()
        with self.lock:
            if event in ("meta", "stats"):
                self.last[event] = msg
            for q in self.clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(msg)
                    except (queue.Empty, queue.Full):
                        pass


def load_asset(name):
    with open(os.path.join(HERE, "web", name), "rb") as fh:
        return fh.read()


ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def make_handler(hub, stop):
    class Handler(BaseHTTPRequestHandler):
        server_version = "csi_motion"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _headers(self, code, ctype, length=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Referrer-Policy", "no-referrer")
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.end_headers()

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/events":
                return self.events()
            if path == "/favicon.ico":
                self._headers(204, "text/plain; charset=utf-8", 0)
                return
            if path in ASSETS:
                name, ctype = ASSETS[path]
                body = load_asset(name)
                self._headers(200, ctype, len(body))
                self.wfile.write(body)
                return
            body = b"not found\n"
            self._headers(404, "text/plain; charset=utf-8", len(body))
            self.wfile.write(body)

        def events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.close_connection = True
            q = hub.subscribe()
            try:
                self.wfile.write(b"retry: 2000\n\n")
                self.wfile.flush()
                while not stop.is_set():
                    try:
                        msg = q.get(timeout=15)
                    except queue.Empty:
                        msg = b": keepalive\n\n"
                    self.wfile.write(msg)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

    return Handler


# --------------------------------------------------------------------------
# text output

SPARK = " ▁▂▃▄▅▆▇█"


def text_line(proc):
    s = proc.stats()
    d = proc.det
    sel = proc.selected.label if proc.selected else "-"
    hist = [r for _t, r, _m in list(proc.history)[-20:]]
    spark = "".join(" " if r is None else SPARK[min(8, int(r / (2 * proc.args.threshold) * 8))]
                    for r in hist)
    state = "calibrating" if (d is None or d.calibrating) else ("MOTION" if d.motion else "still")

    def fmt(v, f):
        return f % v if v is not None else "-"

    return "%s  %3d/s (sel %3d/s)  %-16s rssi %5s  score %7s  base %7s  ratio %5s  %-11s |%s|" % (
        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s["t"])) if s["t"] else "---------- --:--:--",
        s["pps"], s["pps_sel"], sel, fmt(s["rssi"], "%.0f"), fmt(s["score"], "%.4f"),
        fmt(s["base"], "%.4f"), fmt(s["ratio"], "%.2f"), state, spark)


# --------------------------------------------------------------------------

def positive(s):
    v = float(s)
    if not v > 0:
        raise argparse.ArgumentTypeError("must be greater than 0: %s" % s)
    return v


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 2)[2])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--iface", help="capture live on this interface (needs root/CAP_NET_RAW)")
    src.add_argument("--pcap", help="read a pcap file, or '-' for a pcap stream on stdin")
    ap.add_argument("--csi-port", type=int, default=5500, help="CSI UDP port (default 5500)")
    ap.add_argument("--speed", type=float, default=1.0,
                    help="replay speed for pcap files, 0 = as fast as possible (default 1)")
    ap.add_argument("--http", type=int, default=8550, help="dashboard port, 0 = off (default 8550)")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="dashboard address (default 127.0.0.1, use an SSH tunnel)")
    ap.add_argument("--text", action="store_true", help="print one status line per second")
    ap.add_argument("--class", dest="cls", default="auto",
                    help="stream class to analyze, e.g. '20 MHz @ ch36' (default: auto, "
                         "the most frequent one)")
    ap.add_argument("--mac", help="only frames from these transmitters (comma separated)")
    ap.add_argument("--fc", help="only frames with these frame control bytes, e.g. 0x80 "
                                 "for beacons (comma separated)")
    ap.add_argument("--core", type=int, default=0,
                    help="receive core (antenna chain) to analyze (default 0)")
    ap.add_argument("--ss", type=int, default=0,
                    help="spatial stream to analyze (default 0)")
    ap.add_argument("--window", type=positive, default=1.0,
                    help="moving variance window in seconds (default 1.0)")
    ap.add_argument("--threshold", type=positive, default=2.0,
                    help="motion when score/baseline exceeds this (default 2.0)")
    ap.add_argument("--min-duration", type=float, default=0.5,
                    help="seconds the ratio must stay above the threshold before motion "
                         "is reported (default 0.5)")
    ap.add_argument("--calib", type=float, default=10.0,
                    help="initial calibration in seconds, keep still (default 10)")
    ap.add_argument("--base-window", type=float, default=120.0,
                    help="baseline: 20th percentile of the scores of this many seconds "
                         "(default 120)")
    ap.add_argument("--ui-rate", type=float, default=20.0,
                    help="max frames per second sent to the dashboard (default 20)")
    ap.add_argument("--record", help="also write the CSI packets to this pcap file")
    return ap


def main():
    args = build_parser().parse_args()
    args.source_label = ("live " + args.iface) if args.iface else \
        ("stdin" if args.pcap == "-" else os.path.basename(args.pcap))

    stop = threading.Event()
    hub = Hub()
    proc = Processor(args, hub)
    httpd = None
    if args.http:
        httpd = ThreadingHTTPServer((args.bind, args.http), make_handler(hub, stop))
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        print("dashboard: http://%s:%d/" % (args.bind, args.http), file=sys.stderr)

    frames = live_frames(args.iface, stop) if args.iface else \
        pcap_frames(args.pcap, args.speed, stop)
    rec = None
    next_text = 0.0
    try:
        for ts, linktype, data in frames:
            f = parse_csi(ts, linktype, data, args.csi_port, hub.pstats)
            if f is None:
                continue
            if args.record:
                if rec is None:
                    rec = PcapWriter(args.record, linktype)
                rec.write(ts, data)
            proc.feed(f)
            if args.text and f.ts >= next_text:
                next_text = f.ts + 1.0
                print(text_line(proc), flush=True)
        if hub.pstats.unsupported and not hub.pstats.ok:
            print("no usable CSI: chip %s sends a format this tool does not decode"
                  % CHIPS.get(hub.pstats.unsupported_chip, hub.pstats.unsupported_chip),
                  file=sys.stderr)
        if httpd and args.pcap and args.pcap != "-":
            print("end of capture, dashboard stays up (Ctrl-C to quit)", file=sys.stderr)
            while True:
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if rec:
            rec.close()
        if httpd:
            httpd.shutdown()


if __name__ == "__main__":
    main()
