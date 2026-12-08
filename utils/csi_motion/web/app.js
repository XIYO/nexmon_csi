'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const FONT = '12px system-ui, -apple-system, "Segoe UI", sans-serif';
  const MOTION_SPAN = 60;      // seconds shown in the motion chart
  const WF_ROWS = 240;         // frames kept in the heatmap
  const WF_RANGE = 3;          // dB at the ends of the diverging scale
  const MARGIN = {l: 48, r: 14, t: 10, b: 24};

  const state = {
    meta: null, sc: [], frame: null, stats: null, motion: [],
    yAmp: null, shrink: 0, dirty: true, hover: null,
  };

  // ---------------------------------------------------------------- colors
  const probe = document.createElement('span');
  probe.style.display = 'none';
  document.body.append(probe);
  const TOKENS = ['--surface', '--ink', '--ink-2', '--grid', '--axis', '--series-1', '--series-2',
    '--div-neg', '--div-mid', '--div-pos', '--warning', '--warning-wash'];
  const C = {};

  function parseRgb(s) {
    const c = s.match(/color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)/);
    if (c) return [c[1] * 255, c[2] * 255, c[3] * 255];
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return [128, 128, 128];
    const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2]];
  }
  const toLin = (c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const toSrgb = (c) => Math.round(255 * Math.min(1, Math.max(0,
    c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055)));
  function rgbToLab(rgb) {
    const [r, g, b] = rgb.map(toLin);
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
      1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
      0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s];
  }
  function labToRgb([L, a, b]) {
    const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
    const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
    const s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3;
    return [toSrgb(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s),
      toSrgb(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s),
      toSrgb(-0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)];
  }
  const LUT = new Uint8ClampedArray(256 * 3);
  function buildLut() {
    const [neg, mid, pos] = ['--div-neg', '--div-mid', '--div-pos'].map((t) => rgbToLab(parseRgb(C[t])));
    for (let i = 0; i < 256; i++) {
      const t = i / 255;
      const [a, b, u] = t < 0.5 ? [neg, mid, t * 2] : [mid, pos, (t - 0.5) * 2];
      LUT.set(labToRgb([0, 1, 2].map((k) => a[k] + (b[k] - a[k]) * u)), i * 3);
    }
  }
  function resolveColors() {
    for (const t of TOKENS) {
      probe.style.color = 'var(' + t + ')';
      C[t] = getComputedStyle(probe).color;
    }
    buildLut();
    if (wf) wf.repaint();
    state.dirty = true;
  }

  // ---------------------------------------------------------------- helpers
  const minus = (s) => String(s).replace('-', '−');
  const fmtSc = (v) => minus(Math.round(v));
  const fmtTime = (t) => new Date(t * 1000).toLocaleString();
  // Ticks for a pixel width: the smallest 1-2-5 step whose labels (about 44 px each,
  // "−120" plus spacing) all fit.
  function fitTicks(lo, hi, pw) {
    if (!(hi > lo)) return [lo];
    const most = Math.max(2, Math.floor(pw / 44));
    for (let mag = 1; mag < 1e6; mag *= 10) {
      for (const k of [1, 2, 5]) {
        const step = k * mag, a = Math.ceil(lo / step), b = Math.floor(hi / step);
        if (b - a + 1 <= most) {
          const out = [];
          for (let i = a; i <= b; i++) out.push(i * step);
          return out;
        }
      }
    }
    return [lo, hi];
  }
  function niceTicks(lo, hi, n) {
    const span = hi - lo;
    if (!(span > 0)) return [lo];
    const raw = span / n;
    const mag = 10 ** Math.floor(Math.log10(raw));
    const e = raw / mag;
    const step = (e >= 7.5 ? 10 : e >= 3.5 ? 5 : e >= 1.5 ? 2 : 1) * mag;
    const out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(+v.toFixed(9));
    return out;
  }
  function nearest(xs, x) {
    let lo = 0, hi = xs.length - 1;
    if (hi < 0) return null;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] < x) lo = mid; else hi = mid;
    }
    return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
  }
  function prep(cv) {
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    const W = Math.max(1, Math.round(w * dpr)), H = Math.max(1, Math.round(h * dpr));
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = FONT;
    return {ctx, w, h};
  }
  function hline(ctx, x0, x1, y, color) {
    ctx.strokeStyle = color;
    ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(x1, y); ctx.stroke();
  }

  // Line chart: o = {x0, x1, y0, y1, xs, series: [{v, color, name, fmt}], xTicks, xFmt,
  // yTicks, yFmt, gap, ref, refLabel, bands, hover}
  function drawLines(cv, o) {
    const {ctx, w, h} = prep(cv);
    const m = MARGIN;
    const pw = Math.max(10, w - m.l - m.r), ph = Math.max(10, h - m.t - m.b);
    const X = (x) => m.l + (x - o.x0) / ((o.x1 - o.x0) || 1) * pw;
    const Y = (y) => m.t + (1 - (Math.min(o.y1, Math.max(o.y0, y)) - o.y0) / ((o.y1 - o.y0) || 1)) * ph;
    if (o.bands) {
      ctx.fillStyle = C['--warning-wash'];
      for (const [a, b] of o.bands) {
        const xa = Math.max(m.l, X(a)), xb = Math.min(m.l + pw, X(b));
        if (xb > xa - 1) ctx.fillRect(xa, m.t, Math.max(2, xb - xa), ph);
      }
    }
    ctx.lineWidth = 1;
    ctx.textAlign = 'right'; ctx.textBaseline = 'middle'; ctx.fillStyle = C['--ink-2'];
    for (const t of o.yTicks) {
      const y = Math.round(Y(t)) + 0.5;
      hline(ctx, m.l, m.l + pw, y, C['--grid']);
      ctx.fillText(o.yFmt(t), m.l - 8, y);
    }
    hline(ctx, m.l, m.l + pw, Math.round(m.t + ph) + 0.5, C['--axis']);
    ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    // xTicks may be a function of the plot width, so narrow charts get fewer labels.
    for (const t of typeof o.xTicks === 'function' ? o.xTicks(pw) : o.xTicks) {
      const x = X(t);
      if (x >= m.l - 1 && x <= m.l + pw + 1) ctx.fillText(o.xFmt(t), x, m.t + ph + 6);
    }
    const refY = o.ref != null && o.ref <= o.y1 ? Math.round(Y(o.ref)) + 0.5 : null;
    if (refY != null) {
      ctx.save(); ctx.setLineDash([4, 4]); hline(ctx, m.l, m.l + pw, refY, C['--ink-2']); ctx.restore();
    }
    ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.lineWidth = 2;
    for (const s of o.series) {
      ctx.strokeStyle = s.color;
      ctx.beginPath();
      let pen = false, px = 0;
      for (let i = 0; i < o.xs.length; i++) {
        const v = s.v[i];
        if (v == null || Number.isNaN(v)) { pen = false; continue; }
        const x = o.xs[i];
        if (pen && o.gap && x - px > o.gap) pen = false;
        if (pen) ctx.lineTo(X(x), Y(v)); else ctx.moveTo(X(x), Y(v));
        pen = true; px = x;
      }
      ctx.stroke();
    }
    // The reference label goes on top of the series, at the old end of the window (the
    // newest values stay clear), with a surface halo so a crossing line cannot hide it.
    if (refY != null && o.refLabel) {
      ctx.save();
      ctx.textAlign = 'left'; ctx.textBaseline = 'bottom'; ctx.lineJoin = 'round';
      ctx.lineWidth = 4; ctx.strokeStyle = C['--surface'];
      ctx.strokeText(o.refLabel, m.l + 6, refY - 3);
      ctx.fillStyle = C['--ink-2'];
      ctx.fillText(o.refLabel, m.l + 6, refY - 3);
      ctx.restore();
    }
    if (o.hover != null && o.hover < o.xs.length) {
      const x = Math.round(X(o.xs[o.hover])) + 0.5;
      ctx.lineWidth = 1; ctx.strokeStyle = C['--axis'];
      ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + ph); ctx.stroke();
      for (const s of o.series) {
        const v = s.v[o.hover];
        if (v == null) continue;
        ctx.beginPath(); ctx.arc(x, Y(v), 4, 0, 2 * Math.PI);
        ctx.fillStyle = s.color; ctx.fill();
        ctx.lineWidth = 2; ctx.strokeStyle = C['--surface']; ctx.stroke();
      }
    }
    return {X, Y, m, pw, ph};
  }

  // ---------------------------------------------------------------- heatmap
  class Waterfall {
    constructor(cv) {
      this.cv = cv;
      this.off = document.createElement('canvas');
      this.reset([]);
    }
    reset(sc) {
      this.lo = sc.length ? sc[0] : 0;
      this.cols = sc.length ? sc[sc.length - 1] - this.lo + 1 : 1;
      this.rows = WF_ROWS;
      this.sc = sc;
      this.vals = new Float32Array(this.cols * this.rows).fill(NaN);
      this.ts = new Float64Array(this.rows).fill(NaN);
      this.head = 0; this.count = 0;
      this.off.width = this.cols; this.off.height = this.rows;
      this.octx = this.off.getContext('2d');
      this.img = this.octx.createImageData(this.cols, 1);
      this.octx.clearRect(0, 0, this.cols, this.rows);
    }
    ring(y) { return (this.head - y + this.rows) % this.rows; }
    push(t, dev) {
      this.head = (this.head + 1) % this.rows;
      this.count = Math.min(this.rows, this.count + 1);
      const base = this.head * this.cols;
      this.vals.fill(NaN, base, base + this.cols);
      for (let k = 0; k < this.sc.length; k++) this.vals[base + this.sc[k] - this.lo] = dev[k];
      this.ts[this.head] = t;
      this.octx.drawImage(this.off, 0, 0, this.cols, this.rows - 1, 0, 1, this.cols, this.rows - 1);
      this.paintRow(0);
    }
    paintRow(y) {
      const d = this.img.data, base = this.ring(y) * this.cols;
      for (let c = 0; c < this.cols; c++) {
        const v = this.vals[base + c], o = c * 4;
        if (Number.isNaN(v)) { d[o + 3] = 0; continue; }
        const i = Math.round((Math.max(-WF_RANGE, Math.min(WF_RANGE, v)) / WF_RANGE * 0.5 + 0.5) * 255) * 3;
        d[o] = LUT[i]; d[o + 1] = LUT[i + 1]; d[o + 2] = LUT[i + 2]; d[o + 3] = 255;
      }
      this.octx.putImageData(this.img, 0, y);
    }
    repaint() {
      this.octx.clearRect(0, 0, this.cols, this.rows);
      for (let y = 0; y < this.count; y++) this.paintRow(y);
    }
    value(col, y) {
      if (y >= this.count || col < 0 || col >= this.cols) return null;
      const v = this.vals[this.ring(y) * this.cols + col];
      return Number.isNaN(v) ? null : {v, t: this.ts[this.ring(y)], sc: this.lo + col};
    }
    draw(hover) {
      const {ctx, w, h} = prep(this.cv);
      const m = {l: MARGIN.l, r: MARGIN.r, t: 6, b: MARGIN.b};
      const pw = Math.max(10, w - m.l - m.r), ph = Math.max(10, h - m.t - m.b);
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(this.off, 0, 0, this.cols, this.rows, m.l, m.t, pw, ph);
      const X = (s) => m.l + (s - this.lo + 0.5) / this.cols * pw;
      ctx.lineWidth = 1;
      hline(ctx, m.l, m.l + pw, Math.round(m.t + ph) + 0.5, C['--axis']);
      ctx.fillStyle = C['--ink-2']; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      if (this.sc.length) {
        for (const t of fitTicks(this.lo, this.lo + this.cols - 1, pw)) ctx.fillText(fmtSc(t), X(t), m.t + ph + 6);
      }
      ctx.textAlign = 'right'; ctx.textBaseline = 'top';
      ctx.fillText('now', m.l - 8, m.t);
      if (this.count > 1) {
        const age = this.ts[this.ring(0)] - this.ts[this.ring(this.count - 1)];
        const yb = m.t + ph * this.count / this.rows;
        ctx.textBaseline = 'bottom';
        ctx.fillText(minus('-' + age.toFixed(1)) + ' s', m.l - 8, Math.min(m.t + ph, yb));
      }
      if (hover) {
        const cw = pw / this.cols, rh = ph / this.rows;
        ctx.strokeStyle = C['--ink']; ctx.lineWidth = 1;
        ctx.strokeRect(m.l + hover.col * cw - 0.5, m.t + hover.row * rh - 0.5, Math.max(2, cw) + 1, Math.max(2, rh) + 1);
      }
      this.geom = {m, pw, ph};
    }
    hit(px, py) {
      const g = this.geom;
      if (!g) return null;
      const col = Math.floor((px - g.m.l) / g.pw * this.cols);
      const row = Math.floor((py - g.m.t) / g.ph * this.rows);
      if (col < 0 || col >= this.cols || row < 0 || row >= this.rows) return null;
      return {col, row};
    }
  }

  const cvMotion = $('c-motion'), cvAmp = $('c-amp'), cvPhase = $('c-phase'), cvWf = $('c-wf');
  const wf = new Waterfall(cvWf);
  resolveColors();
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', resolveColors);

  // ---------------------------------------------------------------- charts
  function motionData() {
    const pts = state.motion;
    const tNow = pts.length ? pts[pts.length - 1].t : 0;
    const xs = pts.map((p) => p.t - tNow);
    const v = pts.map((p) => p.r);
    const bands = [];
    let start = null;
    pts.forEach((p, i) => {
      if (p.m && start === null) start = xs[i];
      if (!p.m && start !== null) { bands.push([start, xs[i]]); start = null; }
    });
    if (start !== null) bands.push([start, 0]);
    return {xs, v, bands, pts};
  }
  const charts = {
    motion: {
      cv: cvMotion,
      draw() {
        const d = motionData();
        const thr = state.meta ? state.meta.threshold : 2;
        const maxR = Math.max(thr * 2, ...d.v.filter((x) => x != null));
        const y1 = niceTicks(0, maxR, 4).at(-1) >= maxR ? niceTicks(0, maxR, 4).at(-1) : maxR;
        this.data = d;
        this.geom = drawLines(cvMotion, {
          x0: -MOTION_SPAN, x1: 0, y0: 0, y1, xs: d.xs,
          series: [{v: d.v, color: C['--series-1']}],
          xTicks: (pw) => pw < 380 ? [-60, -40, -20, 0] : [-60, -50, -40, -30, -20, -10, 0],
          xFmt: (t) => t === 0 ? 'now' : minus(t) + ' s',
          yTicks: niceTicks(0, y1, 4), yFmt: (t) => t + '×',
          gap: 2.5, ref: thr, refLabel: 'threshold ' + thr + '×', bands: d.bands,
          hover: state.hover && state.hover.chart === 'motion' ? state.hover.i : null,
        });
      },
      xs() { return this.data ? this.data.xs : []; },
      tip(i) {
        const p = this.data.pts[i];
        const st = p.r == null ? 'Calibrating' : p.m ? 'Motion' : 'No motion';
        return {title: fmtTime(p.t), rows: [
          {color: C['--series-1'], value: p.r == null ? '–' : p.r.toFixed(2) + '×', name: 'score ratio'},
          {value: st, name: 'state'}]};
      },
    },
    amp: {
      cv: cvAmp,
      draw() {
        const f = state.frame, sc = state.sc;
        const amp = f && f.amp.length === sc.length ? f.amp : [];
        const mean = f && f.mean.length === sc.length ? f.mean : [];
        let lo = Infinity, hi = -Infinity;
        for (const v of amp.concat(mean)) { if (v > -60) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }
        if (!Number.isFinite(lo)) { lo = -10; hi = 5; }
        const tl = Math.floor((lo - 1) / 5) * 5, th = Math.ceil((hi + 1) / 5) * 5;
        if (!state.yAmp) state.yAmp = [tl, th];
        const [cl, ch] = state.yAmp;
        if (tl < cl || th > ch) { state.yAmp = [Math.min(tl, cl), Math.max(th, ch)]; state.shrink = 0; }
        else if (tl > cl || th < ch) { if (++state.shrink > 60) { state.yAmp = [tl, th]; state.shrink = 0; } }
        const [y0, y1] = state.yAmp;
        this.geom = drawLines(cvAmp, {
          x0: sc.length ? sc[0] : -1, x1: sc.length ? sc[sc.length - 1] : 1, y0, y1, xs: sc,
          series: [{v: mean, color: C['--series-2']}, {v: amp, color: C['--series-1']}],
          xTicks: (pw) => sc.length ? fitTicks(sc[0], sc[sc.length - 1], pw) : [], xFmt: fmtSc,
          yTicks: niceTicks(y0, y1, 4), yFmt: (t) => minus(t),
          gap: 1.5, hover: state.hover && state.hover.chart === 'amp' ? state.hover.i : null,
        });
      },
      xs() { return state.sc; },
      tip(i) {
        const f = state.frame;
        return {title: 'Subcarrier ' + fmtSc(state.sc[i]), rows: [
          {color: C['--series-1'], value: minus(f.amp[i].toFixed(1)) + ' dB', name: 'latest frame'},
          {color: C['--series-2'], value: minus(f.mean[i].toFixed(1)) + ' dB', name: 'mean, 10 s'}]};
      },
    },
    phase: {
      cv: cvPhase,
      draw() {
        const f = state.frame, sc = state.sc;
        const ph = f && f.phase.length === sc.length ? f.phase : [];
        const P = Math.PI;
        this.geom = drawLines(cvPhase, {
          x0: sc.length ? sc[0] : -1, x1: sc.length ? sc[sc.length - 1] : 1, y0: -P, y1: P, xs: sc,
          series: [{v: ph, color: C['--series-1']}],
          xTicks: (pw) => sc.length ? fitTicks(sc[0], sc[sc.length - 1], pw) : [], xFmt: fmtSc,
          yTicks: [-P, -P / 2, 0, P / 2, P],
          yFmt: (t) => ({[-P]: '−π', [-P / 2]: '−π/2', 0: '0', [P / 2]: 'π/2', [P]: 'π'})[t],
          gap: 1.5, hover: state.hover && state.hover.chart === 'phase' ? state.hover.i : null,
        });
      },
      xs() { return state.sc; },
      tip(i) {
        return {title: 'Subcarrier ' + fmtSc(state.sc[i]), rows: [
          {color: C['--series-1'], value: minus(state.frame.phase[i].toFixed(2)) + ' rad', name: 'phase residual'}]};
      },
    },
  };

  // ---------------------------------------------------------------- tooltip & keyboard
  const tipEl = $('tooltip');
  function showTip(content, x, y) {
    tipEl.replaceChildren();
    const title = document.createElement('div');
    title.className = 'tt-title';
    title.textContent = content.title;
    tipEl.append(title);
    for (const r of content.rows) {
      const row = document.createElement('div');
      row.className = 'tt-row';
      const key = document.createElement('span');
      key.className = 'tt-key';
      key.style.background = r.color || 'transparent';
      const val = document.createElement('span');
      val.className = 'tt-val';
      val.textContent = r.value;
      const name = document.createElement('span');
      name.className = 'tt-name';
      name.textContent = r.name;
      row.append(key, val, name);
      tipEl.append(row);
    }
    tipEl.hidden = false;
    const bw = tipEl.offsetWidth, bh = tipEl.offsetHeight;
    let left = x + 14, top = y + 14;
    if (left + bw > innerWidth - 8) left = x - bw - 14;
    if (top + bh > innerHeight - 8) top = y - bh - 14;
    tipEl.style.left = Math.max(8, left) + 'px';
    tipEl.style.top = Math.max(8, top) + 'px';
  }
  function hideTip() { tipEl.hidden = true; state.hover = null; state.dirty = true; }

  function lineTipAt(name, i, cx, cy) {
    const ch = charts[name];
    state.hover = {chart: name, i};
    ch.draw();
    showTip(ch.tip(i), cx, cy);
  }
  for (const [name, ch] of Object.entries(charts)) {
    const cv = ch.cv;
    cv.addEventListener('pointermove', (e) => {
      const xs = ch.xs();
      if (!ch.geom || !xs.length) return;
      const r = cv.getBoundingClientRect();
      const g = ch.geom;
      const px = e.clientX - r.left;
      if (px < g.m.l - 12 || px > g.m.l + g.pw + 12) { hideTip(); return; }
      const xv = (px - g.m.l) / g.pw;
      const x0 = name === 'motion' ? -MOTION_SPAN : xs[0];
      const x1 = name === 'motion' ? 0 : xs[xs.length - 1];
      const i = nearest(xs, x0 + xv * (x1 - x0));
      if (i != null) lineTipAt(name, i, e.clientX, e.clientY);
    });
    cv.addEventListener('pointerleave', hideTip);
    cv.addEventListener('blur', hideTip);
    cv.addEventListener('focus', () => focusTip(name, null));
    cv.addEventListener('keydown', (e) => {
      const xs = ch.xs();
      if (!xs.length) return;
      const cur = state.hover && state.hover.chart === name ? state.hover.i : xs.length - 1;
      let i = cur;
      if (e.key === 'ArrowLeft') i = Math.max(0, cur - 1);
      else if (e.key === 'ArrowRight') i = Math.min(xs.length - 1, cur + 1);
      else if (e.key === 'Home') i = 0;
      else if (e.key === 'End') i = xs.length - 1;
      else if (e.key === 'Escape') { hideTip(); return; }
      else return;
      e.preventDefault();
      focusTip(name, i);
    });
  }
  function focusTip(name, i) {
    const ch = charts[name];
    const xs = ch.xs();
    if (!xs.length || !ch.geom) return;
    if (i == null) i = name === 'motion' ? xs.length - 1 : Math.floor(xs.length / 2);
    const r = ch.cv.getBoundingClientRect();
    state.hover = {chart: name, i};
    ch.draw();
    showTip(ch.tip(i), r.left + ch.geom.X(xs[i]), r.top + ch.geom.m.t + 8);
  }

  let wfHover = null;
  function wfTip(hit, cx, cy) {
    const v = hit && wf.value(hit.col, hit.row);
    if (!v) { wfHover = null; tipEl.hidden = true; state.dirty = true; return; }
    wfHover = hit;
    const age = wf.ts[wf.ring(0)] - v.t;
    showTip({title: 'Subcarrier ' + fmtSc(v.sc) + ', ' + age.toFixed(1) + ' s ago', rows: [
      {value: (v.v >= 0 ? '+' : '−') + Math.abs(v.v).toFixed(1) + ' dB', name: 'deviation from mean'}]}, cx, cy);
    state.dirty = true;
  }
  cvWf.addEventListener('pointermove', (e) => {
    const r = cvWf.getBoundingClientRect();
    wfTip(wf.hit(e.clientX - r.left, e.clientY - r.top), e.clientX, e.clientY);
  });
  cvWf.addEventListener('pointerleave', () => { wfHover = null; hideTip(); });
  cvWf.addEventListener('blur', () => { wfHover = null; hideTip(); });
  cvWf.addEventListener('keydown', (e) => {
    if (!wf.geom || !wf.count) return;
    const h = wfHover || {col: Math.floor(wf.cols / 2), row: 0};
    const n = {...h};
    if (e.key === 'ArrowLeft') n.col = Math.max(0, h.col - 1);
    else if (e.key === 'ArrowRight') n.col = Math.min(wf.cols - 1, h.col + 1);
    else if (e.key === 'ArrowUp') n.row = Math.max(0, h.row - 1);
    else if (e.key === 'ArrowDown') n.row = Math.min(wf.count - 1, h.row + 1);
    else if (e.key === 'Escape') { wfHover = null; hideTip(); return; }
    else return;
    e.preventDefault();
    const r = cvWf.getBoundingClientRect(), g = wf.geom;
    wfTip(n, r.left + g.m.l + (n.col + 0.5) * g.pw / wf.cols, r.top + g.m.t + (n.row + 0.5) * g.ph / wf.rows);
  });

  // ---------------------------------------------------------------- tiles & tables
  function setText(id, text) { $(id).textContent = text; }
  function cell(row, text, tag = 'td') {
    const c = document.createElement(tag);
    if (tag === 'th') c.scope = 'row';
    if (text instanceof Node) c.append(text); else c.textContent = text;
    row.append(c);
  }
  function stateNode(ratio, motion) {
    if (ratio == null) return document.createTextNode('Calibrating');
    if (!motion) return document.createTextNode('No motion');
    const s = document.createElement('span');
    s.className = 'badge-motion';
    s.textContent = 'Motion';
    return s;
  }
  function fillRows(tbody, rows, empty) {
    const frag = document.createDocumentFragment();
    if (!rows.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = tbody.closest('table').tHead.rows[0].cells.length;
      td.textContent = empty;
      tr.append(td);
      frag.append(tr);
    }
    for (const r of rows) frag.append(r);
    tbody.replaceChildren(frag);
  }

  function onStats(s) {
    state.stats = s;
    const tile = $('tile-motion');
    const st = s.calibrating ? 'calibrating' : s.motion ? 'motion' : 'still';
    tile.dataset.state = st;
    setText('motion-text', st === 'calibrating' ? 'Calibrating' : st === 'motion' ? 'Detected' : 'Not detected');
    setText('motion-meta', st === 'calibrating' ? 'Keep still while the baseline is measured'
      : 'Baseline score ' + (s.base != null ? s.base.toFixed(4) : '–'));
    setText('ratio', s.ratio != null ? s.ratio.toFixed(2) + '×' : '–');
    setText('ratio-meta', 'Threshold ' + s.threshold + '×');
    setText('pps', String(s.pps));
    setText('pps-meta', s.pps_sel + ' in the analyzed stream'
      + (s.outliers ? ', ' + s.outliers + (s.outliers === 1 ? ' one-off frame' : ' one-off frames') + ' skipped' : ''));
    setText('rssi', s.rssi != null ? minus(s.rssi.toFixed(0)) : '–');
    if (!state.motion.length && s.history.length) {
      state.motion = s.history.map(([t, r, m]) => ({t, r, m}));
      state.dirty = true;
    }
    fillRows($('tb-events'), s.events.slice().reverse().map((e) => {
      const tr = document.createElement('tr');
      cell(tr, fmtTime(e.start), 'th');
      cell(tr, e.ongoing ? 'ongoing, ' + (e.end - e.start).toFixed(1) + ' s' : (e.end - e.start).toFixed(1) + ' s');
      cell(tr, e.peak.toFixed(2) + '×');
      return tr;
    }), 'None yet');
    fillRows($('tb-streams'), s.classes.map((c) => {
      const tr = document.createElement('tr');
      cell(tr, c.label + (c.selected ? ' (analyzed)' : ''), 'th');
      cell(tr, c.mac);
      cell(tr, c.pps.toFixed(1));
      return tr;
    }), 'No frames');
    if ($('tv-motion').open) {
      fillRows($('tb-motion'), s.history.slice().reverse().map(([t, r, m]) => {
        const tr = document.createElement('tr');
        cell(tr, fmtTime(t), 'th');
        cell(tr, r == null ? '–' : r.toFixed(2) + '×');
        cell(tr, stateNode(r, m));
        return tr;
      }), 'No data');
    }
    if ($('tv-sc').open && state.frame && state.frame.amp.length === state.sc.length) {
      const f = state.frame;
      fillRows($('tb-sc'), state.sc.map((sc, k) => {
        const tr = document.createElement('tr');
        cell(tr, fmtSc(sc), 'th');
        cell(tr, minus(f.amp[k].toFixed(1)));
        cell(tr, minus(f.mean[k].toFixed(1)));
        cell(tr, minus((f.amp[k] - f.mean[k]).toFixed(1)));
        cell(tr, minus(f.phase[k].toFixed(2)));
        return tr;
      }), 'No data');
    }
  }

  function onMeta(m) {
    state.meta = m;
    state.sc = m.sc;
    state.frame = null;
    state.motion = [];
    state.yAmp = null;
    state.hover = null;
    wf.reset(m.sc);
    setText('subtitle', m.label + ' from ' + m.mac + ' · core ' + m.core + ', stream ' + m.ss
      + ' · channel ' + m.channel + ' · ' + m.chip);
    state.dirty = true;
  }

  function onFrame(f) {
    if (f.amp.length !== state.sc.length) return;
    state.frame = f;
    const last = state.motion[state.motion.length - 1];
    if (!last || f.t - last.t >= 0.1) state.motion.push({t: f.t, r: f.ratio, m: f.motion});
    while (state.motion.length && f.t - state.motion[0].t > MOTION_SPAN + 5) state.motion.shift();
    wf.push(f.t, f.amp.map((v, k) => v - f.mean[k]));
    state.dirty = true;
  }

  // ---------------------------------------------------------------- stream
  const conn = $('conn');
  const es = new EventSource('events');
  es.addEventListener('open', () => { conn.textContent = 'Live'; conn.dataset.state = 'live'; });
  es.addEventListener('error', () => { conn.textContent = 'Reconnecting'; conn.dataset.state = 'down'; });
  es.addEventListener('meta', (e) => onMeta(JSON.parse(e.data)));
  es.addEventListener('stats', (e) => {
    const s = JSON.parse(e.data);
    onStats(s);
    if (state.meta) setText('subtitle', $('subtitle').textContent.split(' · source ')[0] + ' · source ' + s.source);
  });
  es.addEventListener('frame', (e) => onFrame(JSON.parse(e.data)));

  new ResizeObserver(() => { state.dirty = true; }).observe(document.querySelector('.viz-root'));

  function render() {
    requestAnimationFrame(render);
    if (!state.dirty) return;
    state.dirty = false;
    charts.motion.draw();
    charts.amp.draw();
    charts.phase.draw();
    wf.draw(wfHover);
  }
  requestAnimationFrame(render);
})();
