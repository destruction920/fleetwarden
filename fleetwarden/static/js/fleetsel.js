// The fleet selection: the servers every fleet operation works on. Chosen once (by engine, version, status, tag or a
// saved group) and kept in this browser while the person moves between fleet pages. Shown in the dock at the bottom.
import { v1 } from './api.js';
import { dialog, h, icon, remember, toast } from './ui.js';

// replaceChildren, leaving out the parts that are not there (null / false)
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

const KEY = 'fleetwarden.fleetSelection';
let names = new Set();
try { names = new Set(JSON.parse(localStorage.getItem(KEY) || '[]')); } catch (e) { names = new Set(); }
const listeners = new Set();

function save() {
  try { localStorage.setItem(KEY, JSON.stringify([...names])); } catch (e) { /* only a convenience */ }
  listeners.forEach((fn) => { try { fn(); } catch (e) { /* a page that is gone */ } });
}

export const selection = {
  get names() { return [...names].sort(); },
  has: (n) => names.has(n),
  size: () => names.size,
  set(list) { names = new Set(list); save(); },
  add(list) { list.forEach((n) => names.add(n)); save(); },
  remove(list) { list.forEach((n) => names.delete(n)); save(); },
  toggle(n) { if (names.has(n)) names.delete(n); else names.add(n); save(); },
  clear() { names.clear(); save(); },
  // the servers chosen that still exist (a deleted one drops out by itself)
  servers(store) { const known = new Map(store.servers.map((s) => [s.name, s])); return [...names].filter((n) => known.has(n)).sort().map((n) => known.get(n)); },
  onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); },
};

export const major = (s) => {
  const p = String(s.version || '').match(/\d+/g) || [];
  return !p.length ? '' : s.engine.family === 'postgresql' && Number(p[0]) >= 10 ? p[0] : p.slice(0, 2).join('.');
};
const tagsOf = (s) => Object.entries(s.custom || {}).map(([k, v]) => (v ? `${k}: ${v}` : k));
const STATUS = { ready: 'Ready', stopped: 'Stopped', db_down: 'Database down', unreachable: 'Not reachable', unknown: 'Not checked', disabled: 'Excluded', conflict: 'Conflict' };

// ---------------------------------------------------------------- picker: choose servers with filters
export function pickServers(store, onDone) {
  const chosen = new Set(selection.names);
  const f = { q: '', engine: '', version: '', status: '', tag: '' };
  const all = store.servers;
  const engines = [...new Map(all.map((s) => [s.engine.id, s.engine.name])).entries()];
  const versions = [...new Set(all.map((s) => `${s.engine.name} ${major(s)}`.trim()))].sort();
  const tags = [...new Set(all.flatMap(tagsOf))].sort();
  const sel = (label, value, opts, set) => h('select', { 'aria-label': label, onchange: (e) => { set(e.target.value); draw(); } },
    h('option', { value: '', text: label }), opts.map(([v, t]) => h('option', { value: v, text: t, selected: v === value })));
  const rows = h('div', { class: 'pick-list' });
  const count = h('span', { class: 'muted' });
  const shown = () => all.filter((s) => (!f.q || `${s.name} ${s.address}`.toLowerCase().includes(f.q))
    && (!f.engine || s.engine.id === f.engine) && (!f.version || `${s.engine.name} ${major(s)}`.trim() === f.version)
    && (!f.status || s.status === f.status) && (!f.tag || tagsOf(s).includes(f.tag)));
  const filters = h('div', { class: 'pick-filters' },
    h('input', { type: 'search', placeholder: 'Name or address', 'aria-label': 'Filter by name or address', oninput: (e) => { f.q = e.target.value.trim().toLowerCase(); draw(); } }),
    sel('All engines', f.engine, engines, (v) => { f.engine = v; }),
    sel('All versions', f.version, versions.map((v) => [v, v]), (v) => { f.version = v; }),
    sel('All statuses', f.status, Object.entries(STATUS), (v) => { f.status = v; }),
    tags.length ? sel('All tags', f.tag, tags.map((t) => [t, t]), (v) => { f.tag = v; }) : null);
  function draw() {
    const list = shown();
    const allOn = list.length && list.every((s) => chosen.has(s.name));
    put(rows,
      h('label', { class: 'pick-row head' }, h('input', { type: 'checkbox', checked: allOn, onchange: (e) => { list.forEach((s) => (e.target.checked ? chosen.add(s.name) : chosen.delete(s.name))); draw(); } }),
        h('span', { text: `All shown (${list.length})` })),
      ...list.map((s) => h('label', { class: 'pick-row' },
        h('input', { type: 'checkbox', checked: chosen.has(s.name), onchange: (e) => { if (e.target.checked) chosen.add(s.name); else chosen.delete(s.name); count.textContent = `${chosen.size} chosen`; } }),
        h('span', { class: `dot ${s.status}` }), h('strong', { text: s.name }), h('span', { class: 'muted', text: `${s.engine.name} ${s.version || ''}` }),
        h('span', { class: 'pick-tags', text: tagsOf(s).join(' · ') }))));
    count.textContent = `${chosen.size} chosen`;
  }
  draw();
  dialog({
    title: 'Choose servers', wide: true,
    body: h('div', {}, filters, rows),
    actions: (close) => [count, h('span', { style: 'flex:1' }),
      h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: 'Use these servers', onclick: () => { selection.set([...chosen]); close(); if (onDone) onDone(); } })],
  });
}

// ---------------------------------------------------------------- what to do with the selection
// The Board's command bar: each opens its page ready to go - the action chosen (and its readiness list shown),
// or the right tab.
export function goNext(key, navigate, store) {
  const auto = () => { try { sessionStorage.setItem('fleetwarden.autoPreview', '1'); } catch (e) { /* only a convenience */ } };
  if (['start', 'stop', 'restart', 'reload'].includes(key)) { remember('fleetwarden.fleetAction', key); auto(); navigate('#/fleet/actions', true); }
  else if (key === 'control') { remember('fleetwarden.fleetAction', 'restart'); navigate('#/fleet/actions', true); }
  else if (key === 'health') { remember('fleetwarden.fleetAction', 'health'); auto(); navigate('#/fleet/actions', true); }
  else if (key === 'updates') { remember('fleetwarden.fleetAction', 'updates'); navigate('#/fleet/actions', true); }
  else if (key === 'compare' || key === 'change') { remember('fleetwarden.paramsTab', key); navigate('#/fleet/parameters', true); }
  else if (key === 'sql') navigate('#/fleet/sql');
  else if (key === 'group') saveAsGroup();
}
export async function saveAsGroup(after) {
  const name = h('input', { type: 'text', placeholder: 'For example: DR drill, prod PostgreSQL 16', 'aria-label': 'Group name', maxlength: 60 });
  dialog({
    title: 'Save as a group',
    body: h('div', {}, h('p', { class: 'muted', style: 'margin-top:0', text: `${selection.size()} servers: ${selection.names.join(', ')}. Everyone using the portal can pick the group.` }), name),
    actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: 'Save', onclick: async () => {
        try { await v1.createFleetGroup({ name: name.value, servers: selection.names }); toast('Group saved.', 'ok'); close(); if (after) after(); } catch (e) { toast(e.message, 'bad'); }
      } })],
  });
}
// ---------------------------------------------------------------- the dock
export function buildDock(store, navigate) {
  const host = h('div', { class: 'dock', role: 'region', 'aria-label': 'Selected servers' });
  let groups = []; let mayChange = false;
  const loadGroups = async () => { try { const r = await v1.fleetGroups(); groups = r.groups; mayChange = r.may_change; } catch (e) { groups = []; } };
  const menu = h('div', { class: 'dock-menu', hidden: true });
  document.addEventListener('click', (e) => { if (!e.target.closest('.dock-groups')) menu.hidden = true; });

  const saveAs = () => saveAsGroup(loadGroups);

  function draw() {
    const list = selection.servers(store);
    const engines = [...new Set(list.map((s) => s.engine.name))];
    const shown = list.slice(0, 3);
    put(menu,
      ...(groups.length ? groups.map((g) => h('button', { type: 'button', onclick: () => { selection.set(g.servers); menu.hidden = true; } },
        icon('list', 14), h('span', { text: g.name }), h('span', { class: 'muted', text: `${g.servers.length}` }))) : [h('div', { class: 'muted', style: 'padding:8px 10px', text: 'No saved groups yet.' })]),
      h('div', { class: 'sep' }),
      mayChange && list.length ? h('button', { type: 'button', onclick: () => { menu.hidden = true; saveAs(); } }, icon('plus', 14), 'Save selection as group') : null,
      h('button', { type: 'button', onclick: () => { menu.hidden = true; navigate('#/fleet/groups'); } }, icon('settings', 14), 'Manage groups'));
    put(host,
      h('div', { class: 'dock-count' }, h('b', { text: String(list.length) }), h('span', { text: list.length === 1 ? 'server selected' : 'servers selected' })),
      h('div', { class: 'dock-chips' }, shown.map((s) => h('span', { class: 'chip dock-chip' }, h('span', { class: `dot ${s.status}` }), s.name,
        h('button', { type: 'button', 'aria-label': `Remove ${s.name}`, onclick: () => selection.remove([s.name]) }, icon('x', 11)))),
      list.length > shown.length ? h('span', { class: 'muted', text: `+${list.length - shown.length} more` }) : null,
      !list.length ? h('span', { class: 'muted', text: 'Choose the servers to work on.' }) : null),
      engines.length > 1 ? h('span', { class: 'chip warn', title: 'Parameters are compared and changed per engine', text: `${engines.length} engines` }) : null,
      h('span', { style: 'flex:1' }),
      h('div', { class: 'dock-groups' }, h('button', { class: 'btn', type: 'button', onclick: async (e) => { e.stopPropagation(); await loadGroups(); draw(); menu.hidden = false; } }, icon('list', 14), 'Groups'), menu),
      h('button', { class: 'btn primary', type: 'button', onclick: () => pickServers(store) }, icon('plus', 14), 'Choose servers'),
      list.length ? h('button', { class: 'btn', type: 'button', title: 'Clear the selection', onclick: () => selection.clear() }, 'Clear') : null);
  }
  selection.onChange(draw);
  loadGroups().then(draw);
  draw();
  return host;
}
