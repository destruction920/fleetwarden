// The fleet Board: every server at a glance, filtered, grouped and laid out the way the viewer wants.
//   Views     - saved filters + grouping + layout, shared by everyone (as in a ticket portal); "All servers" resets
//   Quick row - status counts and the saved server groups: one click filters to them
//   Filters   - search, and a drop-down per field (engine, version, status, group, every tag such as env or team)
//   Group by  - engine, version, status, group or a tag: one section per value, each can be selected at once
//   Layout    - tiles, list, or records (a cover-flow shelf, as on an iPod)
// Tiles and rows glide to their new places when the filter, grouping or layout changes (unless the viewer asked the
// system for less motion). Clicking a tile, row or record selects it for fleet operations; only the name opens it.
import { v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, remember, remembered, toast } from '../ui.js';
import { card, cmd, divider, empty, pageHeader } from '../layout.js';
import { goNext, major, selection } from '../fleetsel.js';
import { showPending } from '../pending.js';

export const STATUS = { ready: 'Ready', stopped: 'Stopped', db_down: 'Database down', unreachable: 'Not reachable', unknown: 'Not checked', disabled: 'Excluded', conflict: 'Conflict' };
const FLAGS = { pending: 'Pending changes', updates: 'Update available' };
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const natural = (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
const calm = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const hasUpdate = (s) => !!(s.updates && (s.updates.major || s.updates.minor));
const engineKey = (s) => s.engine.id || s.engine.family || s.engine.name || 'other';

const FILTER_KEYS = ['engine', 'version', 'status', 'group'];
const blank = () => ({ layout: 'tiles', groupBy: '', q: '', filters: { engine: [], version: [], status: [], group: [], tags: {} } });
// the same spec always looks the same (sorted lists, no empty tag lists): to see whether a view was changed
function normalize(spec) {
  const b = blank(); const s = spec && typeof spec === 'object' ? spec : {}; const f = s.filters || {};
  const list = (v) => (Array.isArray(v) ? [...new Set(v.map(String))].sort() : []);
  const tags = {};
  Object.keys(f.tags || {}).sort().forEach((k) => { const v = list(f.tags[k]); if (v.length) tags[k] = v; });
  return { layout: ['tiles', 'list', 'records'].includes(s.layout) ? s.layout : b.layout, groupBy: typeof s.groupBy === 'string' ? s.groupBy : '',
    q: typeof s.q === 'string' ? s.q : '', filters: { ...Object.fromEntries(FILTER_KEYS.map((k) => [k, list(f[k])])), tags } };
}
const same = (a, b) => JSON.stringify(normalize(a)) === JSON.stringify(normalize(b));

export async function renderFleetBoard({ store, navigate }) {
  await store.refreshServers();
  let st = normalize(remembered('fleetwarden.board', blank()));
  let activeView = remembered('fleetwarden.boardView', '');
  let groups = []; let views = []; let me = ''; let mayManage = false;
  let openFacet = '';                         // the filter drop-down that is open
  const collapsed = new Set();                // sections folded away (this visit only)
  const addedTags = new Set();                // tag filters brought into the bar (the others wait behind "+ Tag filter")
  const GROUPS_SHOWN = 3;                     // group chips in the quick row; the rest in "More groups"
  const flowAt = new Map();                   // records: which record is in front, per section
  const save = () => { remember('fleetwarden.board', st); remember('fleetwarden.boardView', activeView); };
  const changed = (fn) => { fn(); save(); drawAll(); };

  async function loadLists() {
    try { groups = (await v1.fleetGroups()).groups; } catch (e) { groups = []; }
    try { const r = await v1.fleetViews(); views = r.views; me = r.user; mayManage = r.may_manage; } catch (e) { views = []; }
    if (activeView && !views.some((v) => v.id === activeView)) activeView = '';
  }
  await loadLists();

  // ---- what each server is, for filtering and grouping
  const tagKeys = () => [...new Set(store.servers.flatMap((s) => Object.keys(s.custom || {})))].sort(natural);
  const tagValue = (s, k) => (k in (s.custom || {}) ? (String(s.custom[k]) || '(set)') : null);
  function valuesOf(s, facet) {
    if (facet === 'engine') return [s.engine.name];
    if (facet === 'version') return [`${s.engine.name} ${major(s) || '?'}`];
    if (facet === 'status') return [s.status, s.pending ? 'pending' : null, hasUpdate(s) ? 'updates' : null].filter(Boolean);
    if (facet === 'group') return groups.filter((g) => g.servers.includes(s.name)).map((g) => g.id);
    if (facet.startsWith('tag:')) { const v = tagValue(s, facet.slice(4)); return v === null ? [] : [v]; }
    return [];
  }
  const chosenOf = (facet) => (facet.startsWith('tag:') ? st.filters.tags[facet.slice(4)] || [] : st.filters[facet] || []);
  function setChosen(facet, list) {
    if (facet.startsWith('tag:')) { const k = facet.slice(4); if (list.length) st.filters.tags[k] = list; else delete st.filters.tags[k]; } else st.filters[facet] = list;
  }
  const facets = () => [...FILTER_KEYS, ...tagKeys().map((k) => `tag:${k}`)];
  const textOf = (s) => `${s.name} ${s.address} ${s.engine.name} ${s.version} ${Object.entries(s.custom || {}).flat().join(' ')}`.toLowerCase();
  function matches(s, except = '') {
    const q = st.q.trim().toLowerCase();
    if (q && !textOf(s).includes(q)) return false;
    return facets().every((f) => {
      if (f === except) return true;
      const want = chosenOf(f);
      return !want.length || valuesOf(s, f).some((v) => want.includes(v));
    });
  }
  const shown = () => store.servers.filter((s) => matches(s));
  const facetLabel = (facet) => ({ engine: 'Engine', version: 'Version', status: 'Status', group: 'Group' }[facet] || facet.slice(4));
  function valueLabel(facet, v) {
    if (facet === 'status') return STATUS[v] || FLAGS[v] || v;
    if (facet === 'group') return groups.find((g) => g.id === v)?.name || '(deleted group)';
    return v;
  }
  function options(facet) {                   // every value seen, with how many servers it would show
    const base = store.servers.filter((s) => matches(s, facet));
    const seen = new Map();
    store.servers.forEach((s) => valuesOf(s, facet).forEach((v) => seen.set(v, 0)));
    if (facet === 'group') groups.forEach((g) => seen.set(g.id, 0));
    base.forEach((s) => valuesOf(s, facet).forEach((v) => seen.set(v, (seen.get(v) || 0) + 1)));
    chosenOf(facet).forEach((v) => { if (!seen.has(v)) seen.set(v, 0); });
    const order = facet === 'status' ? [...Object.keys(STATUS), ...Object.keys(FLAGS)] : null;
    return [...seen.entries()].sort((a, b) => (order ? order.indexOf(a[0]) - order.indexOf(b[0]) : natural(valueLabel(facet, a[0]), valueLabel(facet, b[0]))));
  }

  // ---- the command bar (acts on the selection)
  const bar = h('div', { class: 'cmdbar fleet-bar' });
  function drawBar() {
    const n = selection.servers(store).length;
    const c = (label, ic, k, kind) => cmd(label, ic, () => goNext(k, navigate, store), { disabled: !n, kind, title: n ? '' : 'Select servers first: click their tiles' });
    put(bar, c('Start', 'power', 'start'), c('Stop', 'x', 'stop', 'danger'), c('Restart', 'refresh', 'restart'), c('Reload', 'refresh', 'reload'), divider(),
      c('Check updates', 'up', 'updates'), divider(),
      c('Compare', 'compare', 'compare'), c('Set parameter', 'settings', 'change'), divider(),
      moreMenu(n, [store.canAnywhere('sql.read') ? ['Run a query', 'db', 'sql'] : null, ['Save as a group', 'list', 'group']].filter(Boolean)),
      h('span', { class: 'grow' }), refreshBtn, refreshedNote);
  }
  // Refresh: every included server is checked again in the background (reachable, database answering); the board
  // follows the results, and the groups and saved views are read again
  let refreshing = false; let refreshedAt = Date.now();
  const refreshedNote = h('span', { class: 'muted small refreshed' });
  const refreshBtn = cmd('Refresh', 'refresh', () => refresh(), { title: 'Check every included server again, and read the groups and saved views again' });
  refreshBtn.classList.add('refresh-cmd');
  const stamp = () => { refreshedNote.textContent = `Updated ${new Date(refreshedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`; };
  async function refresh(quiet = false) {
    if (refreshing) return;
    refreshing = true; refreshBtn.disabled = true; refreshBtn.classList.add('busy');
    try {
      if (!quiet) await Promise.allSettled(store.servers.filter((s) => s.enabled).map((s) => v1.healthCheck(s.name, true)));
      await Promise.all([store.refreshServers(), loadLists()]);
      if (content.isConnected || !quiet) drawAll();
      for (let i = 0; !quiet && i < 90 && store.servers.some((s) => s.checking) && content.isConnected; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        await store.refreshServers(); drawAll();
      }
      refreshedAt = Date.now();
      if (!quiet) toast('Up to date.', 'ok', 1800);
    } catch (e) { if (!quiet) toast(`Could not refresh: ${e.message}`, 'bad'); }
    finally { refreshing = false; refreshBtn.disabled = false; refreshBtn.classList.remove('busy'); stamp(); }
  }
  stamp();
  function moreMenu(n, items) {
    const menu = h('div', { class: 'cmd-menu', hidden: true, role: 'menu' }, items.map(([label, ic, k]) => h('button', { type: 'button', role: 'menuitem',
      onclick: () => { close(); goNext(k, navigate, store); } }, icon(ic, 14), label)));
    const close = () => { menu.hidden = true; document.removeEventListener('click', close); };
    const btn = cmd('More', 'chevron', (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; if (menu.hidden) close(); else document.addEventListener('click', close); },
      { disabled: !n, title: n ? '' : 'Select servers first: click their tiles' });
    return h('span', { class: 'cmd-more' }, btn, menu);
  }

  // ---- saved views (tabs)
  const viewsBar = h('div', { class: 'views-bar', role: 'tablist', 'aria-label': 'Saved views' });
  const mayEdit = (v) => v.by === me || mayManage;
  function drawViews() {
    const active = views.find((v) => v.id === activeView);
    const dirty = active ? !same(st, active.spec) : !same(st, blank());
    const tab = (label, on, onclick, extra) => h('div', { class: `view-tab${on ? ' on' : ''}` },
      h('button', { type: 'button', role: 'tab', 'aria-selected': String(on), onclick }, label), extra || null);
    put(viewsBar,
      tab(h('span', {}, icon('grid', 13), ' All servers'), !active && !dirty, () => changed(() => { st = blank(); activeView = ''; })),
      views.map((v) => tab(h('span', { title: `Saved by ${v.by || 'someone'}` }, v.name, v.id === activeView && dirty ? h('span', { class: 'view-dirty', title: 'Changed since it was saved', text: ' •' }) : null),
        v.id === activeView, () => changed(() => { st = normalize(v.spec); activeView = v.id; }),
        v.id === activeView && mayEdit(v) ? h('button', { type: 'button', class: 'view-x', title: `Delete the view "${v.name}"`, 'aria-label': `Delete the view ${v.name}`, onclick: () => removeView(v) }, icon('x', 11)) : null)),
      h('span', { class: 'grow' }),
      active && dirty && mayEdit(active) ? h('button', { class: 'btn sm', type: 'button', onclick: () => updateView(active) }, icon('check', 13), `Save changes to "${active.name}"`) : null,
      dirty ? h('button', { class: `btn sm${active && mayEdit(active) ? '' : ' primary'}`, type: 'button', onclick: newView }, icon('plus', 13), active ? 'Save as a new view' : 'Save view') : null);
  }
  function describeSpec(spec) {
    const parts = [];
    if (spec.q) parts.push(`search "${spec.q}"`);
    facets().forEach((f) => { const c = (f.startsWith('tag:') ? spec.filters.tags[f.slice(4)] : spec.filters[f]) || []; if (c.length) parts.push(`${facetLabel(f)}: ${c.map((v) => valueLabel(f, v)).join(' or ')}`); });
    if (spec.groupBy) parts.push(`grouped by ${groupByLabel(spec.groupBy).toLowerCase()}`);
    parts.push(`${spec.layout} layout`);
    return parts.join(' · ');
  }
  function newView() {
    const name = h('input', { type: 'text', maxlength: 60, placeholder: 'For example: Production PostgreSQL', 'aria-label': 'View name' });
    dialog({ title: 'Save view', body: h('div', {}, h('p', { class: 'muted', style: 'margin-top:0', text: `${describeSpec(st)}. Everyone using the portal sees the view; the servers in it follow the filters.` }), name),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }), h('button', { class: 'btn primary', text: 'Save', onclick: async () => {
        try { const r = await v1.saveFleetView({ name: name.value, spec: st }); views.push(r.view); views.sort((a, b) => natural(a.name, b.name)); activeView = r.view.id; save(); drawViews(); close(); toast('View saved.', 'ok'); } catch (e) { toast(e.message, 'bad'); }
      } })] });
    setTimeout(() => name.focus(), 50);
  }
  async function updateView(v) {
    try { const r = await v1.updateFleetView(v.id, { name: v.name, spec: st }); Object.assign(v, r.view); drawViews(); toast(`"${v.name}" saved.`, 'ok'); } catch (e) { toast(e.message, 'bad'); }
  }
  async function removeView(v) {
    if (!await confirmDialog({ title: 'Delete view', message: `Delete the view "${v.name}" for everyone? The servers are not touched.`, confirmLabel: 'Delete', danger: true })) return;
    try { await v1.deleteFleetView(v.id); views = views.filter((x) => x.id !== v.id); if (activeView === v.id) activeView = ''; save(); drawViews(); toast('View deleted.', 'ok'); } catch (e) { toast(e.message, 'bad'); }
  }

  // ---- quick row: status and groups, one click each
  const quick = h('div', { class: 'board-strip' });
  function only(facet, v) { changed(() => { const c = chosenOf(facet); setChosen(facet, c.length === 1 && c[0] === v ? [] : [v]); }); }
  function drawQuick() {
    const count = (facet, v) => store.servers.filter((s) => valuesOf(s, facet).includes(v)).length;
    const on = (facet, v) => { const c = chosenOf(facet); return c.length === 1 && c[0] === v; };
    const stat = (v, label, kind, dot) => { const n = count('status', v); return n ? h('button', { type: 'button', class: `board-stat ${kind || v}${on('status', v) ? ' on' : ''}`, onclick: () => only('status', v) },
      dot ? h('span', { class: `dot ${v}` }) : null, h('b', { text: String(n) }), label) : null; };
    put(quick,
      Object.keys(STATUS).map((k) => stat(k, STATUS[k], k, true)),
      stat('pending', 'Pending changes', 'warn'), stat('updates', 'Updates available', 'upd'),
      groups.length ? h('span', { class: 'quick-sep', 'aria-hidden': 'true' }) : null,
      groups.length ? h('span', { class: 'quick-label', text: 'Groups' }) : null,
      shortGroups().map((g) => groupChip(g, on('group', g.id))),
      groups.length > GROUPS_SHOWN ? moreGroups() : null,
      h('a', { class: 'linkbtn quick-manage', href: '#/fleet/groups', text: groups.length ? 'Manage groups' : 'Create a group' }));
  }
  const groupChip = (g, on) => h('button', { type: 'button', class: `board-stat grp${on ? ' on' : ''}`, title: `${g.servers.join(', ')}\nClick to show only this group`, onclick: () => only('group', g.id) },
    icon('list', 13), h('span', { class: 'grp-name', text: g.name }), h('b', { class: 'small', text: String(g.servers.length) }));
  // the chosen groups first, then the others by name, up to GROUPS_SHOWN
  const shortGroups = () => [...groups.filter((g) => chosenOf('group').includes(g.id)), ...groups.filter((g) => !chosenOf('group').includes(g.id))].slice(0, GROUPS_SHOWN);
  let groupQuery = '';
  function moreGroups() {
    const rest = groups.length - shortGroups().length;
    const btn = h('button', { type: 'button', class: 'board-stat grp more', 'aria-haspopup': 'listbox', 'aria-expanded': String(openFacet === 'more-groups'),
      onclick: (e) => { e.stopPropagation(); openFacet = openFacet === 'more-groups' ? '' : 'more-groups'; groupQuery = ''; drawQuick(); drawFilters(); } },
    h('span', { text: `More groups (${rest})` }), icon('chevron', 12));
    if (openFacet !== 'more-groups') return h('span', { class: 'fb' }, btn);
    const list = h('div', { class: 'fb-list' });
    const fill = () => {
      const ql = groupQuery.toLowerCase();
      const c = chosenOf('group');
      put(list, groups.filter((g) => !ql || g.name.toLowerCase().includes(ql)).map((g) => h('label', { class: 'fb-opt' },
        h('input', { type: 'checkbox', checked: c.includes(g.id), onchange: (e) => { setChosen('group', e.target.checked ? [...chosenOf('group'), g.id] : chosenOf('group').filter((x) => x !== g.id)); save(); drawViews(); drawFilters(); drawContent(); fill(); } }),
        h('span', { class: 'grow', text: g.name }), h('span', { class: 'muted small', text: String(g.servers.length) }))));
    };
    fill();
    const find = h('input', { type: 'search', class: 'fb-find', placeholder: 'Find a group', 'aria-label': 'Find a group', oninput: (e) => { groupQuery = e.target.value; fill(); } });
    setTimeout(() => find.focus(), 0);
    return h('span', { class: 'fb' }, btn, h('div', { class: 'fb-pop', onclick: (e) => e.stopPropagation() }, find, list));
  }

  // ---- filters, grouping, layout
  const filterBar = h('div', { class: 'filter-bar' });
  const qInput = h('input', { type: 'search', class: 'fb-search', placeholder: 'Search name, address, version or tag', 'aria-label': 'Search servers', value: st.q,
    oninput: () => { st.q = qInput.value; activeChangedSoft(); } });
  let qTimer = null;
  function activeChangedSoft() { save(); clearTimeout(qTimer); qTimer = setTimeout(() => { drawViews(); drawFilters(); drawContent(); }, 120); }
  const groupByLabel = (g) => (!g ? 'Nothing' : g.startsWith('tag:') ? g.slice(4) : facetLabel(g));
  function facetButton(facet) {
    const c = chosenOf(facet);
    const label = facetLabel(facet);
    const text = !c.length ? 'Any' : c.length === 1 ? valueLabel(facet, c[0]) : `${c.length} chosen`;
    const btn = h('button', { type: 'button', class: `fb-btn${c.length ? ' set' : ''}`, 'aria-haspopup': 'listbox', 'aria-expanded': String(openFacet === facet),
      onclick: (e) => { e.stopPropagation(); openFacet = openFacet === facet ? '' : facet; drawFilters(); } },
    h('span', { class: 'fb-k', text: `${label}:` }), h('span', { class: 'fb-v', text }), icon('chevron', 12));
    let pop = null;
    if (openFacet === facet) {
      const opts = options(facet);
      pop = h('div', { class: 'fb-pop', role: 'listbox', 'aria-label': label, onclick: (e) => e.stopPropagation() },
        opts.length ? opts.map(([v, n]) => h('label', { class: `fb-opt${n ? '' : ' none'}` },
          h('input', { type: 'checkbox', checked: c.includes(v), onchange: (e) => { setChosen(facet, e.target.checked ? [...c, v] : c.filter((x) => x !== v)); save(); drawAll(); } }),
          facet === 'status' && STATUS[v] ? h('span', { class: `dot ${v}` }) : null,
          h('span', { class: 'grow', text: valueLabel(facet, v) }), h('span', { class: 'muted small', text: String(n) })))
          : h('div', { class: 'muted pad', text: facet === 'group' ? 'No groups yet.' : 'Nothing to choose.' }),
        c.length ? h('button', { type: 'button', class: 'linkbtn fb-clear', text: `Any ${label.toLowerCase()}`, onclick: () => { setChosen(facet, []); save(); drawAll(); } }) : null,
        facet.startsWith('tag:') ? h('button', { type: 'button', class: 'linkbtn fb-clear', text: 'Remove this filter', onclick: () => { setChosen(facet, []); addedTags.delete(facet.slice(4)); openFacet = ''; save(); drawAll(); } }) : null);
    }
    return h('span', { class: 'fb' }, btn, pop);
  }
  const layoutPick = () => h('div', { class: 'seg sm layout-seg', role: 'group', 'aria-label': 'Layout' },
    [['tiles', 'grid', 'Tiles'], ['list', 'list', 'List'], ['records', 'disc', 'Records']].map(([k, ic, t]) => h('button', { type: 'button', class: st.layout === k ? 'on' : '', title: t, 'aria-pressed': String(st.layout === k),
      onclick: () => { if (st.layout !== k) changed(() => { st.layout = k; }); } }, icon(ic, 14), h('span', { class: 'seg-t', text: t }))));
  function drawFilters() {
    const any = st.q || facets().some((f) => chosenOf(f).length);
    const gb = h('select', { 'aria-label': 'Group by', onchange: (e) => changed(() => { st.groupBy = e.target.value; }) },
      [['', 'Nothing'], ['engine', 'Engine'], ['version', 'Version'], ['status', 'Status'], ['group', 'Group'], ...tagKeys().map((k) => [`tag:${k}`, `Tag: ${k}`])]
        .map(([v, t]) => h('option', { value: v, text: t, selected: st.groupBy === v })));
    put(filterBar,
      h('div', { class: 'fb-row' }, qInput, ...facets().filter(visibleFacet).map(facetButton), addTagButton(),
        any ? h('button', { type: 'button', class: 'linkbtn', text: 'Clear filters', onclick: () => changed(() => { st.q = ''; qInput.value = ''; st.filters = blank().filters; }) }) : null),
      h('div', { class: 'fb-row fb-right' },
        h('label', { class: 'inline fb-group' }, h('span', { class: 'muted small', text: 'Group by' }), gb),
        layoutPick()));
  }
  const visibleFacet = (f) => !f.startsWith('tag:') || chosenOf(f).length || addedTags.has(f.slice(4)) || st.groupBy === f;
  function addTagButton() {
    const keys = tagKeys().filter((k) => !visibleFacet(`tag:${k}`));
    if (!keys.length) return null;
    const btn = h('button', { type: 'button', class: 'fb-btn fb-add', 'aria-haspopup': 'listbox', 'aria-expanded': String(openFacet === 'add-tag'),
      title: 'Filter by a tag (environment, owner, team...)', onclick: (e) => { e.stopPropagation(); openFacet = openFacet === 'add-tag' ? '' : 'add-tag'; drawFilters(); } },
    icon('plus', 12), h('span', { text: 'Tag filter' }));
    const pop = openFacet === 'add-tag' ? h('div', { class: 'fb-pop', role: 'listbox', 'aria-label': 'Tags', onclick: (e) => e.stopPropagation() },
      keys.map((k) => { const n = new Set(store.servers.map((s) => tagValue(s, k)).filter((v) => v !== null)).size;
        return h('button', { type: 'button', class: 'fb-opt fb-pick', onclick: () => { addedTags.add(k); openFacet = `tag:${k}`; drawFilters(); } },
          h('span', { class: 'grow', text: k }), h('span', { class: 'muted small', text: plural(n, 'value') })); })) : null;
    return h('span', { class: 'fb' }, btn, pop);
  }
  const closeFacet = () => { if (openFacet) { const wasGroups = openFacet === 'more-groups'; openFacet = ''; drawFilters(); if (wasGroups) drawQuick(); } };
  document.addEventListener('click', closeFacet);
  const onKey = (e) => { if (e.key === 'Escape') closeFacet(); };
  document.addEventListener('keydown', onKey);

  // ---- the servers
  const selRow = h('div', { class: 'toolbar board-sel' });
  const note = h('div');
  const content = h('div', { class: 'board-content' });
  function sections(list) {
    const g = st.groupBy;
    if (!g) return [{ key: '', label: '', items: list }];
    const by = new Map(); const none = [];
    list.forEach((s) => {
      const vals = g === 'group' ? valuesOf(s, 'group') : g === 'status' ? [s.status] : valuesOf(s, g);
      if (!vals.length) none.push(s); else vals.forEach((v) => { if (!by.has(v)) by.set(v, []); by.get(v).push(s); });
    });
    const order = g === 'status' ? Object.keys(STATUS) : null;
    const out = [...by.entries()].sort((a, b) => (order ? order.indexOf(a[0]) - order.indexOf(b[0]) : natural(valueLabel(g, a[0]), valueLabel(g, b[0]))))
      .map(([v, items]) => ({ key: v, label: valueLabel(g, v), items }));
    if (none.length) out.push({ key: '\u0000none', label: g === 'group' ? 'Not in a group' : `No ${groupByLabel(g)}`, items: none });
    return out;
  }
  const tagsText = (s) => Object.entries(s.custom || {}).map(([k, v]) => (v ? `${k}: ${v}` : k));
  const nameLink = (s, cls) => h('a', { class: cls, href: `#/servers/${encodeURIComponent(s.name)}/overview`, title: `Open ${s.name}`, text: s.name, onclick: (e) => e.stopPropagation() });
  const flags = (s) => {
    const u = s.updates || {};
    return [s.pending ? h('span', { class: 'chip warn', text: s.pending.pending === 'restart' ? 'Restart pending' : 'Reload pending' }) : null,
      u.major || u.minor ? h('span', { class: 'upd-mark', title: `Update available: ${[u.major && `${s.engine.name} ${u.major}`, u.minor].filter(Boolean).join(', ')}` }, icon('up', 11), u.major || u.minor) : null];
  };
  const toggleKeys = (s) => (e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); selection.toggle(s.name); } };
  function tile(s, key) {
    const on = selection.has(s.name);
    return h('div', { class: `tile ${s.status}${on ? ' on' : ''}`, 'data-name': s.name, 'data-flip': key, role: 'button', tabindex: 0, 'aria-pressed': String(on),
      title: `${on ? 'Selected: click to take it out' : 'Click to select'} (click the name to open the server)${tagsText(s).length ? `\nTags: ${tagsText(s).join(', ')}` : ''}`,
      onclick: () => selection.toggle(s.name), onkeydown: toggleKeys(s) },
    h('span', { class: 'tile-check' }, on ? icon('check', 13) : null),
    h('div', { class: 'tile-name' }, h('span', { class: `dot ${s.status}` }), nameLink(s, 'tile-link')),
    h('div', { class: 'tile-ver', text: `${s.engine.name} ${s.version || ''}` }),
    h('div', { class: 'tile-state', text: STATUS[s.status] || s.status }),
    h('div', { class: 'tile-flags' }, flags(s)));
  }
  function row(s, key) {
    const on = selection.has(s.name);
    return h('tr', { class: `brow ${s.status}${on ? ' on' : ''}`, 'data-name': s.name, 'data-flip': key, tabindex: 0, 'aria-selected': String(on),
      onclick: () => selection.toggle(s.name), onkeydown: toggleKeys(s) },
    h('td', { class: 'brow-check' }, h('span', { class: 'tile-check' }, on ? icon('check', 12) : null)),
    h('td', {}, h('span', { class: `dot ${s.status}` }), ' ', nameLink(s, 'tile-link')),
    h('td', { text: `${s.engine.name} ${s.version || ''}` }),
    h('td', { class: 'muted', text: STATUS[s.status] || s.status }),
    h('td', { class: 'mono muted small', text: s.address || '' }),
    h('td', {}, tagsText(s).map((t) => h('span', { class: 'tag-chip', text: t }))),
    h('td', { class: 'brow-flags' }, flags(s)));
  }
  function sectionHead(sec) {
    const fold = collapsed.has(sec.key);
    const allOn = sec.items.every((s) => selection.has(s.name));
    return h('div', { class: 'sec-head' },
      h('button', { type: 'button', class: `sec-fold${fold ? ' folded' : ''}`, 'aria-expanded': String(!fold), title: fold ? 'Show' : 'Fold away',
        onclick: () => { if (fold) collapsed.delete(sec.key); else collapsed.add(sec.key); drawContent(); } }, icon('chevron', 13)),
      h('strong', { text: sec.label }), h('span', { class: 'sec-n', text: String(sec.items.length) }),
      h('span', { class: 'grow' }),
      h('button', { type: 'button', class: 'linkbtn', text: allOn ? 'Unselect these' : `Select these ${sec.items.length}`,
        onclick: () => (allOn ? selection.remove(sec.items.map((s) => s.name)) : selection.add(sec.items.map((s) => s.name))) }));
  }

  // records: a cover-flow shelf; the record in front can be selected, the others come to the front when clicked
  const SLEEVE = { postgresql: 'pg', mysql: 'my', mariadb: 'ma' };
  // the state, at a glance: green running, red down, amber stopped / in conflict, grey not checked / excluded
  const tone = (status) => ({ ready: 'ok', unreachable: 'bad', db_down: 'bad', stopped: 'warn', conflict: 'warn' }[status] || 'off');
  const STATE_WORD = { ready: 'Online', unreachable: 'Unreachable', db_down: 'DB down', stopped: 'Stopped', conflict: 'Conflict', unknown: 'Not checked', disabled: 'Excluded' };
  // what slides out of the front record: a server sled - vents, drive bays, a status light, network cables
  const SVGNS = 'http://www.w3.org/2000/svg';
  function sled() {
    const wrap = document.createElement('div');
    wrap.className = 'sled'; wrap.setAttribute('aria-hidden', 'true');
    wrap.innerHTML = `<svg viewBox="0 0 176 176" xmlns="${SVGNS}">
      <path class="cable c1" d="M150 46 C 196 46, 190 104, 236 112"/>
      <path class="cable c2" d="M150 62 C 204 66, 186 140, 240 150"/>
      <path class="cable c3" d="M150 130 C 190 134, 206 168, 244 172"/>
      <rect class="body" x="8" y="10" width="150" height="156" rx="6"/>
      <g class="vents">${Array.from({ length: 9 }, (_, i) => `<rect x="20" y="${22 + i * 7}" width="70" height="3" rx="1.5"/>`).join('')}</g>
      <g class="bays">${[0, 1, 2].map((i) => `<rect x="20" y="${92 + i * 22}" width="78" height="16" rx="2"/><circle cx="90" cy="${100 + i * 22}" r="2.2"/>`).join('')}</g>
      <g class="ports"><rect x="122" y="40" width="22" height="12" rx="1.5"/><rect x="122" y="56" width="22" height="12" rx="1.5"/><rect x="122" y="124" width="22" height="12" rx="1.5"/></g>
      <circle class="led" cx="112" cy="26" r="4.5"/><circle class="led2" cx="126" cy="26" r="3"/>
      <rect class="handle" x="148" y="80" width="6" height="34" rx="3"/>
    </svg>`;
    return wrap;
  }
  const short = (s) => ({ postgresql: 'PG', mysql: 'My', mariadb: 'Ma' }[engineKey(s)] || s.engine.name.slice(0, 2));
  function flow(sec) {
    const items = sec.items;
    let at = Math.min(flowAt.get(sec.key) ?? Math.floor((items.length - 1) / 2), items.length - 1);
    const stage = h('div', { class: 'flow-stage' });
    const caption = h('div', { class: 'flow-cap', 'aria-live': 'polite' });
    const scrub = h('input', { type: 'range', class: 'flow-scrub', min: 0, max: Math.max(0, items.length - 1), value: at, 'aria-label': 'Move along the shelf',
      oninput: (e) => go(Number(e.target.value)) });
    const recs = items.map((s, i) => h('div', { class: `rec ${SLEEVE[engineKey(s)] || 'xx'} st-${tone(s.status)}`, 'data-name': s.name, role: 'button', tabindex: -1,
      title: `${s.name}: ${STATUS[s.status] || s.status}`, onclick: () => (i === at ? selection.toggle(s.name) : go(i)) },
    sled(),
    h('div', { class: 'sleeve' },
      h('div', { class: 'sl-top' }, h('span', { class: 'sl-eng', text: short(s) }), h('span', { class: 'sl-state' }, h('i'), STATE_WORD[s.status] || s.status)),
      h('span', { class: 'sl-ver', text: major(s) || s.version || '' }),
      h('span', { class: 'sl-name', text: s.name }),
      h('span', { class: 'tile-check' }))));
    stage.append(...recs);
    function place() {
      recs.forEach((el, i) => {
        const off = i - at; const a = Math.abs(off); const side = Math.sign(off);
        el.style.transform = off === 0 ? 'translateX(-50%) translateZ(80px)'
          : `translateX(calc(-50% + ${side * (182 + (a - 1) * 46)}px)) translateZ(${-a * 30}px) rotateY(${-side * 62}deg)`;
        el.style.zIndex = String(100 - a);
        el.style.opacity = a > 7 ? '0' : '1';
        el.style.pointerEvents = a > 7 ? 'none' : '';
        el.classList.toggle('front', off === 0);
        el.classList.toggle('on', selection.has(items[i].name));
      });
      const s = items[at];
      const on = selection.has(s.name);
      put(caption, h('div', { class: 'flow-title' }, h('span', { class: `dot ${s.status}` }), nameLink(s, 'tile-link'), h('span', { class: 'muted', text: `${s.engine.name} ${s.version || ''}` })),
        h('div', { class: 'flow-sub' }, h('span', { text: STATUS[s.status] || s.status }), ...tagsText(s).map((t) => h('span', { class: 'tag-chip', text: t })), ...flags(s)),
        h('div', { class: 'flow-acts' },
          h('button', { type: 'button', class: 'iconbtn', 'aria-label': 'Previous', disabled: at === 0, onclick: () => go(at - 1) }, icon('chevron', 16)),
          h('button', { type: 'button', class: `btn sm${on ? '' : ' primary'}`, onclick: () => selection.toggle(s.name) }, on ? 'Selected · take out' : 'Select'),
          h('span', { class: 'muted small', text: `${at + 1} of ${items.length}` }),
          h('button', { type: 'button', class: 'iconbtn', 'aria-label': 'Next', disabled: at === items.length - 1, onclick: () => go(at + 1) }, icon('chevron', 16))));
      scrub.value = String(at);
    }
    function go(i) { const n = Math.max(0, Math.min(items.length - 1, i)); if (n === at) return; at = n; flowAt.set(sec.key, at); place(); }
    let wheelLock = 0;
    stage.addEventListener('wheel', (e) => {
      const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      if (Math.abs(d) < 4) return;
      e.preventDefault();
      const now = Date.now(); if (now < wheelLock) return; wheelLock = now + 140; go(at + Math.sign(d));
    }, { passive: false });
    // hovering: the record under the mouse comes to the front after a short rest. Only a real mouse movement counts:
    // records slide under a still cursor, and that must not set off the next move
    let lastX = null; let hoverT = null;
    stage.addEventListener('pointermove', (e) => {
      if (e.pointerType !== 'mouse' || e.buttons) return;
      if (lastX !== null && Math.abs(e.clientX - lastX) < 3) return;
      lastX = e.clientX;
      const i = recs.indexOf(e.target.closest('.rec'));
      clearTimeout(hoverT);
      if (i >= 0 && i !== at) hoverT = setTimeout(() => go(i), 110);
    });
    stage.addEventListener('pointerleave', () => { clearTimeout(hoverT); lastX = null; });
    let downX = null;
    stage.addEventListener('pointerdown', (e) => { downX = e.clientX; clearTimeout(hoverT); });
    stage.addEventListener('pointerup', (e) => { if (downX !== null && Math.abs(e.clientX - downX) > 40) { go(at - Math.sign(e.clientX - downX) * Math.max(1, Math.round(Math.abs(e.clientX - downX) / 120))); } downX = null; });
    const box = h('div', { class: 'flow', tabindex: 0, 'aria-label': `${sec.label || 'Servers'}: records, use the arrow keys`, onkeydown: (e) => {
      if (e.key === 'ArrowLeft') { e.preventDefault(); go(at - 1); } else if (e.key === 'ArrowRight') { e.preventDefault(); go(at + 1); }
      else if (e.key === 'Home') go(0); else if (e.key === 'End') go(items.length - 1);
      else if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); selection.toggle(items[at].name); }
    } }, stage, caption, items.length > 1 ? scrub : null);
    box.refresh = place;
    place();
    return box;
  }

  function drawContent() {
    const list = shown();
    const before = snapshot();
    put(note, chosenOf('status').includes('pending') && list.length ? h('div', { class: 'banner warn' }, h('div', { class: 'grow', text:
      `${plural(list.length, 'server')} ${list.length === 1 ? 'has' : 'have'} changes saved but not applied yet.` }),
    h('button', { class: 'btn', type: 'button', text: 'Show what is pending', onclick: () => showPending(store.servers, { onSelect: (n) => selection.set(n) }) }),
    h('button', { class: 'btn primary', type: 'button', text: `Select these ${list.length}`, onclick: () => selection.set(list.map((s) => s.name)) })) : null);
    drawSelRow(list);
    if (!list.length) {
      put(content, card('', empty('No server matches', store.servers.length ? 'Change or clear the filters.' : 'Add servers first.',
        store.servers.length ? h('button', { class: 'btn', type: 'button', text: 'Clear filters', onclick: () => changed(() => { st.q = ''; qInput.value = ''; st.filters = blank().filters; }) }) : null)));
      return;
    }
    const secs = sections(list);
    const grouped = !!st.groupBy;
    content.dataset.layout = st.layout;
    if (st.layout === 'list') {
      put(content, h('div', { class: 'tablewrap board-list' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['', 'Name', 'Engine', 'Status', 'Address', 'Tags', ''].map((t) => h('th', { text: t })))),
        secs.map((sec) => h('tbody', {},
          grouped ? h('tr', { class: 'sec-row' }, h('td', { colspan: 7 }, sectionHead(sec))) : null,
          collapsed.has(sec.key) ? null : sec.items.map((s) => row(s, `${sec.key}|${s.name}`)))))));
    } else if (st.layout === 'records') {
      put(content, secs.map((sec) => h('section', { class: 'board-sec' }, grouped ? sectionHead(sec) : null, collapsed.has(sec.key) ? null : flow(sec))));
      if (!calm()) content.animate([{ opacity: 0, transform: 'translateY(8px)' }, { opacity: 1, transform: 'none' }], { duration: 320, easing: 'cubic-bezier(.2,.8,.2,1)' });
      return;
    } else {
      put(content, secs.map((sec) => h('section', { class: 'board-sec' }, grouped ? sectionHead(sec) : null,
        collapsed.has(sec.key) ? null : h('div', { class: 'tiles' }, sec.items.map((s) => tile(s, `${sec.key}|${s.name}`))))));
    }
    glide(before);
  }

  // Tiles and rows move from where they were to where they are now (FLIP); new ones fade in, gone ones fade out.
  function snapshot() {
    const m = new Map();
    if (calm() || !content.isConnected) return m;
    content.querySelectorAll('[data-flip]').forEach((el) => { const r = el.getBoundingClientRect(); if (r.width) m.set(el.dataset.flip, { r, el }); });
    return m;
  }
  function glide(before) {
    if (calm() || !content.isConnected) return;
    const base = content.getBoundingClientRect();
    const seenNames = new Set(); let fresh = 0;
    const byName = new Map(); before.forEach((v, k) => { const n = k.split('|').pop(); if (!byName.has(n)) byName.set(n, v); });
    content.querySelectorAll('[data-flip]').forEach((el) => {
      const key = el.dataset.flip; const name = key.split('|').pop();
      const old = before.get(key) || (!seenNames.has(name) ? byName.get(name) : null);
      seenNames.add(name);
      const r = el.getBoundingClientRect();
      if (old) {
        const dx = old.r.left - r.left; const dy = old.r.top - r.top;
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(old.r.width - r.width) < 1) return;
        const sx = old.r.width / r.width; const sy = old.r.height / r.height;
        const squash = sx > 1.6 || sx < 0.6 || sy > 1.6 || sy < 0.6;     // very different shapes (tile <-> row): move and fade
        el.animate([{ transformOrigin: 'top left', transform: `translate(${dx}px, ${dy}px)${squash ? '' : ` scale(${sx}, ${sy})`}`, opacity: squash ? 0.35 : 1 },
          { transformOrigin: 'top left', transform: 'none', opacity: 1 }], { duration: 420, easing: 'cubic-bezier(.2,.8,.2,1)' });
      } else {
        el.animate([{ opacity: 0, transform: 'scale(.92) translateY(6px)' }, { opacity: 1, transform: 'none' }],
          { duration: 300, delay: Math.min(fresh++ * 18, 260), easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' });
      }
    });
    // the ones that went away: a copy where they were, fading out
    const nowNames = new Set([...content.querySelectorAll('[data-flip]')].map((el) => el.dataset.flip.split('|').pop()));
    const gone = [...byName.entries()].filter(([n]) => !nowNames.has(n));
    if (!gone.length || gone.length > 60) return;
    gone.forEach(([, { r, el }]) => {
      const ghost = el.cloneNode(true);
      ghost.removeAttribute('data-flip');
      Object.assign(ghost.style, { position: 'absolute', left: `${r.left - base.left}px`, top: `${r.top - base.top}px`, width: `${r.width}px`, height: `${r.height}px`, margin: 0, pointerEvents: 'none', zIndex: 5 });
      if (ghost.tagName === 'TR') { const wrap = h('div', { class: 'ghost-row' }); wrap.append(...[...ghost.children].map((td) => h('span', { text: td.textContent }))); Object.assign(wrap.style, ghost.style); content.append(wrap); fade(wrap); } else { content.append(ghost); fade(ghost); }
    });
    function fade(node) { node.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.9)' }], { duration: 260, easing: 'ease-in' }).finished.then(() => node.remove(), () => node.remove()); }
  }

  const selAll = h('button', { class: 'btn', type: 'button', onclick: () => selection.add(shown().map((s) => s.name)) });
  const unselAll = h('button', { class: 'btn', type: 'button', text: 'Unselect shown', onclick: () => selection.remove(shown().map((s) => s.name)) });
  function drawSelRow(list) {
    selAll.textContent = `Select all shown (${list.length})`;
    put(selRow, h('span', { class: 'muted small', text: `${plural(list.length, 'server')} shown${list.length !== store.servers.length ? ` of ${store.servers.length}` : ''}` }),
      h('span', { class: 'grow' }), selAll, unselAll);
  }
  // selecting only changes marks, nothing moves
  function markSelection() {
    content.querySelectorAll('[data-name]').forEach((el) => {
      if (el.classList.contains('rec')) return;
      const on = selection.has(el.dataset.name);
      el.classList.toggle('on', on); el.setAttribute(el.tagName === 'TR' ? 'aria-selected' : 'aria-pressed', String(on));
      const box = el.querySelector('.tile-check'); if (box) put(box, on ? icon('check', el.tagName === 'TR' ? 12 : 13) : null);
    });
    content.querySelectorAll('.flow').forEach((f) => f.refresh && f.refresh());
    if (st.groupBy) drawContentQuiet();
  }
  function drawContentQuiet() {                // section "Select these" labels follow the selection; keep positions
    content.querySelectorAll('.sec-head').forEach((head) => {
      const sec = sections(shown()).find((x) => x.label === head.querySelector('strong')?.textContent);
      const btn = head.querySelector('.linkbtn'); if (!sec || !btn) return;
      const allOn = sec.items.every((s) => selection.has(s.name));
      btn.textContent = allOn ? 'Unselect these' : `Select these ${sec.items.length}`;
      btn.onclick = () => (allOn ? selection.remove(sec.items.map((s) => s.name)) : selection.add(sec.items.map((s) => s.name)));
    });
  }

  function drawAll() { drawBar(); drawViews(); drawQuick(); drawFilters(); drawContent(); }
  const off = selection.onChange(() => { if (!content.isConnected) return; drawBar(); markSelection(); });
  drawAll();
  const page = h('div', { class: 'page' }, header(), bar, viewsBar, quick, filterBar, selRow, note, content);
  function header() { return pageHeader({ trail: [['Fleet', '#/fleet'], ['Board']], title: 'Board', ic: 'grid', subtitle: 'Every server at a glance. Filter, group and save views; select servers, then choose an action.' }); }
  page.onShown = () => refresh(true);
  page.dispose = () => { off(); document.removeEventListener('click', closeFacet); document.removeEventListener('keydown', onKey); };
  return page;
}
