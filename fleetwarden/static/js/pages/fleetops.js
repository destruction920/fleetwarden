// Fleet mode: operations on many servers at once, on the servers chosen in the dock (the selection).
//   Board       - every server as a tile; click to add to / take out of the selection
//   Actions     - start / stop / restart / reload / check health / check for updates, one at a time or all at once
//   Parameters  - compare side by side (differences marked) and change the same value on all of them
//   Groups      - saved selections
// Every run first shows which servers can take part (and why not the others), then a live lane per server.
import { v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, relTime, remember, remembered, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';
import { track } from '../notifications.js';
import { major, pickServers, selection } from '../fleetsel.js';
import { saveFile, xlsxBlob } from '../xlsx.js';
import { STATUS } from './board.js';

// replaceChildren, leaving out the parts that are not there (null / false)
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

const header = (title, subtitle, ic) => pageHeader({ trail: [['Fleet', '#/fleet'], [title]], title, ic, subtitle });

function needSelection(store, what) {
  return card('', empty('No servers selected', `Choose the servers to ${what} in the dock below (or click tiles on the Board).`,
    h('button', { class: 'btn primary', onclick: () => pickServers(store) }, icon('plus', 14), 'Choose servers')));
}

// ---------------------------------------------------------------- lanes: one row per server while a group run goes on
function lanes(operation, onDone) {
  const host = h('div', { class: 'lanes' });
  const bar = h('div', { class: 'lanes-bar' }, h('i'));
  const head = h('div', { class: 'lanes-head' });
  const rows = h('div');
  host.append(head, bar, rows);
  const open = new Set();
  const LABEL = { wait: 'Waiting', run: 'Running', ok: 'Finished', bad: 'Failed', skip: 'Not run', out: 'Left out' };
  function draw(op) {
    const per = new Map(operation.servers.map((n) => [n, { state: 'wait', lines: [] }]));
    for (const line of op.output || []) {
      const m = line.match(/^\[(.+?)\] (.*)$/);
      if (!m) continue;
      const lane = per.get(m[1]) || per.set(m[1], { state: 'wait', lines: [] }).get(m[1]);
      lane.lines.push(m[2]);
      if (m[2] === 'Started') lane.state = 'run';
      else if (m[2] === 'Finished') lane.state = 'ok';
      else if (m[2].startsWith('Failed')) lane.state = 'bad';
      else if (m[2].startsWith('Not run')) lane.state = 'skip';
      else if (m[2].startsWith('Left out')) lane.state = 'out';
    }
    const all = [...per.entries()];
    const done = all.filter(([, l]) => ['ok', 'bad', 'skip', 'out'].includes(l.state)).length;
    const counts = ['ok', 'bad', 'skip', 'out'].map((k) => [k, all.filter(([, l]) => l.state === k).length]).filter(([, n]) => n);
    bar.firstChild.style.width = `${all.length ? Math.round((100 * done) / all.length) : 0}%`;
    bar.classList.toggle('bad', all.some(([, l]) => l.state === 'bad'));
    put(head, h('strong', { text: op.status === 'running' ? `Running: ${done} of ${all.length} done` : op.status === 'success' ? 'Done' : 'Done, with failures' }),
      h('span', { class: 'muted', text: counts.map(([k, n]) => `${n} ${LABEL[k].toLowerCase()}`).join(' · ') }));
    put(rows, ...all.map(([name, l]) => h('div', { class: `lane ${l.state}` },
      h('button', { type: 'button', class: 'lane-top', 'aria-expanded': String(open.has(name)), onclick: () => { if (open.has(name)) open.delete(name); else open.add(name); draw(op); } },
        h('span', { class: `lane-dot ${l.state}` }), h('strong', { text: name }), h('span', { class: `lane-state ${l.state}`, text: LABEL[l.state] }),
        h('span', { class: 'lane-last muted', text: l.lines.filter((x) => !['Started', 'Finished'].includes(x)).slice(-1)[0] || '' })),
      open.has(name) ? h('pre', { class: 'lane-log mono', text: l.lines.join('\n') || 'Nothing yet.' }) : null)));
  }
  const tick = async () => {
    let op;
    try { op = (await v1.operation(operation.id)).operation; } catch (e) { setTimeout(tick, 2000); return; }
    if (!host.isConnected && op.status === 'running') { setTimeout(tick, 2000); return; }
    draw(op);
    if (op.status === 'running') setTimeout(tick, 1200); else if (onDone) onDone(op);
  };
  draw(operation); tick();
  return host;
}

function readyTable(rows, extraCols = [], extraCells = () => []) {
  return h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
    h('thead', {}, h('tr', {}, ['Server', 'Engine', 'Status', ...extraCols, 'Takes part'].map((t) => h('th', { text: t })))),
    h('tbody', {}, rows.map((r) => h('tr', { class: r.reason ? 'dim' : '' },
      h('td', {}, h('a', { href: `#/servers/${encodeURIComponent(r.name)}`, text: r.name })), h('td', { text: `${r.engine} ${r.version || ''}` }),
      h('td', { text: STATUS[r.status] || r.status || '' }), ...extraCells(r),
      h('td', {}, r.reason ? h('span', { class: 'chip', title: r.reason, text: 'No' }) : h('span', { class: 'chip ok', text: 'Yes' }),
        r.reason ? h('div', { class: 'muted small', text: r.reason }) : null))))));
}

// ---------------------------------------------------------------- Board (its own module: filters, views, layouts)
export { renderFleetBoard } from './board.js';

// ---------------------------------------------------------------- Actions
const ACTIONS = [
  ['start', 'Start', 'power', 'Starts the database service.'],
  ['stop', 'Stop', 'x', 'Stops the database service. The machines keep running.'],
  ['restart', 'Restart', 'refresh', 'Restarts the database service. Clients are disconnected for about a minute.'],
  ['reload', 'Reload config', 'refresh', 'Re-reads the configuration. No restart, nobody is disconnected.'],
  ['health', 'Check health', 'pulse', 'Checks that each server can be reached and its database answers.'],
  ['updates', 'Check for updates', 'up', 'Asks the official download site from each server which newer stable versions exist.'],
];

export async function renderFleetActions({ store }) {
  await store.refreshServers();
  const operate = store.canAnywhere('fleet.operate');      // start, stop, restart and reload on many servers at once
  const actions = operate ? ACTIONS : ACTIONS.filter(([k]) => ['health', 'updates'].includes(k));
  let action = remembered('fleetwarden.fleetAction', 'restart');
  if (!actions.some(([k]) => k === action)) action = 'health';
  let mode = 'rolling'; let stop = true;
  const host = h('div');
  const out = h('div');
  function draw() {
    const list = selection.servers(store);
    if (!list.length) { put(host, needSelection(store, 'act on')); put(out, ); return; }
    const def = actions.find((a) => a[0] === action) || actions[0];
    put(host,
      operate ? null : h('div', { class: 'banner info' }, icon('info'), h('div', { text: 'You can check health and updates. Starting, stopping, restarting and reloading many servers at once needs the "Run fleet operations" permission.' })),
      h('div', { class: 'action-cards' }, actions.map(([k, label, ic, text]) => h('button', { type: 'button', class: `action-card${k === action ? ' on' : ''}`,
        onclick: () => { action = k; remember('fleetwarden.fleetAction', k); put(out, ); draw(); } }, icon(ic, 18), h('strong', { text: label }), h('span', { class: 'muted', text })))),
      ['health', 'updates'].includes(action) ? null : h('div', { class: 'run-how' },
        h('label', {}, h('input', { type: 'radio', name: 'how', checked: mode === 'rolling', onchange: () => { mode = 'rolling'; draw(); } }), h('span', {}, h('strong', { text: 'One at a time' }), ' safest; the next starts when the previous is done')),
        h('label', {}, h('input', { type: 'radio', name: 'how', checked: mode === 'parallel', onchange: () => { mode = 'parallel'; draw(); } }), h('span', {}, h('strong', { text: 'All at once' }), ' fastest; up to 8 together')),
        mode === 'rolling' ? h('label', {}, h('input', { type: 'checkbox', checked: stop, onchange: (e) => { stop = e.target.checked; } }), h('span', { text: 'Stop at the first failure' })) : null),
      h('div', { style: 'display:flex;gap:10px;align-items:center;margin-top:12px' },
        h('button', { class: 'btn primary', type: 'button', onclick: preview }, `Check ${list.length} server${list.length === 1 ? '' : 's'}`),
        h('span', { class: 'muted', text: `${def[1]} on the selected servers: first shows which can take part.` })));
  }
  async function preview() {
    const names = selection.names;
    if (action === 'updates') return runUpdates(names);
    put(out, h('div', { class: 'muted pad', text: 'Checking...' }));
    let r;
    try { r = await v1.fleetActionPreview({ servers: names, action }); } catch (e) { put(out, card('', empty('Could not check', e.message))); return; }
    const ok = r.servers.filter((s) => !s.reason);
    const label = ACTIONS.find((a) => a[0] === action)[1];
    put(out, card(`${label}: ${ok.length} of ${r.servers.length} can take part`, h('div', {},
      readyTable(r.servers),
      h('div', { class: 'bd', style: 'display:flex;gap:10px' },
        h('button', { class: `btn ${['stop', 'restart'].includes(action) ? 'danger' : 'primary'}`, type: 'button', disabled: !ok.length,
          onclick: () => run(ok.map((s) => s.name), label) }, `${label} ${ok.length} server${ok.length === 1 ? '' : 's'}`)))));
  }
  async function run(names, label) {
    if (['stop', 'restart'].includes(action)
      && !(await confirmDialog({ title: `${label} ${names.length} database${names.length === 1 ? '' : 's'}?`, danger: true, confirmLabel: label,
        message: `${names.join(', ')}. ${action === 'stop' ? 'Their databases stop until started again.' : 'Clients are disconnected while each restarts.'}` }))) return;
    try {
      const r = await v1.fleetAction({ servers: names, action, mode: ['health'].includes(action) ? 'parallel' : mode, stop_on_failure: stop });
      track(r.operation);
      put(out, card(`${label}: live`, h('div', { class: 'bd' }, lanes(r.operation, () => store.refreshServers()))));
    } catch (e) { toast(e.message, 'bad', 9000); }
  }
  async function runUpdates(names) {
    try {
      const r = await v1.checkAllUpdates(names);
      track(r.operation);
      put(out, card('Check for updates: live', h('div', { class: 'bd' }, lanes({ ...r.operation, servers: names }, async () => { await store.refreshServers(); }))));
    } catch (e) { toast(e.message, 'bad', 9000); }
  }
  let stale = false;
  const off = selection.onChange(() => { if (host.isConnected) { put(out); draw(); } else stale = true; });
  draw();
  let auto = false;
  try { auto = sessionStorage.getItem('fleetwarden.autoPreview') === '1'; sessionStorage.removeItem('fleetwarden.autoPreview'); } catch (e) { /* only a convenience */ }
  if (auto && selection.size() && action !== 'updates') preview();
  const page = h('div', { class: 'page' }, header('Actions', 'Start, stop, restart, reload, check health or updates on the selected servers.', 'power'), host, out);
  page.onShown = () => { if (stale) { stale = false; put(out); draw(); } };
  page.dispose = off;
  return page;
}

// ---------------------------------------------------------------- Parameters: compare and change
// the value most of the servers have; null when there is no clear majority (then every value counts as different)
function majorityOf(r, cols) {
  const c = new Map(); cols.forEach((s) => { const v = String(r.values[s.name]); c.set(v, (c.get(v) || 0) + 1); });
  const top = [...c.entries()].sort((a, b) => b[1] - a[1]);
  return top.length > 1 && top[0][1] === top[1][1] ? null : top[0][0];
}

// The comparison as a file: Excel with the differences coloured (as on the screen), or CSV, where the differences are
// named in two columns instead (a CSV file cannot hold colours). Both hold the rows shown: the search and "Only
// differences" apply.
function comparisonRows({ cols, rows }) {
  return rows.map((r) => {
    const common = r.differs ? majorityOf(r, cols) : undefined;
    const odd = r.differs ? cols.filter((s) => common === null || String(r.values[s.name]) !== common).map((s) => s.name) : [];
    return { r, odd, cells: cols.map((s) => { const v = r.values[s.name]; return { v: v === undefined ? null : String(v), diff: odd.includes(s.name) && v !== undefined }; }),
      same: r.differs ? 'No' : 'Yes', differsOn: odd.join(', '),          // no common value: every server is named
      restart: r.apply === 'static' ? 'Yes' : r.apply === 'readonly' ? 'Read-only' : '' };
  });
}
const stamp = () => { const d = new Date(); const p = (n) => String(n).padStart(2, '0'); return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`; };
const headRow = (set) => ['Parameter', ...set.cols.map((s) => `${s.name} (${s.version})`), 'Same on all', 'Differs on', 'Category', 'Needs a restart'];

function exportExcel(sets, info) {
  const sheets = sets.map((set) => {
    const body = comparisonRows(set).map((x) => [{ v: x.r.name, s: x.odd.length ? 'bold' : 'normal' },
      ...x.cells.map((c) => (c.v === null ? { v: '—', s: 'missing' } : { v: c.v, s: c.diff ? 'diff' : 'normal' })),
      x.same, x.differsOn, x.r.category, x.restart]);
    return { name: set.label.replace(' / ', ' and '), rows: [headRow(set).map((v) => ({ v, s: 'head' })), ...body], freeze: { rows: 1, cols: 1 }, filter: true,
      widths: [34, ...set.cols.map((s) => Math.min(40, Math.max(14, s.name.length + String(s.version).length + 5))), 12, 30, 28, 15] };
  });
  const about = [
    [{ v: 'Parameter comparison', s: 'title' }], [],
    ['Exported', new Date().toLocaleString()], ['By', info.user || ''],
    ['Values read', Number.isFinite(info.oldest) ? `${new Date(info.oldest * 1000).toLocaleString()} (the oldest of the servers)` : ''],
    ['Rows', `${info.filter} (as shown in the portal when exported)`], [],
    [{ v: 'Colours', s: 'bold' }],
    [{ v: '8MB', s: 'diff' }, 'Differs from the value most of the servers have (when there is no common value, every value is marked)'],
    [{ v: '—', s: 'missing' }, 'Not a parameter of this server (another version or engine)'], [],
    [{ v: 'Servers', s: 'bold' }],
    ...sets.flatMap((set) => set.cols.map((s) => [s.name, `${s.engine} ${s.version}`])),
  ];
  sheets.push({ name: 'About', rows: about, widths: [22, 90] });
  saveFile(xlsxBlob(sheets), `parameter-comparison-${stamp()}.xlsx`);
}

function exportCsv(sets) {
  const cell = (v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`;
  const out = [];
  sets.forEach((set, i) => {
    if (sets.length > 1) { if (i) out.push(''); out.push(cell(set.label)); }
    out.push(headRow(set).map(cell).join(','));
    comparisonRows(set).forEach((x) => out.push([x.r.name, ...x.cells.map((c) => (c.v === null ? '' : c.v)), x.same, x.differsOn, x.r.category, x.restart].map(cell).join(',')));
  });
  saveFile(new Blob(['﻿' + out.join('\r\n')], { type: 'text/csv' }), `parameter-comparison-${stamp()}.csv`);
}

function exportMenu(sets, info) {
  const n = sets.reduce((k, s) => k + s.rows.length, 0);
  const close = () => { menu.hidden = true; document.removeEventListener('click', close); };
  const item = (label, sub, fn) => h('button', { type: 'button', role: 'menuitem', onclick: () => { close(); fn(); } },
    h('span', { class: 'grow' }, h('div', { text: label }), h('div', { class: 'muted small', text: sub })));
  const menu = h('div', { class: 'cmd-menu end', hidden: true, role: 'menu' },
    item('Excel (.xlsx)', 'Differences coloured, as on the screen', () => exportExcel(sets, info)),
    item('CSV', 'Plain text; the differences named in a column', () => exportCsv(sets)),
    h('div', { class: 'muted small', style: 'padding:6px 10px 2px', text: `${n} row${n === 1 ? '' : 's'}: ${info.filter}` }));
  const btn = h('button', { class: 'btn', type: 'button', disabled: !n, title: n ? '' : 'Nothing to export', 'aria-haspopup': 'menu',
    onclick: (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; if (menu.hidden) close(); else document.addEventListener('click', close); } }, icon('list', 14), 'Export');
  return h('span', { class: 'cmd-more' }, btn, menu);
}

export async function renderFleetParameters({ store }) {
  await store.refreshServers();
  const operate = store.canAnywhere('fleet.operate') && store.canAnywhere('params.change');
  let tab = operate && remembered('fleetwarden.paramsTab', 'compare') === 'change' ? 'change' : 'compare';
  let data = null; let onlyDiff = true; let q = ''; let picked = new Set();
  let onlyPicked = false;              // Compare: show just the picked parameters (ticked, or taken from the search list)
  let changes = [{ name: '', value: '' }]; let apply = 'reload'; let mode = 'rolling'; let stop = true;
  const tabs = h('div', { class: 'seg', role: 'tablist' });
  const host = h('div');
  const drawTabs = () => put(tabs, ...[['compare', 'Compare'], ...(operate ? [['change', 'Change']] : [])].map(([k, t]) =>
    h('button', { type: 'button', role: 'tab', class: k === tab ? 'on' : '', text: t, onclick: () => { tab = k; remember('fleetwarden.paramsTab', k); drawTabs(); draw(); } })));

  async function compare(fresh) {
    const names = selection.names;
    put(host, h('div', { class: 'muted pad', text: fresh ? 'Reading the parameters from every server...' : 'Reading...' }));
    try { data = await v1.fleetCompare({ servers: names, fresh }); data.names = names.join('|'); } catch (e) { put(host, card('', empty('Could not compare', e.message))); return; }
    draw();
  }

  // one search box, kept: the table is drawn again on every key, the box keeps its focus and cursor
  // The search box of Compare is also a parameter list, as in Change: typing filters the table and lists the
  // parameters that match; picking some (click, or arrows and Enter) compares just those. Kept between draws, so it
  // keeps its focus and cursor while the table is drawn again on every key.
  const qInput = h('input', { type: 'search', placeholder: 'Search, or pick parameters to compare', 'aria-label': 'Search or pick parameters',
    autocomplete: 'off', spellcheck: 'false', role: 'combobox', 'aria-expanded': 'false' });
  const qPop = h('div', { class: 'pp-list', hidden: true, role: 'listbox' });
  const qBox = h('div', { class: 'pp cmp-pp' }, qInput, qPop);
  let qItems = []; let qAt = 0;
  const allRows = () => { const seen = new Map(); Object.values(data?.families || {}).flat().forEach((r) => { if (!seen.has(r.name)) seen.set(r.name, r); }); return [...seen.values()]; };
  const qRender = () => put(qPop, qItems.length ? qItems.map((m, i) => h('div', { class: `pp-item${i === qAt ? ' on' : ''}`, role: 'option', 'aria-selected': String(i === qAt),
    onmousedown: (e) => { e.preventDefault(); qPick(m); } },
  h('span', { class: 'pp-tick', text: picked.has(m.name) ? '✓' : '' }), h('span', { class: 'mono', text: m.name }), h('span', { class: 'muted pp-cat', text: m.category }),
  m.apply === 'static' ? h('span', { class: 'chip warn', text: 'restart' }) : null, m.differs ? h('span', { class: 'chip', text: 'differs' }) : null))
    : h('div', { class: 'muted pad', text: 'No parameter matches.' }));
  const qShow = () => {
    const ql = qInput.value.trim().toLowerCase();
    qItems = allRows().filter((m) => !ql || m.name.includes(ql) || m.category.toLowerCase().includes(ql))
      .sort((a, b) => (a.name.startsWith(ql) ? 0 : 1) - (b.name.startsWith(ql) ? 0 : 1) || a.name.localeCompare(b.name)).slice(0, 80);
    qAt = Math.min(qAt, Math.max(0, qItems.length - 1)); qRender(); qPop.hidden = false; qInput.setAttribute('aria-expanded', 'true');
  };
  const qHide = () => { qPop.hidden = true; qInput.setAttribute('aria-expanded', 'false'); };
  const redrawKeepingFocus = () => { const at = qInput.selectionStart; draw(); qInput.focus(); try { qInput.setSelectionRange(at, at); } catch (err) { /* search boxes may refuse */ } };
  function qPick(m) {                   // picks it, or takes it out again when it was picked
    if (picked.has(m.name)) picked.delete(m.name); else picked.add(m.name);
    if (!picked.size) onlyPicked = false;
    qInput.value = ''; q = ''; qAt = 0; redrawKeepingFocus(); qShow();
  }
  qInput.addEventListener('focus', () => { qAt = 0; qShow(); });
  // the table is drawn again on every key, which takes the box out and puts it back (a blur, then focus again):
  // the list closes only when the focus has really gone elsewhere
  qInput.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== qInput) qHide(); }, 150));
  qInput.addEventListener('input', () => { q = qInput.value.trim(); qAt = 0; redrawKeepingFocus(); qShow(); });
  qInput.addEventListener('keydown', (e) => {
    if (qPop.hidden && e.key === 'ArrowDown') { qShow(); return; }
    if (e.key === 'ArrowDown') { e.preventDefault(); qAt = Math.min(qItems.length - 1, qAt + 1); qRender(); qPop.children[qAt]?.scrollIntoView({ block: 'nearest' }); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); qAt = Math.max(0, qAt - 1); qRender(); qPop.children[qAt]?.scrollIntoView({ block: 'nearest' }); }
    else if (e.key === 'Enter' && !qPop.hidden && qItems[qAt]) { e.preventDefault(); qPick(qItems[qAt]); }
    else if (e.key === 'Backspace' && !qInput.value && picked.size) { picked.delete([...picked].pop()); if (!picked.size) onlyPicked = false; redrawKeepingFocus(); qShow(); }
    else if (e.key === 'Escape') qHide();
  });
  function drawCompare() {
    const list = selection.servers(store);
    if (!data || data.names !== selection.names.join('|')) { compare(false); return; }
    const famName = { postgresql: 'PostgreSQL', mysql: 'MySQL / MariaDB' };
    const failed = data.servers.filter((s) => s.error);
    const oldest = Math.min(...data.servers.filter((s) => s.as_of).map((s) => s.as_of));
    const exports = [];                  // what the Export menu writes: the rows shown, per engine
    const sections = Object.entries(data.families).map(([fam, rows]) => {
      const cols = data.servers.filter((s) => s.family === fam && !s.error);
      const ql = q.toLowerCase();
      const matches = (r) => !ql || r.name.includes(ql) || r.category.toLowerCase().includes(ql);
      const pickedRows = [...picked].map((n) => rows.find((r) => r.name === n)).filter(Boolean);
      // "Compare only these": just the picked ones, the same or not. Otherwise what the search and "Only differences"
      // give, with the picked ones kept at the top (so the list being built stays in sight while searching for more)
      const found = onlyPicked ? [] : rows.filter((r) => (!onlyDiff || r.differs) && matches(r) && !picked.has(r.name));
      const shown = onlyPicked ? pickedRows.filter(matches) : [...pickedRows, ...found];
      const majority = (r) => majorityOf(r, cols);
      if (cols.length >= 2 && shown.length) exports.push({ label: famName[fam] || fam, cols, rows: shown });
      if (cols.length < 2) {
        return card(`${famName[fam] || fam}: ${cols.map((s) => s.name).join(', ') || 'no server'}`, empty('Only one server of this engine',
          `Select another ${famName[fam] || fam} server to compare with ${cols.length ? cols[0].name : 'it'}.`));
      }
      const listed = shown.slice(0, 500);
      const headBox = h('input', { type: 'checkbox', 'aria-label': `Pick all ${listed.length} parameters shown`, title: 'Pick all shown / none',
        onchange: (e) => { listed.forEach((r) => (e.target.checked ? picked.add(r.name) : picked.delete(r.name))); draw(); } });
      const syncHead = () => { const n = listed.filter((r) => picked.has(r.name)).length; headBox.checked = n > 0 && n === listed.length; headBox.indeterminate = n > 0 && n < listed.length; };
      syncHead();
      const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
      return card(`${famName[fam] || fam}: ${onlyPicked ? plural(shown.length, 'picked parameter')
        : `${pickedRows.length ? `${pickedRows.length} picked + ` : ''}${found.length} of ${rows.length} parameters${onlyDiff ? ' that differ' : ''}`}`,
        shown.length ? h('div', { class: 'tablewrap cmp-wrap' }, h('table', { class: 'grid cmp' },
          h('thead', {}, h('tr', {}, h('th', {}, headBox), h('th', { text: 'Parameter' }), cols.map((s) => h('th', { title: `${s.engine} ${s.version}` }, s.name, h('div', { class: 'muted small', text: s.version }))))),
          h('tbody', {}, listed.map((r) => {
            const common = r.differs ? majority(r) : undefined;
            return h('tr', { class: picked.has(r.name) ? 'picked' : '' },
              h('td', {}, h('input', { type: 'checkbox', 'aria-label': `Pick ${r.name}`, checked: picked.has(r.name),
                onchange: (e) => { if (e.target.checked) picked.add(r.name); else picked.delete(r.name); if (!picked.size) onlyPicked = false; draw(); } })),
              h('td', { class: 'mono', title: r.description }, r.name, h('div', { class: 'muted small', text: `${r.category}${r.apply === 'static' ? ' · needs a restart' : ''}` })),
              cols.map((s) => {
                const v = r.values[s.name];
                return h('td', { class: `mono ${v === undefined ? 'missing' : common !== undefined && String(v) !== common ? 'diff' : ''}`, title: v === undefined ? 'Not a parameter of this server' : `source: ${r.sources[s.name] || ''}`,
                  text: v === undefined ? '—' : String(v) });
              }));
          })))) : onlyPicked ? empty('None of the picked parameters', `The ${famName[fam] || fam} servers do not have them${q ? ', or the search hides them' : ''}.`)
          : empty(onlyDiff ? 'No differences' : 'Nothing matches', onlyDiff ? 'All the selected servers have the same values.' : 'Change the search.'));
    });
    const pickBar = h('div', { class: 'pickbar' });
    function drawPick() {
      pickBar.classList.toggle('hint', !picked.size);
      put(pickBar, picked.size ? h('div', { class: 'pick-list' }, h('strong', { text: `${picked.size} picked:` }),
        [...picked].map((n) => h('span', { class: 'chip cmp-chip' }, h('span', { class: 'mono', text: n }),
          h('button', { type: 'button', class: 'iconbtn', title: `Take ${n} out`, 'aria-label': `Take ${n} out`,
            onclick: () => { picked.delete(n); if (!picked.size) onlyPicked = false; draw(); } }, icon('x', 12))))) : null,
      picked.size ? h('div', { class: 'pick-acts' },
        h('button', { class: 'btn', type: 'button', title: onlyPicked ? 'Back to every parameter' : 'Show just these, the same or not',
          onclick: () => { onlyPicked = !onlyPicked; draw(); } }, onlyPicked ? 'Show all parameters' : 'Compare only these'),
        h('button', { class: 'btn primary', type: 'button', onclick: () => {
          const rows = Object.values(data.families).flat();
          changes = [...picked].map((n) => ({ name: n, value: (() => { const r = rows.find((x) => x.name === n); const vals = Object.values(r.values); return vals.length ? String(vals[0]) : ''; })() }));
          tab = 'change'; drawTabs(); draw();
        } }, 'Change them on all'),
        h('button', { class: 'linkbtn', type: 'button', text: 'Clear', onclick: () => { picked = new Set(); onlyPicked = false; draw(); } }))
        : h('span', { class: 'muted small', text: 'Tick parameters, or pick them from the search list, to compare just those or change them on all servers.' }));
    }
    drawPick();
    put(host,
      h('div', { class: 'toolbar' },
        qBox,
        h('label', { class: 'inline', title: onlyPicked ? 'The picked parameters are all shown, the same or not' : '' },
          h('input', { type: 'checkbox', checked: onlyDiff, disabled: onlyPicked, onchange: (e) => { onlyDiff = e.target.checked; draw(); } }), ' Only differences'),
        h('span', { style: 'flex:1' }),
        h('span', { class: 'muted small', text: Number.isFinite(oldest) ? `Values from ${relTime(oldest)}` : '' }),
        exportMenu(exports, { oldest, user: store.user?.username,
          filter: onlyPicked ? [`${picked.size} picked parameter${picked.size === 1 ? '' : 's'}`, q ? `search "${q}"` : ''].filter(Boolean).join(', ')
            : [picked.size ? `${picked.size} picked` : '', q ? `search "${q}"` : '', onlyDiff ? 'only differences' : ''].filter(Boolean).join(', ') || 'all parameters' }),
        h('button', { class: 'btn', type: 'button', onclick: () => compare(true) }, icon('refresh', 14), 'Read again from the servers')),
      pickBar,
      failed.length ? h('div', { class: 'banner warn' }, icon('warn'), h('div', {}, h('strong', { text: `${failed.length} of ${list.length} could not be compared: ` }),
        failed.map((s) => `${s.name} (${s.error})`).join('; '))) : null,
      ...sections);
  }

  function drawChange() {
    const list = selection.servers(store);
    if (!data || data.names !== selection.names.join('|')) {          // the parameters of the selection, to choose from
      put(host, h('div', { class: 'muted pad', text: 'Reading the parameters of the selected servers...' }));
      v1.fleetCompare({ servers: selection.names, fresh: false })
        .then((d) => { data = d; data.names = selection.names.join('|'); if (host.isConnected) draw(); })
        .catch((e) => put(host, card('', empty('The parameters could not be read', e.message))));
      return;
    }
    // every parameter that can be changed on the selected servers (read-only ones are left out)
    const meta = new Map();
    for (const [fam, frows] of Object.entries(data.families)) {
      for (const r of frows) if (r.apply !== 'readonly' && !meta.has(r.name)) meta.set(r.name, { ...r, fam });
    }
    const readable = data.servers.filter((s) => !s.error).map((s) => s.name);
    const out = h('div');
    const previewBtn = h('button', { class: 'btn primary', type: 'button', onclick: preview }, `Preview on ${list.length} server${list.length === 1 ? '' : 's'}`);
    const rows = h('div', { class: 'chg-rows' });
    const check = (c) => {
      if (!c.name) return 'Choose a parameter from the list.';
      const m = meta.get(c.name);
      return m ? valueProblem(m, c.value) : 'Not a parameter of the selected servers: choose one from the list.';
    };
    const sync = () => { previewBtn.disabled = !changes.length || changes.some((c) => check(c)); };
    const common = (m) => {
      const n = new Map(); Object.values(m.values).forEach((v) => n.set(String(v), (n.get(String(v)) || 0) + 1));
      return [...n.entries()].sort((a, b) => b[1] - a[1])[0]?.[0] || '';
    };

    function picker(c) {
      const input = h('input', { type: 'text', class: 'mono', placeholder: 'Search a parameter by name or category', 'aria-label': 'Parameter',
        autocomplete: 'off', spellcheck: 'false', value: c.name, role: 'combobox', 'aria-expanded': 'false' });
      const pop = h('div', { class: 'pp-list', hidden: true, role: 'listbox' });
      let items = []; let at = 0;
      const render = () => put(pop, items.length ? items.map((m, i) => h('div', { class: `pp-item${i === at ? ' on' : ''}`, role: 'option', 'aria-selected': String(i === at),
        onmousedown: (e) => { e.preventDefault(); pick(m); } },
      h('span', { class: 'mono', text: m.name }), h('span', { class: 'muted pp-cat', text: m.category }),
      m.apply === 'static' ? h('span', { class: 'chip warn', text: 'restart' }) : null, m.differs ? h('span', { class: 'chip', text: 'differs' }) : null))
        : h('div', { class: 'muted pad', text: 'No parameter matches.' }));
      const show = () => {
        const q = input.value.trim().toLowerCase();
        items = [...meta.values()].filter((m) => !q || m.name.includes(q) || m.category.toLowerCase().includes(q))
          .sort((a, b) => (a.name.startsWith(q) ? 0 : 1) - (b.name.startsWith(q) ? 0 : 1) || a.name.localeCompare(b.name)).slice(0, 80);
        at = 0; render(); pop.hidden = false; input.setAttribute('aria-expanded', 'true');
      };
      const hide = () => { pop.hidden = true; input.setAttribute('aria-expanded', 'false'); };
      function pick(m) {
        hide();
        if (c.name === m.name && c.picked) return;              // already this one (typed out in full is not yet picked)
        if (c.name !== m.name || c.value === '') c.value = common(m);
        c.name = m.name; c.picked = true;
        drawRows();
        const v = rows.querySelector(`[data-row="${changes.indexOf(c)}"] .chg-value`);
        if (v) v.focus();
      }
      input.addEventListener('focus', show);
      input.addEventListener('input', () => { c.name = meta.has(input.value.trim()) ? input.value.trim() : ''; c.picked = false; show(); sync(); });
      input.addEventListener('blur', () => setTimeout(() => { hide(); if (meta.has(input.value.trim()) && !c.picked) pick(meta.get(input.value.trim())); }, 120));
      input.addEventListener('keydown', (e) => {
        if (pop.hidden && e.key === 'ArrowDown') { show(); return; }
        if (e.key === 'ArrowDown') { e.preventDefault(); at = Math.min(items.length - 1, at + 1); render(); pop.children[at]?.scrollIntoView({ block: 'nearest' }); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); at = Math.max(0, at - 1); render(); pop.children[at]?.scrollIntoView({ block: 'nearest' }); }
        else if (e.key === 'Enter' && items[at]) { e.preventDefault(); pick(items[at]); }
        else if (e.key === 'Escape') hide();
      });
      return h('div', { class: 'pp' }, input, pop);
    }

    function valueEditor(c, m) {
      const err = h('div', { class: 'chg-err' });
      const update = () => { const p = check(c); err.textContent = c.value === '' ? '' : (p || ''); sync(); };
      let el;
      const choices = m && (m.enumvals && m.enumvals.length ? m.enumvals : m.vartype === 'bool' ? ['on', 'off'] : null);
      if (!m) {
        el = h('input', { type: 'text', class: 'mono chg-value', placeholder: 'choose a parameter first', disabled: true, 'aria-label': 'New value' });
      } else if (choices) {
        el = h('select', { class: 'chg-value', 'aria-label': 'New value', onchange: (e) => { c.value = e.target.value; update(); } },
          choices.map((v) => h('option', { value: v, text: v, selected: String(c.value).toLowerCase() === String(v).toLowerCase() })));
        if (!choices.some((v) => String(v).toLowerCase() === String(c.value).toLowerCase())) c.value = choices[0];
      } else {
        el = h('input', { type: 'text', class: 'mono chg-value', 'aria-label': 'New value', value: c.value, placeholder: hintOf(m),
          oninput: (e) => { c.value = e.target.value.trim(); update(); } });
      }
      update();
      return [el, err];
    }

    function drawRows() {
      put(rows, ...changes.map((c, i) => {
        const m = meta.get(c.name);
        const [valueEl, err] = valueEditor(c, m);
        const missing = m ? readable.filter((n) => !(n in m.values)) : [];
        const now = m ? Object.entries(m.values).map(([n, v]) => `${n}: ${v}${m.unit ? ` ${m.unit}` : ''}`).join(' · ') : '';
        return h('div', { class: 'chg-item', 'data-row': String(i) },
          h('div', { class: 'chg-row' }, picker(c), h('span', { class: 'muted', text: '=' }), valueEl,
            changes.length > 1 ? h('button', { class: 'iconbtn', type: 'button', 'aria-label': 'Remove this parameter', onclick: () => { changes.splice(i, 1); drawRows(); sync(); } }, icon('x', 14)) : h('span')),
          err,
          m ? h('div', { class: 'chg-info' },
            m.description ? h('div', { text: m.description }) : null,
            h('div', {}, h('span', { class: 'muted', text: allowedOf(m).startsWith('Options') ? '' : 'Allowed: ' }), h('strong', { class: 'allowed', text: allowedOf(m) })),
            h('div', {}, h('span', { class: 'muted', text: 'Now: ' }), h('span', { class: 'mono', text: now }),
              m.apply === 'static' ? h('span', { class: 'chip warn', style: 'margin-left:8px', text: 'needs a restart to take effect' }) : null,
              m.default ? h('span', { class: 'muted', text: ` · default ${m.default}${m.unit ? ` ${m.unit}` : ''}` }) : null),
            missing.length ? h('div', { class: 'muted', text: `Not a parameter of ${missing.join(', ')}: they are left out.` }) : null) : null);
      }));
      sync();
    }
    drawRows();
    const params = () => Object.fromEntries(changes.filter((c) => c.name && String(c.value).trim()).map((c) => [c.name, String(c.value).trim()]));
    const opt = (name, value, cur, label, text, set) => h('label', {}, h('input', { type: 'radio', name, checked: cur === value, onchange: () => set(value) }), h('span', {}, h('strong', { text: label }), text ? ` ${text}` : ''));
    put(host,
      card('Set on every selected server', h('div', { class: 'bd' }, rows,
        h('button', { class: 'linkbtn', type: 'button', text: '+ Another parameter', onclick: () => { changes.push({ name: '', value: '' }); drawRows(); } }),
        h('div', { class: 'run-how', style: 'margin-top:14px' },
          opt('apply', 'none', apply, 'Save only', 'applies at the next reload or restart', (v) => { apply = v; }),
          opt('apply', 'reload', apply, 'Save and reload', 'no one is disconnected; restart-only settings wait', (v) => { apply = v; }),
          opt('apply', 'restart', apply, 'Save and restart', 'every setting takes effect; clients are disconnected', (v) => { apply = v; })),
        h('div', { class: 'run-how' },
          opt('how', 'rolling', mode, 'One at a time', '', (v) => { mode = v; draw(); }), opt('how', 'parallel', mode, 'All at once', '', (v) => { mode = v; draw(); }),
          mode === 'rolling' ? h('label', {}, h('input', { type: 'checkbox', checked: stop, onchange: (e) => { stop = e.target.checked; } }), h('span', { text: 'Stop at the first failure' })) : null),
        h('div', { style: 'margin-top:12px' }, previewBtn))),
      out);
    async function preview() {
      const p = params();
      const bad = changes.find((c) => check(c));
      if (bad || !Object.keys(p).length) { toast(bad ? `${bad.name || 'Parameter'}: ${check(bad)}` : 'Choose a parameter and its new value.', 'bad'); return; }
      put(out, h('div', { class: 'muted pad', text: 'Checking every server...' }));
      let r;
      try { r = await v1.fleetParamPreview({ servers: selection.names, params: p, apply }); } catch (e) { put(out, card('', empty('Could not check', e.message))); return; }
      const ok = r.servers.filter((s) => !s.reason);
      const cell = (s) => [h('td', {}, s.changes.map((c) => h('div', { class: 'mono small' }, `${c.name}: `,
        h('span', { class: c.same ? 'muted' : 'oldv', text: c.now === null ? '?' : `${c.now}${c.unit ? ` ${c.unit}` : ''}` }), ' → ', h('strong', { text: c.new }),
        c.same ? h('span', { class: 'muted', text: ' (no change)' }) : null, c.apply === 'static' && apply !== 'restart' ? h('span', { class: 'chip warn', text: 'needs a restart' }) : null)))];
      put(out, card(`${ok.length} of ${r.servers.length} can take the change`, h('div', {},
        readyTable(r.servers.map((s) => ({ ...s, status: (list.find((x) => x.name === s.name) || {}).status })), ['Now → new'], cell),
        h('div', { class: 'bd', style: 'display:flex;gap:10px;align-items:center' },
          h('button', { class: `btn ${apply === 'restart' ? 'danger' : 'primary'}`, type: 'button', disabled: !ok.length, onclick: () => run(ok.map((s) => s.name), p) },
            `Apply to ${ok.length} server${ok.length === 1 ? '' : 's'}`),
          h('span', { class: 'muted small', text: 'Each server: backup, checked file, put back automatically if the database refuses the value.' })))));
    }
    async function run(names, p) {
      if (apply === 'restart' && !(await confirmDialog({ title: `Change and restart ${names.length} database${names.length === 1 ? '' : 's'}?`, danger: true, confirmLabel: 'Apply and restart',
        message: `${Object.entries(p).map(([k, v]) => `${k} = ${v}`).join(', ')} on ${names.join(', ')}. Clients are disconnected while each restarts.` }))) return;
      try {
        const r = await v1.fleetParamChange({ servers: names, params: p, apply, mode, stop_on_failure: stop });
        track(r.operation);
        data = null;                     // the values changed: compare reads them again
        put(out, card('Applying: live', h('div', { class: 'bd' }, lanes(r.operation, () => store.refreshServers()))));
      } catch (e) { toast(e.message, 'bad', 9000); }
    }
  }

  function draw() {
    if (!selection.size()) { put(host, needSelection(store, 'compare or change')); return; }
    if (tab === 'compare') drawCompare(); else drawChange();
  }
  let stale = false;
  const off = selection.onChange(() => { if (host.isConnected) draw(); else stale = true; });
  drawTabs(); draw();
  const page = h('div', { class: 'page' }, header('Parameters', 'Compare the selected servers side by side, or set the same value on all of them.', 'pulse'),
    h('div', { class: 'toolbar' }, tabs), host);
  page.onShown = () => { if (stale) { stale = false; draw(); } };
  page.dispose = off;
  return page;
}

// ---------------------------------------------------------------- Groups
export async function renderFleetGroups({ store, navigate }) {
  await store.refreshServers();
  const host = h('div');
  async function load() {
    let r;
    try { r = await v1.fleetGroups(); } catch (e) { put(host, card('', empty('Groups could not be read', e.message))); return; }
    const may = r.may_change;
    const edit = (g) => {
      const name = h('input', { type: 'text', value: g ? g.name : '', 'aria-label': 'Group name', maxlength: 60, placeholder: 'Group name' });
      const chosen = new Set(g ? g.servers : selection.names);
      let fq = '';
      const head = h('div', { class: 'field-label', style: 'margin:14px 0 6px' });
      const list = h('div', { class: 'pick-list', style: 'max-height:38vh' });
      const filter = h('input', { type: 'search', placeholder: 'Filter by name, engine, version or tag', 'aria-label': 'Filter servers', oninput: (e) => { fq = e.target.value.trim().toLowerCase(); drawList(); } });
      const tagsOf = (s) => Object.entries(s.custom || {}).map(([k, v]) => (v ? `${k}: ${v}` : k));
      const drawList = () => {
        const shown = store.servers.filter((s) => !fq || `${s.name} ${s.engine.name} ${s.version} ${tagsOf(s).join(' ')}`.toLowerCase().includes(fq));
        const allOn = shown.length && shown.every((s) => chosen.has(s.name));
        head.textContent = `Servers (${chosen.size} chosen)`;
        list.replaceChildren(
          h('label', { class: 'pick-row head' }, h('input', { type: 'checkbox', checked: allOn, onchange: (e) => { shown.forEach((s) => (e.target.checked ? chosen.add(s.name) : chosen.delete(s.name))); drawList(); } }),
            h('span', { text: `All shown (${shown.length})` })),
          ...shown.map((s) => h('label', { class: 'pick-row' },
            h('input', { type: 'checkbox', checked: chosen.has(s.name), onchange: (e) => { if (e.target.checked) chosen.add(s.name); else chosen.delete(s.name); head.textContent = `Servers (${chosen.size} chosen)`; } }),
            h('span', { class: `dot ${s.status}` }), h('strong', { text: s.name }), h('span', { class: 'muted', text: `${s.engine.name} ${s.version || ''}` }),
            h('span', { class: 'pick-tags', text: tagsOf(s).join(' · ') }))));
      };
      drawList();
      dialog({
        title: g ? 'Edit group' : 'New group', wide: true,
        body: h('div', {}, name, head, filter, h('div', { style: 'height:8px' }), list,
          selection.size() ? h('button', { class: 'linkbtn', type: 'button', style: 'margin-top:8px', text: `Tick the ${selection.size()} selected in the dock`, onclick: () => { selection.names.forEach((n) => chosen.add(n)); drawList(); } }) : null),
        actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }), h('button', { class: 'btn primary', text: 'Save', onclick: async () => {
          try {
            const servers = [...chosen];
            if (g) await v1.updateFleetGroup(g.id, { name: name.value, servers }); else await v1.createFleetGroup({ name: name.value, servers });
            toast('Group saved.', 'ok'); close(); load();
          } catch (e) { toast(e.message, 'bad'); }
        } })],
      });
    };
    put(host,
      may ? h('div', { class: 'toolbar' }, h('button', { class: 'btn primary', type: 'button', onclick: () => edit(null) }, icon('plus', 14), 'New group')) : null,
      card('', r.groups.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Group', 'Servers', 'Saved', ''].map((t) => h('th', { text: t })))),
        h('tbody', {}, r.groups.map((g) => h('tr', {},
          h('td', {}, h('strong', { text: g.name })), h('td', { style: 'white-space:normal' }, h('span', { text: `${g.servers.length}: ` }), h('span', { class: 'muted', text: g.servers.join(', ') })),
          h('td', { class: 'muted', text: `${g.by || ''} ${g.at ? relTime(g.at) : ''}` }),
          h('td', { class: 'nowrap' },
            h('button', { class: 'btn', type: 'button', onclick: () => { selection.set(g.servers); toast(`${g.name}: ${g.servers.length} servers selected.`, 'ok'); navigate('#/fleet'); } }, 'Select'),
            may ? h('button', { class: 'linkbtn', style: 'margin-left:10px', type: 'button', text: 'Edit', onclick: () => edit(g) }) : null,
            may ? h('button', { class: 'linkbtn', style: 'margin-left:10px;color:var(--bad)', type: 'button', text: 'Delete', onclick: async () => {
              if (!(await confirmDialog({ title: `Delete the group "${g.name}"?`, message: 'Only the group is deleted; the servers stay.', confirmLabel: 'Delete', danger: true }))) return;
              try { await v1.deleteFleetGroup(g.id); load(); } catch (e) { toast(e.message, 'bad'); }
            } }) : null)))))) : empty('No groups yet', 'A group is a saved set of servers you can select again in one click: for example "DR drill" or "prod PostgreSQL 16".')));
  }
  await load();
  return h('div', { class: 'page' }, header('Groups', 'Saved selections of servers, shared by everyone using the portal.', 'list'), host);
}

export { major };

// ---------------------------------------------------------------- what a parameter's new value must look like
// From the server's own description of the parameter (type, allowed values, limits, unit). PostgreSQL takes a number
// in the parameter's unit or with a unit of its own (8MB, 30s); MySQL / MariaDB take a number, or with K, M or G.
const MEM = { B: 1 / 1024, kB: 1, MB: 1024, GB: 1024 ** 2, TB: 1024 ** 3 };
const TIME = { us: 0.001, ms: 1, s: 1000, min: 60000, h: 3600000, d: 86400000 };
const unitBase = (u) => {                                 // "8kB" -> {table: MEM, size: 8}
  const m = String(u || '').match(/^(\d*)\s*(B|kB|MB|GB|TB|us|ms|s|min|h|d)$/);
  if (!m) return null;
  return { table: MEM[m[2]] !== undefined ? MEM : TIME, size: Number(m[1] || 1) * (MEM[m[2]] ?? TIME[m[2]]) };
};
// a limit in the parameter's unit, in plain size or time: 16 (8kB pages) -> "128kB", 2147483647 (ms) -> "24.9d"
function human(n, unit) {
  const base = unitBase(unit);
  if (!base || n === '' || n === null) return `${n}${unit ? ` ${unit}` : ''}`;
  const v = Number(n) * base.size;
  const steps = base.table === MEM ? [['TB', 1024 ** 3], ['GB', 1024 ** 2], ['MB', 1024], ['kB', 1]] : [['d', 86400000], ['h', 3600000], ['min', 60000], ['s', 1000], ['ms', 1]];
  const [u, f] = steps.find(([, f2]) => Math.abs(v) >= f2) || steps[steps.length - 1];
  const x = v / f;
  return `${Number.isInteger(x) ? x : x.toFixed(1)}${u}`;
}
function hintOf(m) {
  if (m.vartype === 'integer' || m.vartype === 'real') {
    const lim = m.min_val !== '' && m.max_val !== '' ? `${m.min_val} to ${m.max_val}` : 'a number';
    if (m.fam !== 'postgresql') return `${lim} (or with K, M, G)`;
    return `${lim}${m.unit ? ` ${m.unit}` : ''}${unitBase(m.unit) ? `, or with a unit (${unitBase(m.unit).table === MEM ? '8MB, 1GB' : '30s, 5min'})` : ''}`;
  }
  return m.vartype === 'string' ? 'text' : 'value';
}
// the range or the options of a parameter, in words, shown under its value
function allowedOf(m) {
  const choices = m.enumvals && m.enumvals.length ? m.enumvals : m.vartype === 'bool' ? ['on', 'off'] : null;
  if (choices) return `Options: ${choices.join(', ')}`;
  if (m.vartype === 'integer' || m.vartype === 'real') {
    const kind = m.vartype === 'integer' ? 'whole number' : 'number';
    const base = unitBase(m.unit);
    const pages = /^\d/.test(m.unit || '') ? ` (counted in ${m.unit} pages)` : '';
    const lim = m.min_val !== '' && m.max_val !== '' ? (m.fam === 'postgresql' && base ? `${human(m.min_val, m.unit)} to ${human(m.max_val, m.unit)}${pages}` : `${m.min_val} to ${m.max_val}${m.unit ? ` ${m.unit}` : ''}`)
      : `any ${kind}${m.unit ? ` in ${m.unit}` : ''}`;
    if (m.fam !== 'postgresql') return `${lim} (a ${kind}; K, M or G allowed)`;
    return `${lim} (a ${kind}${base ? `; or with a unit, e.g. ${base.table === MEM ? '8MB, 1GB' : '30s, 5min'}` : ''})`;
  }
  return 'Text, one line';
}
function valueProblem(m, raw) {
  const v = String(raw ?? '').trim();
  if (!v) return 'Enter a value.';
  if (v.length > 1000 || /[\r\n]/.test(v)) return 'One line of at most 1,000 characters.';
  const choices = m.enumvals && m.enumvals.length ? m.enumvals : m.vartype === 'bool' ? ['on', 'off', 'true', 'false', 'yes', 'no', '1', '0'] : null;
  if (choices) return choices.some((c) => String(c).toLowerCase() === v.toLowerCase()) ? null : `Choose one of: ${choices.slice(0, 8).join(', ')}.`;
  if (m.vartype !== 'integer' && m.vartype !== 'real') return null;
  let n = null;
  if (/^-?\d+(\.\d+)?$/.test(v)) n = Number(v);
  else if (m.fam === 'postgresql') {
    const w = v.match(/^(-?\d+(?:\.\d+)?)\s*(B|kB|MB|GB|TB|us|ms|s|min|h|d)$/);
    const base = unitBase(m.unit);
    if (!w || !base) return m.unit ? `A number in ${m.unit}${base ? ', or with a unit like ' + (base.table === MEM ? '8MB' : '30s') : ''}.` : 'A number.';
    const table = MEM[w[2]] !== undefined ? MEM : TIME;
    if (table !== base.table) return `This parameter is ${base.table === MEM ? 'a size' : 'a time'}: use ${base.table === MEM ? 'kB, MB or GB' : 'ms, s, min or h'}.`;
    n = (Number(w[1]) * table[w[2]]) / base.size;
  } else {
    const w = v.match(/^(\d+)\s*([KMGkmg])$/);
    if (!w) return 'A number (or with K, M or G).';
    n = Number(w[1]) * 1024 ** ('KMG'.indexOf(w[2].toUpperCase()) + 1);
  }
  if (m.vartype === 'integer' && !Number.isInteger(n) && /^-?\d+(\.\d+)?$/.test(v)) return 'A whole number.';
  const lim = (x) => (m.fam === 'postgresql' && unitBase(m.unit) ? human(x, m.unit) : `${x}${m.unit ? ` ${m.unit}` : ''}`);
  if (m.min_val !== '' && n < Number(m.min_val)) return `At least ${lim(m.min_val)}.`;
  if (m.max_val !== '' && n > Number(m.max_val)) return `At most ${lim(m.max_val)}.`;
  return null;
}
