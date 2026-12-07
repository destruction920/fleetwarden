// Line charts for metrics, drawn as plain SVG so the portal needs no chart library and works offline.
//
// Rules this file keeps: one y-axis per chart, 2px lines, hairline grid, text in text colours (never the
// series colour), a legend whenever there are two series, a crosshair with a tooltip on hover, and a
// visible gap where samples are missing instead of a line drawn across it.
import { h } from './ui.js';

const SVG = 'http://www.w3.org/2000/svg';
const el = (tag, attrs = {}) => { const n = document.createElementNS(SVG, tag); Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v)); return n; };
const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)', 'var(--series-5)', 'var(--series-6)'];

const trim = (n, digits) => String(Number(n.toFixed(digits)));
function scaled(v, units, base) {
  let i = 0; let n = Math.abs(v);
  while (n >= base && i < units.length - 1) { n /= base; i++; }
  return `${v < 0 ? '-' : ''}${trim(n, n >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatValue(v, unit) {
  if (v == null || Number.isNaN(v)) return '--';
  switch (unit) {
    case 'percent': return `${trim(v, v >= 100 ? 0 : 1)}%`;
    case 'bytes': return scaled(v, ['B', 'KB', 'MB', 'GB', 'TB', 'PB'], 1024);
    case 'bytes_per_sec': return `${scaled(v, ['B', 'KB', 'MB', 'GB', 'TB'], 1024)}/s`;
    case 'per_sec': return `${trim(v, v >= 100 ? 0 : 1)}/s`;
    case 'seconds': return v < 120 ? `${trim(v, v < 10 ? 1 : 0)} s` : v < 7200 ? `${trim(v / 60, 0)} min` : v < 172800 ? `${trim(v / 3600, 1)} h` : `${trim(v / 86400, 1)} d`;
    case 'state': return v >= 0.5 ? 'Yes' : 'No';
    default: return Math.abs(v) >= 1000 ? scaled(v, ['', 'K', 'M', 'B'], 1000).trim() : trim(v, Number.isInteger(v) ? 0 : 1);
  }
}

// a "nice" upper bound for the y-axis, so ticks land on round numbers
function niceMax(max, unit) {
  if (!(max > 0)) return unit === 'percent' ? 10 : 1;
  const base = unit === 'bytes' || unit === 'bytes_per_sec' ? 1024 : 10;
  if (base === 1024) {
    let scale = 1;
    while (max / scale >= 1024) scale *= 1024;
    const n = max / scale;
    const step = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024].find((s) => s >= n) || 1024;
    return step * scale;
  }
  const pow = 10 ** Math.floor(Math.log10(max));
  const n = max / pow;
  const nice = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 4 ? 4 : n <= 5 ? 5 : 10) * pow;
  return unit === 'percent' ? Math.min(100, Math.max(10, nice)) : nice;     // a percentage axis never goes past 100
}

function timeLabel(ts, span) {
  const d = new Date(ts * 1000);
  const hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (span <= 86400) return hm;
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + (span <= 7 * 86400 ? ` ${hm}` : '');
}

/**
 * series: [{label, points: [[ts, value], ...]}]   (up to six)
 * since/until/step: the time window in seconds and the spacing of points
 * thresholds: [{value, label, level: 'bad' | 'warn' | 'info', firing}] - alert rules drawn as dashed lines
 */
export function lineChart({ series, unit, since, until, step, height = 190, compact = false, thresholds = [] }) {
  const W = 520; const H = height;
  const m = { l: compact ? 40 : 52, r: 10, t: 8, b: compact ? 18 : 22 };
  const pw = W - m.l - m.r; const ph = H - m.t - m.b;
  const all = series.flatMap((s) => s.points.map((p) => p[1]));
  const wrap = h('div', { class: 'chart' });
  if (!all.length) {
    wrap.appendChild(h('div', { class: 'chart-empty', style: `height:${H * 0.6}px`, text: 'No data in this period' }));
    return wrap;
  }
  // a threshold close above the data stays in view (one far above would flatten the line, so it is only marked)
  const dataMax = Math.max(...all);
  const near = thresholds.filter((t) => t.value > 0 && t.value <= Math.max(dataMax * 3, unit === 'percent' ? 100 : 0));
  const yMax = niceMax(Math.max(dataMax, ...near.map((t) => t.value * 1.08)), unit);
  const x = (ts) => m.l + ((ts - since) / Math.max(1, until - since)) * pw;
  const y = (v) => m.t + ph - (Math.min(v, yMax) / yMax) * ph;

  if (series.length > 1) {
    wrap.appendChild(h('div', { class: 'chart-legend' }, series.map((s, i) => h('span', {}, h('i', { style: `background:${SERIES[i]}` }), s.label))));
  }
  const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': series.map((s) => s.label).join(' and ') });
  // grid and y labels
  const ticks = compact ? 2 : 4;
  for (let i = 0; i <= ticks; i++) {
    const v = (yMax / ticks) * i; const yy = y(v);
    svg.appendChild(el('line', { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: i === 0 ? 'axis' : 'grid' }));
    const t = el('text', { x: m.l - 6, y: yy + 3.5, 'text-anchor': 'end', class: 'tick' }); t.textContent = formatValue(v, unit); svg.appendChild(t);
  }
  // x labels
  const span = until - since; const xt = compact ? 2 : 4;
  for (let i = 0; i <= xt; i++) {
    const ts = since + (span / xt) * i;
    const t = el('text', { x: x(ts), y: H - 5, 'text-anchor': i === 0 ? 'start' : i === xt ? 'end' : 'middle', class: 'tick' });
    t.textContent = timeLabel(ts, span); svg.appendChild(t);
  }
  // alert thresholds: dashed, in the colour of their severity, labelled at the right end
  thresholds.forEach((t) => {
    const above = t.value > yMax;
    const yy = above ? m.t + 1 : y(Math.max(0, t.value));
    const g = el('g', { class: `thr ${t.level || 'warn'}${t.firing ? ' firing' : ''}` });
    g.appendChild(el('line', { x1: m.l, x2: W - m.r, y1: yy, y2: yy, 'stroke-dasharray': above ? '2 4' : '6 4' }));
    const lab = el('text', { x: W - m.r - 2, y: yy - 4, 'text-anchor': 'end', class: 'thr-l' });
    lab.textContent = `${above ? '↑ ' : ''}${t.label || ''} ${formatValue(t.value, unit)}`.trim();
    g.appendChild(lab);
    svg.appendChild(g);
  });
  // lines: a new segment starts wherever samples are missing, so an outage shows as a gap
  const gap = Math.max(step * 2.5, 150);
  series.forEach((s, i) => {
    let d = ''; let area = ''; let segStart = null; let prev = null;
    const closeArea = () => { if (segStart != null && prev != null) area += `L${x(prev[0]).toFixed(1)},${y(0).toFixed(1)} L${x(segStart).toFixed(1)},${y(0).toFixed(1)} Z `; };
    s.points.forEach((p) => {
      const start = !prev || p[0] - prev[0] > gap;
      if (start) { closeArea(); segStart = p[0]; area += `M${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)} `; } else area += `L${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)} `;
      d += `${start ? 'M' : 'L'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)} `;
      prev = p;
    });
    closeArea();
    if (series.length === 1) svg.appendChild(el('path', { d: area, fill: SERIES[i], opacity: '0.10', stroke: 'none' }));
    svg.appendChild(el('path', { d, fill: 'none', stroke: SERIES[i], 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
    if (s.points.length === 1) svg.appendChild(el('circle', { cx: x(s.points[0][0]), cy: y(s.points[0][1]), r: 3.5, fill: SERIES[i] }));
  });

  // hover: crosshair, a dot per series, and a tooltip with the exact values
  const cross = el('line', { y1: m.t, y2: m.t + ph, class: 'cross', visibility: 'hidden' });
  const dots = series.map((_, i) => el('circle', { r: 4, fill: SERIES[i], stroke: 'var(--surface)', 'stroke-width': 2, visibility: 'hidden' }));
  svg.appendChild(cross); dots.forEach((dn) => svg.appendChild(dn));
  const hit = el('rect', { x: m.l, y: m.t, width: pw, height: ph, fill: 'transparent' });
  svg.appendChild(hit);
  const tip = h('div', { class: 'chart-tip', hidden: true });
  const times = [...new Set(series.flatMap((s) => s.points.map((p) => p[0])))].sort((a, b) => a - b);
  const hide = () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); dots.forEach((dn) => dn.setAttribute('visibility', 'hidden')); };
  hit.addEventListener('mousemove', (e) => {
    const box = svg.getBoundingClientRect();
    const ts = since + ((((e.clientX - box.left) / box.width) * W - m.l) / pw) * (until - since);
    const near = times.reduce((a, b) => (Math.abs(b - ts) < Math.abs(a - ts) ? b : a), times[0]);
    cross.setAttribute('x1', x(near)); cross.setAttribute('x2', x(near)); cross.setAttribute('visibility', 'visible');
    const rows = [];
    series.forEach((s, i) => {
      const p = s.points.find((pt) => pt[0] === near);
      if (p) { dots[i].setAttribute('cx', x(near)); dots[i].setAttribute('cy', y(p[1])); dots[i].setAttribute('visibility', 'visible'); } else dots[i].setAttribute('visibility', 'hidden');
      rows.push(h('div', { class: 'r' }, h('i', { style: `background:${SERIES[i]}` }), h('span', { text: s.label }), h('b', { text: p ? formatValue(p[1], unit) : '--' })));
    });
    tip.replaceChildren(h('div', { class: 't', text: new Date(near * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) }), ...rows);
    tip.hidden = false;
    const px = (x(near) / W) * box.width;
    tip.style.left = `${Math.min(Math.max(px + 12, 0), box.width - tip.offsetWidth - 4)}px`;
    if (px + 12 + tip.offsetWidth > box.width) tip.style.left = `${Math.max(px - tip.offsetWidth - 12, 0)}px`;
  });
  hit.addEventListener('mouseleave', hide);
  wrap.append(svg, tip);
  return wrap;
}

// Colours of the database load chart: categorical, CPU always the same green (as cloud consoles show it).
export const LOAD_COLORS = ['var(--load-1)', 'var(--load-2)', 'var(--load-3)', 'var(--load-4)', 'var(--load-5)', 'var(--load-6)', 'var(--load-7)', 'var(--load-8)'];
// byClass(label) -> the colour of a wait's class (Lock, IO, ...): when slicing by waits, the first wait of each class
// takes its class colour (as in the "Load by waits" bars); a second wait of the same class takes a free colour.
export function loadColors(groups, byClass) {
  const used = new Set();
  const free = () => LOAD_COLORS.find((c) => !used.has(c)) || LOAD_COLORS[used.size % LOAD_COLORS.length];
  return groups.map((g) => {
    let c;
    if (g.key === null) c = 'var(--load-other)';
    else if (g.label === 'CPU') c = 'var(--load-cpu)';
    else if (byClass && !used.has(byClass(g.label))) c = byClass(g.label);
    else c = free();
    used.add(c);
    return c;
  });
}

/**
 * Stacked areas of average active sessions per bucket, with the number of CPUs as a dashed line.
 * buckets: [ts...]; groups: [{label, values: [AAS or null]}]; colors: one per group.
 */
export function stackedChart({ buckets, groups, colors, step, since, until, vcpus, height = 230 }) {
  const W = 720; const H = height;
  const m = { l: 44, r: 12, t: 10, b: 22 };
  const pw = W - m.l - m.r; const ph = H - m.t - m.b;
  const wrap = h('div', { class: 'chart' });
  const totals = buckets.map((_, i) => (groups.some((g) => g.values[i] != null) ? groups.reduce((s, g) => s + (g.values[i] || 0), 0) : null));
  if (!totals.some((v) => v != null)) {
    wrap.appendChild(h('div', { class: 'chart-empty', style: `height:${H * 0.6}px`, text: 'No samples in this period' }));
    return wrap;
  }
  const yMax = niceMax(Math.max(...totals.filter((v) => v != null), vcpus || 0, 0.5) * 1.05);
  const x = (ts) => m.l + ((ts - since) / Math.max(1, until - since)) * pw;
  const y = (v) => m.t + ph - (Math.min(v, yMax) / yMax) * ph;
  const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'Database load: average active sessions' });
  for (let i = 0; i <= 4; i++) {
    const v = (yMax / 4) * i; const yy = y(v);
    svg.appendChild(el('line', { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: i === 0 ? 'axis' : 'grid' }));
    const t = el('text', { x: m.l - 6, y: yy + 3.5, 'text-anchor': 'end', class: 'tick' }); t.textContent = trim(v, v < 10 ? 1 : 0); svg.appendChild(t);
  }
  const span = until - since;
  for (let i = 0; i <= 4; i++) {
    const ts = since + (span / 4) * i;
    const t = el('text', { x: x(ts), y: H - 5, 'text-anchor': i === 0 ? 'start' : i === 4 ? 'end' : 'middle', class: 'tick' });
    t.textContent = timeLabel(ts, span); svg.appendChild(t);
  }
  // each bucket is drawn as a step [ts, ts + step): one sample minute is a visible block, not a needle
  const base = buckets.map(() => 0);
  groups.forEach((g, gi) => {
    let d = '';
    let run = [];
    const flush = () => {
      if (!run.length) return;
      const top = run.map(([i]) => [[x(buckets[i]), y(base[i] + (g.values[i] || 0))], [x(Math.min(buckets[i] + step, until)), y(base[i] + (g.values[i] || 0))]]).flat();
      const bottom = run.map(([i]) => [[x(buckets[i]), y(base[i])], [x(Math.min(buckets[i] + step, until)), y(base[i])]]).flat().reverse();
      d += `M${top.map((p) => p.map((n) => n.toFixed(1)).join(',')).join(' L')} L${bottom.map((p) => p.map((n) => n.toFixed(1)).join(',')).join(' L')} Z `;
      run = [];
    };
    buckets.forEach((_, i) => { if (totals[i] == null) flush(); else run.push([i]); });
    flush();
    svg.appendChild(el('path', { d, fill: colors[gi], 'fill-opacity': '0.85', stroke: colors[gi], 'stroke-width': 0.5 }));
    buckets.forEach((_, i) => { base[i] += g.values[i] || 0; });
  });
  if (vcpus) {
    svg.appendChild(el('line', { x1: m.l, x2: W - m.r, y1: y(vcpus), y2: y(vcpus), stroke: 'var(--text)', 'stroke-width': 1.2, 'stroke-dasharray': '5 4', opacity: '0.7' }));
    const t = el('text', { x: m.l + 6, y: y(vcpus) - 5, 'text-anchor': 'start', class: 'tick' }); t.textContent = `CPUs: ${vcpus}`; svg.appendChild(t);
  }
  const cross = el('line', { y1: m.t, y2: m.t + ph, class: 'cross', visibility: 'hidden' });
  svg.appendChild(cross);
  const hit = el('rect', { x: m.l, y: m.t, width: pw, height: ph, fill: 'transparent' });
  svg.appendChild(hit);
  const tip = h('div', { class: 'chart-tip', hidden: true });
  hit.addEventListener('mousemove', (e) => {
    const box = svg.getBoundingClientRect();
    const ts = since + ((((e.clientX - box.left) / box.width) * W - m.l) / pw) * (until - since);
    let i = buckets.findIndex((b) => ts >= b && ts < b + step);
    if (i < 0) i = ts < buckets[0] ? 0 : buckets.length - 1;
    const mid = Math.min(buckets[i] + step / 2, until);
    cross.setAttribute('x1', x(mid)); cross.setAttribute('x2', x(mid)); cross.setAttribute('visibility', 'visible');
    const rows = totals[i] == null ? [h('div', { class: 'r' }, h('span', { text: 'No samples' }))]
      : groups.map((g, gi) => [g, gi]).filter(([g]) => g.values[i]).reverse()
        .map(([g, gi]) => h('div', { class: 'r' }, h('i', { style: `background:${colors[gi]}` }), h('span', { class: 'lbl', text: g.label.length > 60 ? `${g.label.slice(0, 60)}...` : g.label }), h('b', { text: trim(g.values[i], 2) })));
    const when = new Date(buckets[i] * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    tip.replaceChildren(h('div', { class: 't', text: `${when}  ·  ${totals[i] == null ? '' : `${trim(totals[i], 2)} active sessions`}` }), ...rows);
    tip.hidden = false;
    const px = (x(mid) / W) * box.width;
    tip.style.left = `${Math.min(Math.max(px + 12, 0), box.width - tip.offsetWidth - 4)}px`;
    if (px + 12 + tip.offsetWidth > box.width) tip.style.left = `${Math.max(px - tip.offsetWidth - 12, 0)}px`;
  });
  hit.addEventListener('mouseleave', () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); });
  wrap.append(svg, tip);
  return wrap;
}
