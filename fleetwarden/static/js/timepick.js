// The time picker of the monitoring pages, as in a cloud portal: one button ("Last 24 hours · Automatic") that opens
// a panel with the time range (presets or a custom start and end) and the time granularity (how much time one point
// of a chart covers). A granularity that would give too many points for the range is greyed out. Each page keeps
// the person's choice in this browser.
import { h, icon, remember, remembered, toast } from './ui.js';

export const RANGES = [['30m', 'Last 30 minutes', 1800], ['1h', 'Last hour', 3600], ['4h', 'Last 4 hours', 14400], ['12h', 'Last 12 hours', 43200],
  ['24h', 'Last 24 hours', 86400], ['48h', 'Last 48 hours', 172800], ['3d', 'Last 3 days', 259200], ['7d', 'Last 7 days', 604800], ['30d', 'Last 30 days', 2592000]];
export const GRAINS = [['auto', 'Automatic'], [60, '1 minute'], [300, '5 minutes'], [900, '15 minutes'], [1800, '30 minutes'], [3600, '1 hour'],
  [21600, '6 hours'], [43200, '12 hours'], [86400, '1 day']];
const MAX_POINTS = 1500;
const toInput = (ts) => new Date((ts - new Date().getTimezoneOffset() * 60) * 1000).toISOString().slice(0, 16);
const fromInput = (v) => Math.floor(new Date(v).getTime() / 1000);
const short = (ts) => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });

/**
 * key: where the choice is kept; def: the starting range key; onChange(window) after Apply.
 * -> { el, get() -> {since, until, step|null, live, label} }   (live: a preset, so "now" moves with time)
 */
export function timePicker({ key, def = '1h', onChange, ranges = RANGES }) {
  let st = remembered(`fleetwarden.time.${key}`, null) || { range: def, grain: 'auto' };
  if (st.range !== 'custom' && !ranges.some(([k]) => k === st.range)) st = { range: def, grain: 'auto' };
  const span = (s) => (s.range === 'custom' ? (s.until - s.since) : ranges.find(([k]) => k === s.range)[2]);
  const grainLabel = (g) => (GRAINS.find(([v]) => v === g) || GRAINS[0])[1];
  const label = () => `${st.range === 'custom' ? `${short(st.since)} – ${short(st.until)}` : ranges.find(([k]) => k === st.range)[1]} · ${grainLabel(st.grain)}`;
  const btn = h('button', { type: 'button', class: 'tp-btn', 'aria-haspopup': 'dialog' });
  const panel = h('div', { class: 'tp-panel', hidden: true, role: 'dialog', 'aria-label': 'Time range' });
  const el = h('div', { class: 'tp' }, btn, panel);
  const drawBtn = () => btn.replaceChildren(icon('chart', 14), h('span', { text: label() }), icon('chevron', 12));
  drawBtn();

  function open() {
    let draft = { ...st };
    if (draft.range !== 'custom') { const now = Math.floor(Date.now() / 1000); draft.since = now - span(draft); draft.until = now; }
    const from = h('input', { type: 'datetime-local', 'aria-label': 'Start', value: toInput(draft.since) });
    const to = h('input', { type: 'datetime-local', 'aria-label': 'End', value: toInput(draft.until) });
    const grain = h('select', { 'aria-label': 'Time granularity' });
    const draftSpan = () => (draft.range === 'custom' ? Math.max(60, fromInput(to.value) - fromInput(from.value)) : span(draft));
    const drawGrains = () => grain.replaceChildren(...GRAINS.map(([v, t]) => {
      const pts = v === 'auto' ? 0 : draftSpan() / v;
      const off = v !== 'auto' && (pts > MAX_POINTS || pts < 2);
      if (off && draft.grain === v) draft.grain = 'auto';
      return h('option', { value: String(v), text: off ? `${t} (${pts > MAX_POINTS ? 'too many points' : 'too few points'})` : t, disabled: off, selected: String(draft.grain) === String(v) });
    }));
    grain.addEventListener('change', () => { draft.grain = grain.value === 'auto' ? 'auto' : Number(grain.value); });
    const custom = h('div', { class: 'tp-custom' }, h('label', {}, h('span', { text: 'Start' }), from), h('label', {}, h('span', { text: 'End' }), to));
    const list = h('div', { class: 'tp-ranges', role: 'radiogroup' });
    const drawList = () => {
      list.replaceChildren(...[...ranges.map(([k, t]) => [k, t]), ['custom', 'Custom']].map(([k, t]) => h('label', { class: `tp-r${draft.range === k ? ' on' : ''}` },
        h('input', { type: 'radio', name: `tp-${key}`, checked: draft.range === k, onchange: () => { draft.range = k; drawList(); drawGrains(); } }), t)));
      custom.hidden = draft.range !== 'custom';
    };
    [from, to].forEach((x) => x.addEventListener('change', drawGrains));
    drawList(); drawGrains();
    panel.replaceChildren(
      h('div', { class: 'tp-cols' },
        h('div', {}, h('div', { class: 'tp-h', text: 'Time range' }), list, custom),
        h('div', {}, h('div', { class: 'tp-h', text: 'Time granularity' }), grain,
          h('p', { class: 'muted tp-note', text: 'How much time one point covers. Automatic picks it from the range.' }))),
      h('div', { class: 'tp-foot' },
        h('button', { class: 'btn primary', type: 'button', text: 'Apply', onclick: () => {
          if (draft.range === 'custom') {
            const a = fromInput(from.value); const b = fromInput(to.value);
            if (!a || !b || b <= a) { toast('Choose a start before the end.', 'bad'); return; }
            if (b - a > 31 * 86400) { toast('Choose a range of up to 31 days.', 'bad'); return; }
            draft.since = a; draft.until = b;
          }
          st = { range: draft.range, grain: draft.grain, ...(draft.range === 'custom' ? { since: draft.since, until: draft.until } : {}) };
          remember(`fleetwarden.time.${key}`, st);
          close(); drawBtn(); if (onChange) onChange(get());
        } }),
        h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: () => close() })));
    panel.hidden = false;
    panel.style.left = '0px';                       // kept inside the window, also near its right edge
    const r = panel.getBoundingClientRect();
    if (r.right > window.innerWidth - 12) panel.style.left = `${Math.min(0, window.innerWidth - 12 - r.right)}px`;
    setTimeout(() => document.addEventListener('mousedown', outside), 0);
  }
  const outside = (e) => { if (!el.contains(e.target)) close(); };
  function close() { panel.hidden = true; document.removeEventListener('mousedown', outside); }
  btn.addEventListener('click', () => (panel.hidden ? open() : close()));
  el.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });

  function get() {
    const now = Math.floor(Date.now() / 1000);
    const since = st.range === 'custom' ? st.since : now - span(st);
    const until = st.range === 'custom' ? st.until : now;
    return { since, until, step: st.grain === 'auto' ? null : st.grain, live: st.range !== 'custom', label: label(), range: st.range };
  }
  return { el, get };
}
