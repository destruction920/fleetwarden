// Tag editing like the big cloud portals: the name and the value are dropdowns you can also type into.
// The name list offers the tag names already used on other servers (with how many servers use them) and a few
// common ones; the value list offers values already used for that name and common values for it.
// Nothing is filled in by itself: the lists are only suggestions.
import { h, icon } from './ui.js';
import { store } from './store.js';

// Suggested names and values ([value, what it means]); a value is one word: no spaces.
const today = () => new Date().toISOString().slice(0, 10);
const COMMON = {
  environment: [['production', ''], ['staging', ''], ['test', ''], ['development', ''], ['dr', 'disaster recovery (standby site)']],
  purpose: [['dr_drill', 'recovery drill'], ['reporting', ''], ['migration', ''], ['backup', ''], ['archive', '']],
  created_on: [[today(), 'today'], ['YYYY-MM-DD', 'a date']],
  owner: [],
  application: [],
  team: [],
  cost_center: [],
  criticality: [['high', ''], ['medium', ''], ['low', '']],
  project: [],
  location: [],
  expires_on: [['YYYY-MM-DD', 'a date']],
};

function used() {
  const names = {};
  (store.servers || []).forEach((s) => Object.entries(s.custom || {}).forEach(([k, v]) => {
    const n = (names[k] = names[k] || { count: 0, values: {} });
    n.count += 1;
    n.values[v] = (n.values[v] || 0) + 1;
  }));
  return names;
}

function nameOptions() {
  const u = used();
  const out = Object.entries(u).sort((a, b) => b[1].count - a[1].count || a[0].localeCompare(b[0]))
    .map(([k, n]) => ({ value: k, note: `used on ${n.count} ${n.count === 1 ? 'server' : 'servers'}` }));
  Object.keys(COMMON).forEach((k) => { if (!u[k]) out.push({ value: k, note: 'common' }); });
  return out;
}

function valueOptions(name) {
  const n = used()[name];
  const out = n ? Object.entries(n.values).sort((a, b) => b[1] - a[1]).map(([v, c]) => ({ value: v, note: `used on ${c} ${c === 1 ? 'server' : 'servers'}` })) : [];
  (COMMON[name] || []).forEach(([v, what]) => {
    if (v === 'YYYY-MM-DD' || out.some((o) => o.value === v)) return;
    out.push({ value: v, note: what || 'common' });
  });
  return out;
}

// One input with a dropdown of suggestions; typing filters it, and any text is allowed.
function combo({ value, placeholder, label, disabled, options }) {
  const input = h('input', { value, placeholder, 'aria-label': label, spellcheck: 'false', autocomplete: 'off', disabled, role: 'combobox', 'aria-expanded': 'false' });
  const list = h('div', { class: 'combo-list', role: 'listbox', hidden: true });
  let active = -1; let shown = [];
  const close = () => { list.hidden = true; input.setAttribute('aria-expanded', 'false'); active = -1; };
  const pick = (v) => { input.value = v; close(); input.dispatchEvent(new Event('change')); input.focus(); };
  const open = (all = false) => {
    if (disabled) return;
    const q = all ? '' : input.value.trim().toLowerCase();
    shown = options().filter((o) => !q || o.value.toLowerCase().includes(q));
    if (!shown.length) { close(); return; }
    list.replaceChildren(...shown.map((o, i) => h('div', { class: `combo-item${i === active ? ' on' : ''}`, role: 'option',
      onmousedown: (e) => { e.preventDefault(); pick(o.value); } }, h('span', { text: o.value }), h('span', { class: 'muted', text: o.note }))));
    list.hidden = false; input.setAttribute('aria-expanded', 'true');
  };
  input.addEventListener('focus', () => open(true));
  input.addEventListener('input', () => { active = -1; open(); });
  input.addEventListener('blur', () => setTimeout(close, 120));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (list.hidden) open(true);
      active = Math.max(0, Math.min(shown.length - 1, active + (e.key === 'ArrowDown' ? 1 : -1)));
      [...list.children].forEach((c, i) => c.classList.toggle('on', i === active));
      if (list.children[active]) list.children[active].scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'Enter' && !list.hidden && active >= 0) { e.preventDefault(); pick(shown[active].value); }
    else if (e.key === 'Escape') close();
  });
  const toggle = h('button', { type: 'button', class: 'combo-btn', tabindex: '-1', 'aria-label': `Show ${label.toLowerCase()} suggestions`, disabled,
    onmousedown: (e) => { e.preventDefault(); if (list.hidden) { input.focus(); open(true); } else close(); } }, icon('chevron', 14));
  return { input, root: h('div', { class: 'combo' }, input, toggle, list) };
}

// One tag line (class "kvedit": its two inputs are the name and the value, in that order).
export function tagLine({ name = '', value = '', disabled = false, onRemove }) {
  const n = combo({ value: name, placeholder: 'Name, e.g. environment', label: 'Tag name', disabled, options: nameOptions });
  const v = combo({ value, placeholder: 'Value, e.g. production', label: 'Tag value', disabled, options: () => valueOptions(n.input.value.trim()) });
  const line = h('div', { class: 'kvedit' }, n.root, v.root,
    disabled ? h('span') : h('button', { type: 'button', class: 'iconbtn', title: 'Remove', 'aria-label': 'Remove tag', style: 'color:var(--muted)', onclick: () => onRemove(line) }, icon('x')));
  return line;
}
