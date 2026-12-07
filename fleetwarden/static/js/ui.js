// Small UI kit: safe DOM builder, icons, dialogs, toasts, formatting.
// Text is always set through textContent, so server data can never inject markup.

export function h(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'value') node.value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'hidden' || k === 'open') node[k] = !!v;
    else node.setAttribute(k, v === true ? '' : v);
  }
  append(node, kids);
  return node;
}

function append(node, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    node.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

export function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }
export function mount(node, ...kids) { clear(node); append(node, kids); return node; }

const PATHS = {
  disk: '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><circle cx="16" cy="15" r="1"/>',
  chart: '<path d="M3 3v18h18"/><path d="M7 15l4-5 3 3 5-7"/>', tag: '<path d="M20 12l-8 8-9-9V3h8z"/><circle cx="7.5" cy="7.5" r="1.2"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>', plug: '<path d="M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h8"/>', wrench: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18v3h3l6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-2.4z"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="M10.8 12.2L20 3M16 7l3 3"/>',
  home: '<path d="M3 11l9-8 9 8"/><path d="M5 10v10h5v-6h4v6h5V10"/>',
  server: '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.01M7 17.5h.01"/>',
  db: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
  pulse: '<path d="M3 12h4l3-8 4 16 3-8h4"/>', edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>', search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>', settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 0 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 0 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 0 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 0 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  out: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>', user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  warn: '<path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0zM12 9v4M12 17h.01"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>', check: '<path d="M20 6L9 17l-5-5"/>',
  x: '<path d="M18 6L6 18M6 6l12 12"/>',
  disc: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/><path d="M12 6.5a5.5 5.5 0 0 0-5.5 5.5"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  fleet: '<circle cx="5" cy="6" r="2.2"/><circle cx="19" cy="6" r="2.2"/><circle cx="12" cy="18" r="2.2"/><path d="M7.2 6h9.6M6.2 8l4.7 8M17.8 8l-4.7 8"/>',
  compare: '<path d="M9 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h4M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M12 2v20"/>', power: '<path d="M18.4 6.6a9 9 0 1 1-12.8 0M12 2v10"/>', external: '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14L21 3"/>',
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>', undo: '<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-15-6.7L3 13"/>', chevron: '<path d="M9 6l6 6-6 6"/>', gauge: '<path d="M3.5 17a9 9 0 1 1 17 0"/><path d="M12 14l4.5-4.5"/><circle cx="12" cy="14" r="1.2"/>', mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>', bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/>', users: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"/>',
};
export function icon(name, size = 16) {
  const wrap = document.createElement('span');
  wrap.style.display = 'inline-flex';
  wrap.innerHTML = `<svg class="i" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${PATHS[name] || ''}</svg>`;
  return wrap.firstChild;
}

// ---------------------------------------------------------------- toasts
let toastHost;
export function toast(message, kind = 'info', ms = 4500) {
  if (!toastHost) { toastHost = h('div', { class: 'toasts', role: 'status', 'aria-live': 'polite' }); document.body.appendChild(toastHost); }
  const node = h('div', { class: `toast ${kind}` }, icon(kind === 'bad' ? 'warn' : kind === 'ok' ? 'check' : 'info'), h('div', { text: message }));
  toastHost.appendChild(node);
  setTimeout(() => node.remove(), ms);
}

// ---------------------------------------------------------------- dialogs
export function dialog({ title, body, actions, wide = false }) {
  const previous = document.activeElement;
  const overlay = h('div', { class: 'overlay', role: 'dialog', 'aria-modal': 'true', 'aria-label': title });
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey); if (previous && previous.focus) previous.focus(); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  overlay.appendChild(h('div', { class: wide ? 'dialog wide' : 'dialog' }, h('h2', { text: title }), h('div', { class: 'body' }, body), h('div', { class: 'foot' }, actions(close))));
  document.body.appendChild(overlay);
  const first = overlay.querySelector('input,select,button.primary,button.danger');
  if (first) first.focus();
  return close;
}

export function confirmDialog({ title, message, confirmLabel = 'Confirm', danger = false }) {
  return new Promise((resolve) => {
    dialog({
      title, body: h('p', { text: message, style: 'margin:0' }),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(false); } }),
        h('button', { class: `btn ${danger ? 'danger' : 'primary'}`, text: confirmLabel, onclick: () => { close(); resolve(true); } }),
      ],
    });
  });
}

// ------------------------------------------------------------ formatting
const STATUS = { ready: 'Ready', stopped: 'Stopped', db_down: 'Database down', conflict: 'Conflict', unreachable: 'Not reachable', unknown: 'Not checked', disabled: 'Excluded' };
export function statusBadge(status) {
  return h('span', { class: 'badge' }, h('span', { class: `dot ${status}` }), STATUS[status] || status);
}
export function statusLabel(status) { return STATUS[status] || status; }

export function relTime(ts) {
  if (!ts) return 'never';
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

export function setTitle(text) { document.title = text ? `${text} - ${state.productName}` : state.productName; }
export const state = { productName: 'FleetWarden' };

export function skeletonRows(n = 4) { return h('div', { style: 'display:grid;gap:12px;padding:16px' }, Array.from({ length: n }, () => h('div', { class: 'skeleton' }))); }

// A panel that slides in from the right over the page, like a cloud portal's context pane (Upgrade, ...).
// -> { close, setBody(node), setFooter(nodes) }. Escape or a click on the dimmed page closes it.
export function sidePane({ title, subtitle = '', body = null, footer = [], width = 560, onClose = null }) {
  const previous = document.activeElement;
  const bodyEl = h('div', { class: 'spane-body' }, body);
  const footEl = h('div', { class: 'spane-foot' }, footer);
  const pane = h('aside', { class: 'spane', role: 'dialog', 'aria-modal': 'true', 'aria-label': title, style: `--spane-w:${width}px` },
    h('div', { class: 'spane-head' }, h('div', {}, h('h2', { text: title }), subtitle ? h('div', { class: 'muted', text: subtitle }) : null),
      h('button', { class: 'iconbtn', type: 'button', 'aria-label': 'Close', title: 'Close', onclick: () => close() }, icon('x'))),
    bodyEl, footEl);
  const shade = h('div', { class: 'spane-shade', onclick: () => close() });
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  function close() {
    pane.remove(); shade.remove(); document.removeEventListener('keydown', onKey);
    if (previous && previous.focus) previous.focus();
    if (onClose) onClose();
  }
  document.addEventListener('keydown', onKey);
  document.body.append(shade, pane);
  requestAnimationFrame(() => { pane.classList.add('open'); shade.classList.add('open'); });
  return { close, setBody: (n) => bodyEl.replaceChildren(...[].concat(n).filter(Boolean)), setFooter: (n) => footEl.replaceChildren(...[].concat(n).filter(Boolean)) };
}


// A view kept while its page is open (a section the person switched away from) still counts as shown: its timers and
// reads go on, so it is current when it is shown again. Kept views carry `keptBy` (anything with isConnected).
export function isLive(el) {
  if (!el) return false;
  if (el.isConnected) return true;
  let n = el;
  while (n.parentNode) n = n.parentNode;
  return !!(n.keptBy && n.keptBy.isConnected);
}

// Small choices a viewer makes again and again (a time range): kept in this browser only.
export function remembered(key, fallback) {
  try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; }
}
export function remember(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* only a convenience */ }
}

// A row of buttons picking one value, e.g. a time range: options [[value, label], ...].
export function segPicker(options, value, onChange, label = 'Time range', small = false) {
  const el = h('div', { class: `seg${small ? ' sm' : ''}`, role: 'group', 'aria-label': label });
  let current = value;
  const draw = () => el.replaceChildren(...options.map(([v, t]) => h('button', {
    type: 'button', class: v === current ? 'on' : '', text: t, 'aria-pressed': String(v === current),
    onclick: () => { if (v === current) return; current = v; draw(); onChange(v); },
  })));
  draw();
  return el;
}
