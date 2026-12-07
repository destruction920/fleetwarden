// Query performance, like a cloud console's "Performance Insights": the database load over time (average active
// sessions, cut by waits, statements, users, clients or databases, from the portal's own once-a-second samples), the
// biggest contributors, then the database's own statement statistics and what runs right now. When the database does
// not keep statement statistics yet, the page says what is missing and can turn them on (a setting and a restart,
// through the same safe path as Server parameters).
import { v1 } from '../api.js';
import { loadColors, stackedChart } from '../charts.js';
import { timePicker } from '../timepick.js';
import { dialog, h, icon, toast } from '../ui.js';
import { card, empty } from '../layout.js';
import { withCredentials } from '../credentials.js';
import { busyLine } from '../busy.js';
import { track } from '../notifications.js';

const opDone = (id) => new Promise((resolve) => {
  const tick = async () => {
    try { const op = (await v1.operation(id)).operation; if (op.status !== 'running') { resolve(op); return; } } catch (e) { /* next round */ }
    setTimeout(tick, 1500);
  };
  tick();
});

function ms(v) {
  if (v == null) return '-';
  if (v < 1) return `${v.toFixed(2)} ms`;
  if (v < 1000) return `${v.toFixed(v < 10 ? 1 : 0)} ms`;
  if (v < 60000) return `${(v / 1000).toFixed(v < 10000 ? 2 : 1)} s`;
  if (v < 3600000) return `${(v / 60000).toFixed(1)} min`;
  return `${(v / 3600000).toFixed(1)} h`;
}
const num = (v) => (v == null ? '-' : Number(v).toLocaleString());
const secs = (v) => (v == null ? '-' : ms(v * 1000));

const WAIT_COLORS = { CPU: 'var(--load-cpu)', IO: 'var(--load-1)', LWLock: 'var(--load-2)', IPC: 'var(--load-3)', Lock: 'var(--load-4)', Client: 'var(--load-5)',
  Network: 'var(--load-5)', Synch: 'var(--load-6)', BufferPin: 'var(--load-6)', Wait: 'var(--load-7)', Timeout: 'var(--load-8)' };
const waitColor = (c) => WAIT_COLORS[c] || 'var(--load-other)';
const NAMES = { wait: 'Waits', sql: 'Statements', user: 'Users', host: 'Clients', database: 'Databases' };
const ONE = { wait: 'Wait', sql: 'Statement', user: 'User', host: 'Client', database: 'Database' };
const aas = (v) => (v == null ? '-' : v < 10 ? v.toFixed(2) : v.toFixed(1));

function queryCell(text) {
  const short = text.length > 160 ? `${text.slice(0, 160)}...` : text;
  const el = h('td', { class: 'mono qtext', title: 'Click to show all', text: short });
  if (short !== text) el.addEventListener('click', () => { el.textContent = el.textContent === short ? text : short; });
  return el;
}

export async function drawQueryPerformance({ server, body, store, href }) {
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to read its query statistics.'))); return; }
  let order = 'total';
  let group = 'wait'; let topBy = 'sql'; let filter = null;     // filter: {dim, key, label}
  const pg = server.engine.family === 'postgresql';
  const loadHost = h('div');
  const host = h('div');
  const orderSel = h('select', { 'aria-label': 'Order by', onchange: (e) => { order = e.target.value; load(); } });
  const picker = timePicker({ key: 'queries', def: '1h', onChange: () => loadLoad() });
  const seg = picker.el;
  const groupSel = h('select', { 'aria-label': 'Slice load by', onchange: (e) => { group = e.target.value; loadLoad(); } },
    Object.entries(NAMES).map(([k, t]) => h('option', { value: k, text: t, selected: k === group })));
  const refresh = h('button', { class: 'btn', type: 'button', text: 'Refresh', onclick: () => { loadLoad(); load(); } });
  body.replaceChildren(
    h('div', { class: 'toolbar' }, seg, h('span', { class: 'muted', style: 'margin-left:8px', text: 'Slice by' }), groupSel, h('span', { style: 'flex:1' }), refresh),
    loadHost,
    h('div', { class: 'toolbar', style: 'margin-top:18px' }, h('span', { class: 'muted', text: 'Statement statistics, top by' }), orderSel),
    host);

  // ---------------------------------------------------------------- database load (the portal's samples)
  async function loadLoad() {
    if (!loadHost.firstChild) loadHost.replaceChildren(busyLine('database load', { cls: 'busy pad' }));
    const w = picker.get();
    const p = { since: w.since, until: w.until, group, top: topBy, ...(w.step ? { step: w.step } : {}) };
    if (filter) p[`filter_${filter.dim}`] = filter.key;
    let d;
    try { d = await v1.dbLoad(server.name, p); } catch (e) { loadHost.replaceChildren(card('Database load', empty('The load could not be read', e.message))); return; }
    const L = d.load; const smp = d.sampling;
    const settingsLink = href ? h('a', { href: href('monitoring'), text: 'Monitoring settings' }) : 'Monitoring settings';
    const notes = [];
    if (!smp.sampling) {
      notes.push(h('div', { class: 'banner warn' }, icon('warn'), h('div', {}, h('strong', { text: 'Database load sampling is off for this server. ' }), 'Turn it on under ', settingsLink, '.')));
    } else if (smp.status && smp.status.error) {
      notes.push(h('div', { class: 'banner warn' }, icon('warn'), h('div', {}, h('strong', { text: 'The last sampling failed: ' }), smp.status.error, ' Tried again in 5 minutes.')));
    }
    const right = smp.sampling ? `average active sessions, sampled every ${smp.every} s${smp.status && smp.status.source ? ` (${smp.status.source})` : ''}` : 'average active sessions';
    if (!L.samples) {
      loadHost.replaceChildren(...notes, card('Database load', empty('No samples in this period', smp.sampling
        ? 'The first samples appear about a minute after sampling starts. Choose a longer range to see older ones.'
        : 'Nothing was sampled for this server in this period.'), right));
      return;
    }
    const colors = loadColors(L.groups, group === 'wait' ? (label) => waitColor(label.split(':')[0]) : null);
    const chip = filter ? h('div', { style: 'padding:0 4px 8px' }, h('span', { class: 'filterchip' }, h('span', { class: filter.dim === 'sql' ? 'mono' : '', text: `${ONE[filter.dim]}: ${filter.label}` }),
      h('button', { type: 'button', title: 'Show all load', 'aria-label': 'Remove filter', text: '×', onclick: () => { filter = null; loadLoad(); } }))) : null;
    const over = L.vcpus && L.max_aas > L.vcpus;
    const sum = h('div', { class: 'loadsum' },
      h('span', {}, h('b', { text: aas(L.avg_aas) }), 'average active sessions'),
      h('span', {}, h('b', { text: aas(L.max_aas) }), `peak (${Math.round(L.step / 60)} min average)`),
      L.vcpus ? h('span', {}, h('b', { text: String(L.vcpus) }), 'CPUs') : null,
      over ? h('span', { style: 'color:var(--warn)' }, icon('warn'), ' Above the number of CPUs: sessions waited for a processor.') : null);
    const legend = h('div', { class: 'loadlegend' }, L.groups.map((g, i) => h('button', {
      type: 'button', disabled: g.key === null, title: g.key === null ? 'Everything outside the top 8' : `Show only this ${ONE[group].toLowerCase()}`,
      onclick: () => {
        if (g.key === null) return;
        filter = { dim: group, key: g.key, label: g.label };
        if (topBy === group) topBy = group === 'sql' ? 'wait' : 'sql';
        loadLoad();
      },
    }, h('i', { style: `background:${colors[i]}` }), h('span', { class: group === 'sql' ? 'mono' : '', text: g.label }), h('b', { text: aas(g.aas) }))));
    const chart = stackedChart({ buckets: L.buckets, groups: L.groups, colors, step: L.step, since: d.since, until: d.until, vcpus: L.vcpus });
    loadHost.replaceChildren(...notes, card('Database load', h('div', { class: 'bd' }, chip, sum, chart, legend), right), topCard(d));
  }

  function topCard(d) {
    const dims = Object.keys(NAMES).filter((k) => !filter || k !== filter.dim);
    const tabs = h('div', { class: 'tabs small', role: 'tablist' }, dims.map((k) => h('button', {
      type: 'button', role: 'tab', class: k === topBy ? 'on' : '', text: `Top ${NAMES[k].toLowerCase()}`, onclick: () => { topBy = k; loadLoad(); },
    })));
    const rows = d.top;
    const classes = [...new Set(rows.flatMap((r) => Object.keys(r.by_wait)))];
    const max = Math.max(...rows.map((r) => r.aas), 0.0001);
    const bar = (r) => h('div', { class: 'aasbar' },
      h('div', { class: 'bar', title: Object.entries(r.by_wait).map(([c, v]) => `${c}: ${aas(v)}`).join('\n') },
        Object.entries(r.by_wait).map(([c, v]) => h('i', { style: `width:${(100 * v) / max}%;background:${waitColor(c)}` }))),
      h('b', { text: aas(r.aas) }));
    const label = (r) => (topBy === 'sql' ? queryCell(r.label) : h('td', { class: topBy === 'wait' ? 'mono' : '', text: r.label }));
    const table = rows.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Load by waits (AAS)', ONE[topBy], 'Share of load', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, rows.map((r) => h('tr', {}, h('td', {}, bar(r)), label(r), h('td', { text: `${r.percent}%` }),
        h('td', {}, h('button', { type: 'button', class: 'linkbtn', style: 'white-space:nowrap', text: 'Show its load', onclick: () => {
          filter = { dim: topBy, key: r.key, label: r.label }; topBy = topBy === 'sql' ? 'wait' : 'sql'; loadLoad();
        } })))))))
      : empty('Nothing active', 'No session was active while samples were taken in this period.');
    const key = classes.length ? h('div', { class: 'loadlegend', style: 'padding:8px 12px 2px' },
      classes.map((c) => h('span', { style: 'display:inline-flex;gap:6px;align-items:center' }, h('i', { style: `background:${waitColor(c)}` }), c))) : null;
    return h('section', { class: 'card' }, h('div', { class: 'hd' }, `Top ${NAMES[topBy].toLowerCase()}${filter ? ` of this ${ONE[filter.dim].toLowerCase()}` : ''}`,
      h('span', { class: 'muted' }, picker.get().label.split(' · ')[0])), tabs, key, table);
  }

  // ---------------------------------------------------------------- the database's own statement statistics
  async function load() {
    host.replaceChildren(busyLine('query statistics', { cls: 'busy pad' }));
    let d;
    try { d = await withCredentials(() => v1.queryInsight(server.name, order)); } catch (e) { host.replaceChildren(card('', empty('Query statistics could not be read', e.message))); return; }
    orderSel.replaceChildren(...Object.entries(d.orders).map(([k, t]) => h('option', { value: k, text: t, selected: k === d.order })));
    host.replaceChildren(...[
      d.status.available ? null : notOn(d.status),
      d.status.available ? card(`Statement statistics (${d.status.source})`, d.top.length ? topTable(d.top) : empty('No statements yet', 'Statements appear here once the database has run some.'),
        'since the statistics were last reset') : null,
      card('Running now', d.running.length ? runningTable(d.running) : empty('Nothing is running', 'No statement is running right now (the portal\'s own reading is left out).'),
        `${d.running.length} ${d.running.length === 1 ? 'statement' : 'statements'}`),
    ].filter(Boolean));
  }

  function notOn(st) {
    const may = store.can('params.change', server) && store.can('db.control', server) && !server.conflict;
    return h('div', { class: 'banner warn' }, icon('warn'), h('div', {},
      h('strong', { text: 'Query statistics are not on. ' }), `The database does not keep statement statistics yet (${st.source}).`,
      h('ol', { style: 'margin:6px 0 0 18px;padding:0' }, st.steps.map((x) => h('li', { text: x }))),
      may && (st.offered !== false) ? h('div', { style: 'margin-top:8px' }, h('button', { class: 'btn primary', type: 'button', text: 'Turn on query statistics', onclick: () => turnOn(st) })) : null));
  }

  async function turnOn(st) {
    const restart = pg ? !st.library_loaded : true;
    const ok = await new Promise((resolve) => dialog({
      title: 'Turn on query statistics',
      body: h('div', {}, h('p', { style: 'margin-top:0', text: restart
        ? (pg ? 'Adds pg_stat_statements to shared_preload_libraries and restarts the database (connections drop for about a minute), then creates the extension.'
          : 'Sets performance_schema = ON and restarts the database (connections drop for about a minute).')
        : 'Creates the pg_stat_statements extension in the default database. No restart.' }),
      h('p', { class: 'muted', text: 'The change is saved with a backup; if the database does not start with it, the previous setting is put back.' })),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(false); } }),
        h('button', { class: 'btn primary', text: restart ? 'Turn on and restart' : 'Turn on', onclick: () => { close(); resolve(true); } })],
    }));
    if (!ok) return;
    try {
      if (restart) {
        const params = pg ? { shared_preload_libraries: [...st.libraries, 'pg_stat_statements'].join(',') } : { performance_schema: 'ON' };
        const old = pg ? { shared_preload_libraries: st.libraries.join(',') } : { performance_schema: 'OFF' };
        const { operation } = await withCredentials(() => v1.changeParameters(server.name, params, old, 'restart'));
        track(operation);
        const op = await opDone(operation.id);
        if (op.status !== 'success') { toast(op.error || 'The setting could not be applied.', 'bad', 12000); load(); return; }
      }
      if (pg) await withCredentials(() => v1.createQueryStatsExtension(server.name));
      toast('Query statistics are on.', 'ok');
    } catch (e) { toast(e.message, 'bad', 12000); }
    load();
  }

  function topTable(rows) {
    const cols = ['#', 'Statement', 'Database', 'Executions', 'Total time', 'Average', 'Longest', 'Rows', 'Share of time', pg ? 'Cache hit' : 'Rows examined', pg ? null : 'Without index'].filter(Boolean);
    return h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, cols.map((t) => h('th', { text: t })))),
      h('tbody', {}, rows.map((r, i) => h('tr', {},
        h('td', { text: String(i + 1) }), queryCell(r.query || '(statement text not available)'), h('td', { text: r.database || '-' }),
        h('td', { text: num(r.calls) }), h('td', { text: ms(r.total_ms) }), h('td', { text: ms(r.mean_ms) }), h('td', { text: ms(r.max_ms) }),
        h('td', { text: num(r.rows) }), h('td', { text: r.share_percent == null ? '-' : `${r.share_percent}%` }),
        h('td', { text: pg ? (r.cache_hit_percent == null ? '-' : `${r.cache_hit_percent}%`) : num(r.rows_examined) }),
        pg ? null : h('td', { text: num(r.no_index_used) }))))));
  }

  function runningTable(rows) {
    return h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Id', 'User', 'Database', 'Client', 'State', 'Running for', pg ? 'Waiting for' : null, 'Statement'].filter(Boolean).map((t) => h('th', { text: t })))),
      h('tbody', {}, rows.map((r) => h('tr', {},
        h('td', { class: 'mono', text: String(r.id) }), h('td', { text: r.user || '-' }), h('td', { text: r.database || '-' }), h('td', { class: 'mono', text: r.client || '-' }),
        h('td', { text: r.state || '-' }), h('td', { text: secs(r.seconds) }), pg ? h('td', { text: r.waiting_for || '-' }) : null, queryCell(r.query || ''))))));
  }

  await Promise.all([loadLoad(), load()]);
}
