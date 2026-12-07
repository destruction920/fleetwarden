// SQL reader: one read-only statement on many databases across many servers.
//
// Top-down workbench: a scope bar (engine, servers as chips, databases), a full-width editor with query
// pills, and results in three views (rows, per database, log). Queries run in read-only sessions with a
// time limit and a row cap; results stream in while the run is going.
import { api } from '../api.js';
import { dialog, h, icon, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';
import { selection } from '../fleetsel.js';

const TABS = 3;
// kept while the portal is open, so moving to another page and back loses nothing: one for fleet mode (many
// servers), one per server for the server's own SQL reader section
const newState = () => ({
  engine: '', selected: new Set(), scope: 'filter', filter: '', dbs: {}, dbChosen: {},
  active: 0, view: 'rows',
  tabs: Array.from({ length: TABS }, () => ({ sql: '', run: null, logSeen: 0, log: [] })),
  withServer: true, withDatabase: true, maxRows: 10000, timeout: 60, csvName: '',
});
const fleetState = newState();
const serverStates = new Map();
const fmt = (n) => Number(n || 0).toLocaleString();
const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many}`;

function wideDialog(opts) {
  const close = dialog(opts);
  const all = document.querySelectorAll('.overlay .dialog');
  if (all.length) all[all.length - 1].classList.add('wide');
  return close;
}

// A server's own SQL reader: the same workbench, locked to that server (all or chosen databases on it).
export async function drawServerSql({ server, body, store }) {
  if (!store.can('sql.read', server)) { body.replaceChildren(card('', empty('You cannot use the SQL reader on this server', 'It needs the "Run read-only SQL" permission.'))); return; }
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to query it.'))); return; }
  body.replaceChildren(await renderSqlReader({ store, server }));
}

export async function renderSqlReader({ store, server = null }) {
  if (!server && !store.canAnywhere('sql.read')) return h('div', { class: 'page' }, card('', empty('You cannot use the SQL reader', 'The SQL reader runs queries with the database\'s administrative account.')));
  if (server && !serverStates.has(server.name)) serverStates.set(server.name, newState());
  const state = server ? serverStates.get(server.name) : fleetState;
  let groups = [];
  try { groups = (await api.get('/api/v1/sql/targets')).groups; } catch (e) { toast(e.message, 'bad'); }
  const usable = (g) => g.servers.filter((s) => s.available);
  const known = new Set(groups.flatMap((g) => usable(g).map((s) => s.name)));
  if (server) {                          // locked to this server
    if (!known.has(server.name)) return card('', empty('This server cannot be queried now', 'It is excluded, in conflict or its database login is not saved.'));
    state.selected = new Set([server.name]);
    state.engine = (groups.find((g) => g.servers.some((s) => s.name === server.name)) || {}).engine || '';
    state.withServer = false;
  }
  [...state.selected].forEach((n) => { if (!known.has(n)) state.selected.delete(n); });
  if (state.engine && !groups.some((g) => g.engine === state.engine)) state.engine = '';
  const engineOf = (name) => (groups.find((g) => g.servers.some((s) => s.name === name)) || {}).name || '';
  // fleet mode: start from the servers chosen in the dock (those of the engine most of them run; one engine per query)
  const dock = server ? [] : selection.names.filter((n) => known.has(n));
  if (dock.length && state.dockSig !== dock.join('|')) {
    state.dockSig = dock.join('|');
    const idOf = (n) => (groups.find((g) => g.servers.some((s) => s.name === n)) || {}).engine;
    const tally = new Map(); dock.forEach((n) => tally.set(idOf(n), (tally.get(idOf(n)) || 0) + 1));
    const top = [...tally.entries()].sort((a, b) => b[1] - a[1])[0][0];
    state.engine = top || state.engine;
    state.selected = new Set(dock.filter((n) => idOf(n) === top));
  }

  // ----------------------------------------------------------------- scope bar
  const engineSeg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Engine' });
  const chips = h('div', { class: 'wb-chips' });
  const dbScope = h('div', { class: 'wb-dbscope' });
  const countBadge = h('div', { class: 'wb-count' });

  function drawEngines() {
    engineSeg.replaceChildren(...[['', 'All engines'], ...groups.map((g) => [g.engine, g.name])].map(([id, label]) => h('button', {
      type: 'button', class: state.engine === id ? 'on' : '', text: label,
      onclick: () => { state.engine = id; if (id) [...state.selected].forEach((n) => { if (!groups.find((g) => g.engine === id).servers.some((s) => s.name === n)) state.selected.delete(n); }); changed(); },
    })));
  }
  function drawChips() {
    const names = [...state.selected].sort();
    chips.replaceChildren(
      ...names.map((n) => h('span', { class: 'wb-chip', title: engineOf(n) }, h('span', { class: 'mono', text: n }),
        h('button', { type: 'button', 'aria-label': `Remove ${n}`, onclick: () => { state.selected.delete(n); changed(); } }, icon('x', 12)))),
      h('button', { type: 'button', class: 'wb-add', onclick: pickServers }, icon('plus', 14), names.length ? 'Add or remove' : 'Choose servers'));
  }
  function pickServers() {
    const chosen = new Set(state.selected);
    const search = h('input', { type: 'search', placeholder: 'Search servers', 'aria-label': 'Search servers' });
    const list = h('div', { class: 'wb-pick' });
    const visibleGroups = () => groups.filter((g) => !state.engine || g.engine === state.engine);
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      list.replaceChildren(...visibleGroups().map((g) => {
        const shown = g.servers.filter((s) => !q || s.name.toLowerCase().includes(q));
        if (!shown.length) return null;
        const avail = shown.filter((s) => s.available);
        const allOn = avail.length && avail.every((s) => chosen.has(s.name));
        return h('section', {},
          h('header', {}, h('strong', { text: g.name }), h('span', { class: 'muted', text: `${avail.filter((s) => chosen.has(s.name)).length}/${avail.length}` }),
            h('button', { type: 'button', class: 'linkbtn', text: allOn ? 'Clear' : 'Select all', onclick: () => { avail.forEach((s) => (allOn ? chosen.delete(s.name) : chosen.add(s.name))); draw(); } })),
          h('div', { class: 'wb-pick-grid' }, shown.map((s) => h('label', { class: `wb-pick-item ${s.available ? '' : 'off'}`, title: s.available ? '' : 'Excluded from fleet operations' },
            h('input', { type: 'checkbox', checked: chosen.has(s.name), disabled: !s.available, onchange: (e) => { (e.target.checked ? chosen.add(s.name) : chosen.delete(s.name)); draw(); } }),
            h('span', { class: `dot ${s.status}` }), h('span', { class: 'grow mono', text: s.name }), h('span', { class: 'muted', text: s.version || '' })))));
      }).filter(Boolean));
      if (!list.childNodes.length) list.replaceChildren(h('div', { class: 'muted', style: 'padding:12px', text: groups.length ? 'No server matches.' : 'No servers yet. Add one under Servers.' }));
    };
    search.addEventListener('input', draw);
    draw();
    wideDialog({
      title: 'Choose servers',
      body: h('div', {}, search, list),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Use these servers', onclick: () => { state.selected = chosen; close(); changed(); } })],
    });
    setTimeout(() => search.focus(), 50);
  }
  function drawDbScope() {
    const picked = [...state.selected].reduce((a, s) => a + ((state.dbChosen[s] && state.dbChosen[s].size) || 0), 0);
    dbScope.replaceChildren(
      h('div', { class: 'seg', role: 'group', 'aria-label': 'Databases' },
        h('button', { type: 'button', class: state.scope === 'filter' ? 'on' : '', text: 'All matching', onclick: () => { state.scope = 'filter'; changed(); } }),
        h('button', { type: 'button', class: state.scope === 'pick' ? 'on' : '', text: picked ? `Chosen (${picked})` : 'Choose...', onclick: pickDatabases })),
      h('input', { type: 'text', class: 'mono', value: state.filter, placeholder: 'filter, e.g. %-PROD, INTERNAL-%', 'aria-label': 'Database filter', spellcheck: 'false',
        title: 'Comma-separated; % matches any text. Empty: every database.',
        oninput: (e) => { state.filter = e.target.value; drawCount(); }, onchange: () => { state.dbs = {}; drawCount(); } }));
  }
  async function pickDatabases() {
    if (!state.selected.size) { toast('Choose servers first.', 'bad'); return; }
    const body = h('div', {}, h('div', { class: 'muted', style: 'padding:8px 0', text: 'Reading the databases from the chosen servers...' }));
    const close = wideDialog({
      title: 'Choose databases',
      body,
      actions: (c) => [h('button', { class: 'btn', text: 'Cancel', onclick: c }),
        h('button', { class: 'btn primary', text: 'Use the ticked databases', onclick: () => { state.dbChosen = temp; state.scope = Object.values(temp).some((x) => x.size) ? 'pick' : 'filter'; c(); changed(); } })],
    });
    const temp = Object.fromEntries(Object.entries(state.dbChosen).map(([k, v]) => [k, new Set(v)]));
    try {
      const res = await api.post('/api/v1/sql/databases', { servers: [...state.selected], filter: state.filter });
      res.servers.forEach((s) => { state.dbs[s.name] = s; });
    } catch (e) { body.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: e.message }))); return close; }
    const search = h('input', { type: 'search', placeholder: 'Search databases', 'aria-label': 'Search databases' });
    const list = h('div', { class: 'wb-pick' });
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      list.replaceChildren(...[...state.selected].sort().map((n) => {
        const info = state.dbs[n] || { databases: [], error: 'Not loaded' };
        const set = temp[n] || (temp[n] = new Set());
        const shown = info.databases.filter((d) => !q || d.toLowerCase().includes(q));
        const allOn = shown.length && shown.every((d) => set.has(d));
        return h('section', {},
          h('header', {}, h('strong', { class: 'mono', text: n }), h('span', { class: 'muted', text: info.error ? 'could not be read' : `${set.size}/${info.databases.length}` }),
            info.error ? null : h('button', { type: 'button', class: 'linkbtn', text: allOn ? 'Clear' : 'Select all', onclick: () => { shown.forEach((d) => (allOn ? set.delete(d) : set.add(d))); draw(); } })),
          info.error ? h('div', { class: 'sqlr-err', text: info.error })
            : h('div', { class: 'wb-pick-grid' }, shown.map((d) => h('label', { class: 'wb-pick-item' },
              h('input', { type: 'checkbox', checked: set.has(d), onchange: (e) => { (e.target.checked ? set.add(d) : set.delete(d)); draw(); } }),
              h('span', { class: 'grow mono', text: d })))));
      }));
    };
    search.addEventListener('input', draw);
    draw();
    body.replaceChildren(h('p', { class: 'muted', style: 'margin-top:0', text: `Databases matching ${state.filter.trim() ? `"${state.filter.trim()}"` : 'any name'}. A server with none ticked runs on all of its matching databases.` }), search, list);
    return close;
  }
  function drawCount() {
    const n = state.selected.size;
    const picked = [...state.selected].reduce((a, s) => a + ((state.dbChosen[s] && state.dbChosen[s].size) || 0), 0);
    const loaded = [...state.selected].every((s) => state.dbs[s] && !state.dbs[s].error);
    const matching = loaded ? [...state.selected].reduce((a, s) => a + state.dbs[s].databases.length, 0) : null;
    countBadge.replaceChildren(h('strong', { text: plural(n, 'server', 'servers') }), h('span', { text: ' · ' }),
      h('span', { text: !n ? 'nothing chosen' : state.scope === 'pick' && picked ? plural(picked, 'chosen database', 'chosen databases')
        : matching != null ? plural(matching, 'matching database', 'matching databases') : `every database${state.filter.trim() ? ` matching ${state.filter.trim()}` : ''}` }));
  }
  const optionsBtn = h('button', { type: 'button', class: 'iconbtn wb-gear', title: 'Limits', 'aria-label': 'Limits', onclick: () => {
    const rows = h('input', { type: 'number', min: 1, max: 100000, value: state.maxRows });
    const secs = h('input', { type: 'number', min: 5, max: 600, value: state.timeout });
    dialog({ title: 'Limits for each database',
      body: h('div', {}, h('div', { class: 'field' }, h('label', { text: 'Rows kept per database' }), rows, h('div', { class: 'hint', text: 'From 1 to 100,000. Extra rows are left out and noted in the log.' })),
        h('div', { class: 'field' }, h('label', { text: 'Time limit per database (seconds)' }), secs, h('div', { class: 'hint', text: 'From 5 to 600. A slower query is cancelled on that database only.' }))),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Apply', onclick: () => { state.maxRows = Math.max(1, Math.min(100000, Number(rows.value) || 10000)); state.timeout = Math.max(5, Math.min(600, Number(secs.value) || 60)); close(); drawLimits(); } })] });
  } }, icon('settings', 16));
  const limitsText = h('span', { class: 'muted wb-limits' });
  const drawLimits = () => { limitsText.textContent = `${fmt(state.maxRows)} rows, ${state.timeout}s per database`; };

  const scopeBar = h('section', { class: 'wb-scope' },
    server ? null : h('div', { class: 'wb-row' }, h('span', { class: 'wb-key', text: 'Engine' }), engineSeg),
    server ? h('div', { class: 'wb-row' }, h('span', { class: 'wb-key', text: 'Server' }),
      h('span', { class: 'wb-chip' }, h('span', { class: 'mono', text: server.name }), h('span', { class: 'muted', text: ` ${server.engine.name} ${server.version || ''}` })))
      : h('div', { class: 'wb-row' }, h('span', { class: 'wb-key', text: 'Servers' }), chips),
    h('div', { class: 'wb-row' }, h('span', { class: 'wb-key', text: 'Databases' }), dbScope),
    h('div', { class: 'wb-foot' }, countBadge, h('span', { style: 'flex:1' }), limitsText, optionsBtn));

  // --------------------------------------------------------------------- editor
  const pills = h('div', { class: 'wb-pills', role: 'tablist' });
  const editor = h('textarea', { class: 'wb-editor mono', spellcheck: 'false', rows: 9, 'aria-label': 'SQL query', placeholder: 'SELECT ...   (Ctrl+Enter runs it)',
    oninput: (e) => { state.tabs[state.active].sql = e.target.value; } });
  editor.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runQuery(); } });
  const runBtn = h('button', { class: 'btn primary', type: 'button', onclick: runQuery }, icon('power', 15), 'Run');
  const toggle = (label, key) => h('label', { class: 'wb-toggle' }, h('input', { type: 'checkbox', checked: state[key], onchange: (e) => { state[key] = e.target.checked; drawResults(); } }), label);
  const editorCard = h('section', { class: 'wb-editor-card' },
    h('div', { class: 'wb-editor-head' }, pills, h('span', { class: 'chip ok', text: 'Read only' })),
    editor,
    h('div', { class: 'wb-actions' }, runBtn, h('span', { class: 'muted', text: 'Ctrl+Enter' }), h('span', { style: 'flex:1' }),
      h('span', { class: 'muted', text: 'Add columns:' }), toggle('Server', 'withServer'), toggle('Database', 'withDatabase'),
      h('input', { type: 'text', class: 'wb-csvname', value: state.csvName, placeholder: 'CSV name (optional)', 'aria-label': 'CSV file name', onchange: (e) => { state.csvName = e.target.value; drawResults(); } })));

  function drawPills() {
    pills.replaceChildren(...state.tabs.map((t, i) => h('button', { type: 'button', role: 'tab', class: `wb-pill ${i === state.active ? 'on' : ''}`, onclick: () => {
      state.active = i; editor.value = state.tabs[i].sql; drawPills(); drawResults(); if (state.tabs[i].run && state.tabs[i].run.status === 'running') follow();
    } }, `Query ${i + 1}`, t.run ? h('span', { class: `dot ${t.run.status === 'running' ? 'unknown' : t.run.errors ? 'unreachable' : 'ready'}` }) : null)));
  }

  // --------------------------------------------------------------------- results
  const resultsHost = h('div');
  let timer = null;
  const STATUS = { queued: ['Waiting', ''], running: ['Running', 'warn'], ok: ['Done', 'ok'], error: ['Failed', 'bad'], skipped: ['Skipped', 'bad'] };
  function drawResults() {
    const tab = state.tabs[state.active];
    const run = tab.run;
    if (!run) { resultsHost.replaceChildren(h('section', { class: 'wb-results wb-empty' }, h('div', { class: 'muted', text: 'Results appear here. Each query pill keeps its own run.' }))); return; }
    const running = run.status === 'running';
    const pct = run.total ? Math.round((100 * run.done) / run.total) : (running ? 3 : 100);
    const q = new URLSearchParams({ name: state.csvName, server: state.withServer ? '1' : '0', database: state.withDatabase ? '1' : '0' });
    const failed = (run.targets || []).filter((t) => t.status === 'error' || t.status === 'skipped').length;
    const views = [['rows', `Rows (${fmt(run.rows)})`], ['targets', `Per database (${fmt(run.done)}/${run.total ? fmt(run.total) : '…'})`], ['log', 'Log']];
    let content;
    if (state.view === 'targets') {
      content = (run.targets || []).length ? h('div', { class: 'tablewrap wb-table' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Server', 'Database', 'Status', 'Rows', 'Time', 'Message'].map((c) => h('th', { text: c })))),
        h('tbody', {}, run.targets.map((t) => h('tr', {},
          h('td', { class: 'mono', text: t.server }), h('td', { class: 'mono', text: t.database }),
          h('td', {}, h('span', { class: `chip ${STATUS[t.status][1]}`, text: STATUS[t.status][0] })),
          h('td', { class: 'num', text: t.status === 'ok' ? fmt(t.rows) : '' }), h('td', { class: 'num', text: t.ms != null ? `${fmt(t.ms)} ms` : '' }),
          h('td', { class: 'wb-msg', text: t.error || '' })))))) : h('div', { class: 'muted', style: 'padding:14px', text: 'Listing the databases...' });
    } else if (state.view === 'log') {
      content = h('div', { class: 'sqlr-log mono' }, tab.log.slice(-500).map((l) => h('div', { class: l.level, text: `${l.level === 'ok' ? '✓' : l.level === 'error' ? '✗' : l.level === 'warn' ? '!' : '▸'} ${l.text}` })));
      queueMicrotask(() => { content.scrollTop = content.scrollHeight; });
    } else {
      const cols = [...(state.withServer ? ['Server'] : []), ...(state.withDatabase ? ['Database'] : []), ...run.columns];
      content = run.preview.length ? h('div', {},
        h('div', { class: 'tablewrap wb-table' }, h('table', { class: 'grid' },
          h('thead', {}, h('tr', {}, cols.map((c) => h('th', { text: c })))),
          h('tbody', {}, run.preview.map((p) => h('tr', {},
            state.withServer ? h('td', { class: 'mono', text: p.server }) : null, state.withDatabase ? h('td', { class: 'mono', text: p.database }) : null,
            run.columns.map((c) => h('td', { class: 'mono', text: p.row[c] == null ? '' : String(p.row[c]) }))))))),
        h('p', { class: 'muted', style: 'margin:8px 2px 0', text: `Showing ${fmt(run.preview.length)} of ${fmt(run.rows)} rows. The CSV holds all of them${run.truncated ? ' up to the 1 GB limit, which was reached' : ''}.` }))
        : h('div', { class: 'muted', style: 'padding:14px', text: running ? 'Waiting for the first rows...' : 'The query returned no rows.' });
    }
    resultsHost.replaceChildren(h('section', { class: 'wb-results' },
      h('div', { class: 'wb-status' },
        h('span', { class: `chip ${running ? 'warn' : run.status === 'stopped' ? 'bad' : 'ok'}`, text: running ? 'Running' : run.status === 'stopped' ? 'Stopped' : 'Finished' }),
        h('span', { text: `${plural(run.done, 'database', 'databases')} of ${run.total ? fmt(run.total) : '…'}` }),
        h('span', { class: 'muted', text: '·' }), h('span', { text: plural(run.rows, 'row', 'rows') }),
        h('span', { class: 'muted', text: '·' }), h('span', { class: run.errors ? 'wb-bad' : '', text: plural(run.errors || failed, 'error', 'errors') }),
        h('span', { style: 'flex:1' }),
        running ? h('button', { class: 'btn danger', type: 'button', onclick: async () => {
          try { tab.run = (await api.post(`/api/v1/sql/runs/${run.id}/stop`)).run; toast('Stopping: databases already started finish first.', 'info'); } catch (e) { toast(e.message, 'bad'); }
        } }, icon('x', 14), 'Stop') : null,
        run.rows ? h('a', { class: 'btn', href: `/api/v1/sql/runs/${run.id}/csv?${q}`, download: '' }, icon('list', 14), 'Download CSV') : null),
      h('div', { class: 'sqlr-progress' }, h('i', { style: `width:${pct}%` })),
      h('div', { class: 'wb-views', role: 'tablist' }, views.map(([key, label]) => h('button', { type: 'button', role: 'tab', class: state.view === key ? 'on' : '', text: label, onclick: () => { state.view = key; drawResults(); } }))),
      content));
  }
  async function follow() {
    clearTimeout(timer);
    const tab = state.tabs[state.active];
    if (!tab.run) return;
    try {
      const { run } = await api.get(`/api/v1/sql/runs/${tab.run.id}?since=${tab.logSeen}`);
      tab.log.push(...run.log); tab.logSeen = run.log_total; tab.run = run;
    } catch (e) { tab.run = { ...tab.run, status: 'done' }; toast(e.message, 'bad'); }
    if (!resultsHost.isConnected) return;
    drawResults(); drawPills();
    if (tab.run.status === 'running') timer = setTimeout(follow, 1000);
  }
  async function runQuery() {
    const tab = state.tabs[state.active];
    if (!state.selected.size) { toast('Choose at least one server.', 'bad'); pickServers(); return; }
    if (!tab.sql.trim()) { toast('Enter a query.', 'bad'); editor.focus(); return; }
    const databases = {};
    if (state.scope === 'pick') [...state.selected].forEach((n) => { if (state.dbChosen[n] && state.dbChosen[n].size) databases[n] = [...state.dbChosen[n]]; });
    runBtn.disabled = true;
    try {
      const { run } = await api.post('/api/v1/sql/runs', { sql: tab.sql, servers: [...state.selected], databases, filter: state.filter, max_rows: state.maxRows, timeout_s: state.timeout });
      tab.run = run; tab.log = []; tab.logSeen = 0;
      follow();
    } catch (e) { toast(e.message, 'bad', 8000); }
    runBtn.disabled = false;
  }
  function changed() { drawEngines(); drawChips(); drawDbScope(); drawCount(); }

  editor.value = state.tabs[state.active].sql;
  changed(); drawLimits(); drawPills(); drawResults();
  if (state.tabs[state.active].run && state.tabs[state.active].run.status === 'running') follow();
  if (server) return h('div', { class: 'wb' }, scopeBar, editorCard, resultsHost);
  return h('div', { class: 'page wb' },
    pageHeader({ trail: [['Fleet', '#/fleet'], ['SQL reader']], title: 'SQL reader', ic: 'db', subtitle: 'One read-only query, many databases on the selected servers' }),
    scopeBar, editorCard, resultsHost);
}
