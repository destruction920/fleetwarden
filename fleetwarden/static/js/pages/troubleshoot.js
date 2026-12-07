// Troubleshooting guides, as a cloud portal has them: for one problem (high CPU, memory, IOPS, temporary data,
// vacuum, locks...) the diagnostic steps, an analysis period, and one tab per step - charts from the portal's own
// metrics for the period, and what the database reports right now (long transactions, blocking, waits, ...).
import { v1 } from '../api.js';
import { h, icon, toast } from '../ui.js';
import { card, empty } from '../layout.js';
import { formatValue, lineChart } from '../charts.js';
import { withCredentials } from '../credentials.js';
import { busyLine } from '../busy.js';

const PERIODS = [['1h', 'Last hour', 3600], ['6h', 'Last 6 hours', 21600], ['24h', 'Last 24 hours', 86400], ['7d', 'Last 7 days', 604800], ['30d', 'Last 30 days', 2592000]];

const T = {     // tab definitions shared by the guides
  cpu: { label: 'CPU', charts: [{ title: 'CPU percent (maximum)', keys: ['cpu_percent'] }, { title: 'Load average', keys: ['load1'] }] },
  workloadPg: { label: 'Workload', charts: [{ title: 'Rows read', keys: ['rows_returned_per_sec', 'rows_fetched_per_sec'], labels: ['Returned', 'Fetched'] },
    { title: 'Rows written', keys: ['rows_inserted_per_sec', 'rows_updated_per_sec', 'rows_deleted_per_sec'], labels: ['Inserted', 'Updated', 'Deleted'] }] },
  workloadMy: { label: 'Workload', charts: [{ title: 'Statements', keys: ['selects_per_sec', 'inserts_per_sec', 'updates_per_sec', 'deletes_per_sec'], labels: ['SELECT', 'INSERT', 'UPDATE', 'DELETE'] },
    { title: 'Queries per second', keys: ['qps'] }] },
  transactions: { label: 'Transactions', charts: [{ title: 'Commits and rollbacks', keys: ['commits_per_sec', 'rollbacks_per_sec'], labels: ['Commits', 'Rollbacks'] }, { title: 'Transactions per second', keys: ['tps'] }] },
  longtx: { label: 'Long running transactions', live: 'long_transactions' },
  queries: { label: 'Queries', queries: 'total' },
  connections: { label: 'User connections', charts: [{ title: 'Connections', keys: ['connections', 'active_connections', 'sessions_idle_in_transaction'], labels: ['Open', 'Active', 'Idle in transaction'] },
    { title: 'Connections opened and failed', keys: ['connections_opened', 'failed_connections'], labels: ['Opened', 'Failed'] }], live: 'connections' },
  locking: { label: 'Locking and blocking', charts: [{ title: 'Waiting for locks', keys: ['sessions_waiting_lock', 'row_lock_waits'], labels: ['Sessions waiting', 'Row lock waits'] }, { title: 'Deadlocks', keys: ['deadlocks'] }], live: 'blocking' },
  waits: { label: 'Waits', live: 'waits' },
  logs: { label: 'Logs', logs: true },
  insights: { label: 'Insights', insights: true },
  memory: { label: 'Memory', charts: [{ title: 'Memory percent (maximum)', keys: ['memory_percent'] }, { title: 'Swap percent', keys: ['swap_percent'] }] },
  memsettings: { label: 'Memory settings', live: 'memory_settings' },
  cache: { label: 'Cache', charts: [{ title: 'Cache hit percent', keys: ['cache_hit_percent'] }] },
  iops: { label: 'IOPS', charts: [{ title: 'IOPS', keys: ['read_iops', 'write_iops'], labels: ['Read', 'Write'] }, { title: 'I/O busy percent', keys: ['io_percent'] }, { title: 'Disk queue depth', keys: ['disk_queue_depth'] }] },
  throughput: { label: 'Throughput', charts: [{ title: 'Disk read and write', keys: ['disk_read_bps', 'disk_write_bps'], labels: ['Read', 'Write'] }, { title: 'CPU I/O wait', keys: ['cpu_iowait_percent'] }] },
  ioqueries: { label: 'Queries', queries: 'io' },
  wal: { label: 'Transaction log', charts: [{ title: 'Transaction log written', keys: ['wal_bytes_per_sec'] }, { title: 'Checkpoints', keys: ['checkpoints'] }] },
  innodbio: { label: 'InnoDB I/O', charts: [{ title: 'InnoDB data read and written', keys: ['innodb_data_read_bps', 'innodb_data_written_bps'], labels: ['Read', 'Written'] }] },
  tempPg: { label: 'Temporary files', charts: [{ title: 'Temporary files', keys: ['temp_files'] }, { title: 'Temporary data written', keys: ['temp_bytes_per_sec'] }], live: 'temp' },
  tempMy: { label: 'Temporary tables', charts: [{ title: 'Temporary tables', keys: ['tmp_disk_tables', 'tmp_tables'], labels: ['On disk', 'All'] }], live: 'temp' },
  tempqueries: { label: 'Queries', queries: 'temp' },
  vacuum: { label: 'Autovacuum', charts: [{ title: 'Dead rows', keys: ['dead_tuples'] }, { title: 'Autovacuum workers', keys: ['autovacuum_workers'] }], live: 'autovacuum' },
  xid: { label: 'Transaction IDs', charts: [{ title: 'Transaction ID wraparound', keys: ['xid_wraparound_percent'] }, { title: 'Maximum used transaction IDs', keys: ['max_xid_age'] }] },
  blockers: { label: 'What holds vacuum back', live: 'vacuum_blockers' },
  history: { label: 'Purge lag', charts: [{ title: 'History list length', keys: ['history_list_length'] }] },
  rowlocks: { label: 'Row locks', charts: [{ title: 'Row lock waits', keys: ['row_lock_waits'] }, { title: 'Row lock wait time (ms)', keys: ['row_lock_time_ms'] }, { title: 'Deadlocks', keys: ['deadlocks'] }] },
};

const STEP = {   // the text of each step, as the guides list them
  cpu: 'Review CPU use. A spike compared with earlier periods is worth looking into.',
  workloadPg: 'Read versus write: reads include every row returned, writes are inserts, updates and deletes. A change that lines up with the CPU points to more work.',
  workloadMy: 'The statements by kind. A change that lines up with the CPU points to more work.',
  transactions: 'Transactions committed and rolled back. Many rollbacks point to failing application work.',
  longtx: 'Transactions open for long hold locks (and stop vacuum on PostgreSQL). End them in the application, or close the session.',
  queries: 'The statements with the most total time. Tune these first (indexes, fewer rows, less often).',
  connections: 'Who connects, from where, and in which state. Many idle-in-transaction sessions point to an application that forgets to commit.',
  locking: 'Sessions waiting for a lock and the session holding it.',
  waits: 'What working sessions wait for right now (CPU = running).',
  logs: 'The most frequent log messages in the period: statement logging, errors that repeat, checkpoints.',
  insights: 'Spikes found automatically in the period, and the most frequent log messages.',
  memory: 'Memory and swap use. Swapping slows everything down.',
  memsettings: 'The settings that decide how much memory the database takes.',
  cache: 'How many reads come from memory. A drop means more disk reads.',
  iops: 'Disk operations, how busy the disk is and how many operations wait.',
  throughput: 'Bytes read and written, and how long the processor waits for the disk.',
  ioqueries: 'The statements that read the most from disk.',
  wal: 'Transaction log written and checkpoints: heavy writes cause both.',
  innodbio: 'Data InnoDB reads and writes.',
  tempPg: 'Temporary files: sorts and hashes that did not fit in work_mem.',
  tempMy: 'Temporary tables, and how many had to be written to disk.',
  tempqueries: 'The statements that write the most temporary data.',
  vacuum: 'Dead rows waiting for vacuum, the tables with most of them, and vacuums running now.',
  xid: 'How old the oldest transaction ID is. Vacuum must freeze rows before the 2 billion limit.',
  blockers: 'The oldest snapshot still needed: open transactions, prepared transactions, replication slots, standbys.',
  history: 'Undo records InnoDB has not purged yet: long transactions make it grow.',
  rowlocks: 'Row lock waits, the time spent waiting, and deadlocks.',
};

function guides(pg) {
  const common = { cpu: { title: 'High CPU', intro: 'Find and fix high processor use: more work, slow queries, too many connections, lock contention or chatty logging.',
    tabs: ['cpu', pg ? 'workloadPg' : 'workloadMy', 'transactions', 'longtx', 'queries', 'connections', 'locking', 'waits', 'logs', 'insights'] },
  memory: { title: 'Memory', intro: 'Find what uses memory: the database\'s own caches, many connections each with their own memory, and sorts or hashes.',
    tabs: ['memory', 'memsettings', 'connections', 'cache', 'queries', 'logs', 'insights'] },
  iops: { title: 'IOPS', intro: 'Find what keeps the disk busy: reads that miss the cache, heavy writes, and checkpoints.',
    tabs: ['iops', 'throughput', 'cache', 'ioqueries', pg ? 'wal' : 'innodbio', 'logs', 'insights'] },
  temp: { title: pg ? 'Temporary files' : 'Temporary tables', intro: pg ? 'Find the queries that spill sorts and hashes to disk, and the setting that decides it (work_mem).'
    : 'Find the queries that create temporary tables on disk, and the settings that decide it (tmp_table_size, max_heap_table_size).',
  tabs: [pg ? 'tempPg' : 'tempMy', 'tempqueries', 'logs', 'insights'] } };
  return pg ? { ...common,
    vacuum: { title: 'Autovacuum monitoring', intro: 'Check that autovacuum keeps up: dead rows, the tables that need it most, running vacuums and transaction ID age.', tabs: ['vacuum', 'xid', 'logs', 'insights'] },
    blockers: { title: 'Autovacuum blockers', intro: 'Find what stops vacuum from removing dead rows or freezing old ones: the oldest snapshot still in use.', tabs: ['blockers', 'longtx', 'xid', 'logs'] } }
    : { ...common,
      locks: { title: 'Lock waits', intro: 'Find sessions that wait for row locks, who holds them, and deadlocks.', tabs: ['rowlocks', 'locking', 'longtx', 'logs', 'insights'] },
      purge: { title: 'Purge lag', intro: 'Check that InnoDB purges old row versions: the history list grows when transactions stay open.', tabs: ['history', 'longtx', 'logs', 'insights'] } };
}

const secs = (v) => (v == null ? '-' : formatValue(v, 'seconds'));
const cols = (spec) => spec;
const LIVE_TABLES = {
  long_transactions: cols([['id', 'Id'], ['user', 'User'], ['database', 'Database'], ['client', 'Client'], ['state', 'State'], ['seconds', 'Open for', secs], ['xmin_age', 'Oldest row needed (age)'], ['rows_locked', 'Rows locked'], ['query', 'Statement']]),
  blocking: cols([['waiting_id', 'Waiting'], ['waiting_user', 'User'], ['waiting_seconds', 'Waiting for', secs], ['waiting_query', 'Waiting statement'], ['blocking_id', 'Blocked by'], ['blocking_user', 'User'], ['blocking_state', 'State'], ['blocking_transaction_seconds', 'Its transaction open for', secs], ['blocking_query', 'Its statement']]),
  waits: cols([['type', 'Kind'], ['event', 'Waiting for'], ['sessions', 'Sessions']]),
  connections: cols([['user', 'User'], ['database', 'Database'], ['application', 'Application'], ['client', 'Client'], ['state', 'State'], ['count', 'Connections'], ['oldest_seconds', 'Oldest', secs]]),
};

function table(spec, rows) {
  const used = spec.filter(([k]) => rows.some((r) => r[k] !== undefined && r[k] !== '' && r[k] !== null));
  return h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
    h('thead', {}, h('tr', {}, used.map(([, t]) => h('th', { text: t })))),
    h('tbody', {}, rows.map((r) => h('tr', {}, used.map(([k, , f]) => h('td', { class: /query|statement/i.test(k) ? 'mono qtext' : '', text: f ? f(r[k]) : (r[k] == null ? '-' : String(r[k])) })))))));
}

function settingsTable(list) {
  return table([['name', 'Setting'], ['value', 'Value'], ['description', 'What it does']], list);
}

export async function drawTroubleshooting({ server, body }) {
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to troubleshoot it.'))); return; }
  const pg = server.engine.family === 'postgresql';
  const G = guides(pg);
  let guide = Object.keys(G)[0]; let period = '24h'; let tab = null; let metrics = null;
  const guideBar = h('div', { class: 'seg tg-guides', role: 'tablist', 'aria-label': 'Troubleshooting guides' });
  const periodSel = h('select', { 'aria-label': 'Analysis period', onchange: (e) => { period = e.target.value; metrics = null; drawTab(); } },
    PERIODS.map(([v, t]) => h('option', { value: v, text: t, selected: v === period })));
  const intro = h('div'); const tabsBar = h('div', { class: 'tg-tabs', role: 'tablist' }); const content = h('div');
  body.replaceChildren(guideBar, intro, h('div', { class: 'tg-period' }, h('label', { text: 'Analysis period' }), periodSel), tabsBar, content);

  function drawGuide() {
    guideBar.replaceChildren(...Object.entries(G).map(([k, g]) => h('button', { type: 'button', role: 'tab', class: k === guide ? 'on' : '', text: g.title,
      onclick: () => { guide = k; tab = null; drawGuide(); } })));
    const g = G[guide];
    tab = tab || g.tabs[0];
    intro.replaceChildren(h('div', { class: 'banner info' }, icon('info'), h('div', {},
      h('strong', { text: `Troubleshoot: ${g.title}. ` }), g.intro,
      h('table', { class: 'grid tg-steps' }, h('thead', {}, h('tr', {}, h('th', { text: 'Step' }), h('th', { text: 'What to look at' }))),
        h('tbody', {}, g.tabs.map((k) => h('tr', {}, h('td', {}, h('button', { class: 'linkbtn', type: 'button', text: T[k].label, onclick: () => { tab = k; drawTabs(); drawTab(); } })),
          h('td', { text: STEP[k] }))))))));
    drawTabs(); drawTab();
  }
  function drawTabs() {
    tabsBar.replaceChildren(...G[guide].tabs.map((k) => h('button', { type: 'button', role: 'tab', class: k === tab ? 'on' : '', text: T[k].label,
      onclick: () => { tab = k; drawTabs(); drawTab(); } })));
  }
  const span = () => PERIODS.find((p) => p[0] === period)[2];

  async function loadMetrics() {
    if (!metrics) metrics = await v1.metrics(server.name, period, { agg: 'max' });
    return metrics;
  }
  function charts(defs, data) {
    const meta = Object.fromEntries(data.catalog.map((m) => [m.key, m]));
    const cards = defs.map((d) => {
      const keys = d.keys.filter((k) => meta[k]);
      if (!keys.length) return null;
      const series = keys.map((k) => ({ label: (d.labels && d.labels[d.keys.indexOf(k)]) || meta[k].label, points: data.series[k] || [] }));
      return h('section', { class: 'card metric' }, h('div', { class: 'hd' }, d.title),
        h('div', { class: 'bd' }, lineChart({ series, unit: meta[keys[0]].unit, since: data.range.since, until: data.range.until, step: Math.max(data.range.step, data.collection.interval), height: 200 })));
    }).filter(Boolean);
    const anyPoints = defs.some((d) => d.keys.some((k) => (data.series[k] || []).length));
    return [!anyPoints ? h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: data.collection.enabled
      ? 'No samples in this period yet.' : 'Recording metrics is turned off: the charts have no history. Turn it on in Fleet settings, Background checks and metrics.' })) : null,
    h('div', { class: 'charts' }, cards)].filter(Boolean);
  }
  async function live(section) {
    const { data } = await withCredentials(() => v1.troubleshoot(server.name, section));
    const now = h('div', { class: 'muted', style: 'margin:4px 0 8px', text: 'Right now (read from the database; not kept over time).' });
    if (LIVE_TABLES[section]) return card(T[tab].label + ' - now', h('div', { class: 'bd' }, now, data.length ? table(LIVE_TABLES[section], data) : empty('Nothing right now', 'Nothing of this kind at the moment.')));
    if (section === 'memory_settings') return card('Memory settings', h('div', { class: 'bd' }, settingsTable(data.settings)));
    if (section === 'temp') {
      return h('div', {}, data.databases ? card('Temporary data per database (since the statistics were reset)', h('div', { class: 'bd' },
        table([['database', 'Database'], ['temp_files', 'Files'], ['temp_bytes', 'Written', (v) => formatValue(v, 'bytes')]], data.databases))) : null,
      card('Settings', h('div', { class: 'bd' }, settingsTable(data.settings))));
    }
    if (section === 'autovacuum') {
      return h('div', {},
        card('Tables with the most dead rows (default database)', h('div', { class: 'bd' }, data.tables.length ? table([['table', 'Table'], ['live', 'Live rows'], ['dead', 'Dead rows'], ['dead_percent', 'Dead %'],
          ['last_autovacuum', 'Last autovacuum'], ['last_vacuum', 'Last vacuum'], ['last_autoanalyze', 'Last autoanalyze'], ['autovacuums', 'Autovacuums']], data.tables) : empty('No tables', 'The default database has no tables.'))),
        card('Vacuums running now', h('div', { class: 'bd' }, data.running.length ? table([['id', 'Id'], ['database', 'Database'], ['table', 'Table'], ['phase', 'Phase'], ['progress_percent', 'Done %'], ['seconds', 'Running for', secs]], data.running)
          : empty('None', 'No vacuum is running right now.'))),
        card('Transaction ID age per database', h('div', { class: 'bd' }, table([['database', 'Database'], ['xid_age', 'Age'], ['wraparound_percent', 'Toward the limit %']], data.databases))),
        card('Autovacuum settings', h('div', { class: 'bd' }, settingsTable(data.settings))));
    }
    if (section === 'vacuum_blockers') {
      const block = (title, rows, spec, none) => card(title, h('div', { class: 'bd' }, rows.length ? table(spec, rows) : empty('None', none)));
      return h('div', {}, now,
        block('Sessions holding the oldest snapshot', data.sessions, [['id', 'Id'], ['user', 'User'], ['database', 'Database'], ['state', 'State'], ['xmin_age', 'Oldest row needed (age)'], ['transaction_seconds', 'Transaction open for', secs], ['query', 'Statement']], 'No session holds an old snapshot.'),
        block('Prepared transactions', data.prepared, [['gid', 'Name'], ['owner', 'Owner'], ['database', 'Database'], ['prepared', 'Prepared'], ['xid_age', 'Age']], 'No prepared transaction is waiting.'),
        block('Replication slots', data.slots, [['slot', 'Slot'], ['type', 'Type'], ['active', 'In use', (v) => (v ? 'yes' : 'no')], ['xmin_age', 'Row age kept'], ['catalog_xmin_age', 'Catalog age kept']], 'No replication slots.'),
        block('Standbys', data.standbys, [['name', 'Standby'], ['client', 'Address'], ['state', 'State'], ['xmin_age', 'Row age it needs']], 'No standby is connected.'));
    }
    return card('', h('pre', { text: JSON.stringify(data, null, 1) }));
  }
  async function queries(order) {
    const d = await withCredentials(() => v1.queryInsight(server.name, order));
    if (!d.status.available) return h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: 'Query statistics are not on. Turn them on under Query performance.' }));
    return card(`Top statements by ${d.orders[order].toLowerCase()} (since the statistics were reset)`, h('div', { class: 'bd' }, table([['query', 'Statement'], ['database', 'Database'],
      ['calls', 'Executions'], ['total_ms', 'Total', (v) => formatValue(v / 1000, 'seconds')], ['mean_ms', 'Average', (v) => formatValue(v / 1000, 'seconds')], ['rows', 'Rows'],
      ['share_percent', 'Share of time %']], d.top.slice(0, 15))));
  }
  async function logTemplates() {
    const until = Math.floor(Date.now() / 1000);
    const { logs } = await withCredentials(() => v1.logsRange(server.name, until - span(), until, true));
    return card(`Most frequent log messages (${PERIODS.find((p) => p[0] === period)[1].toLowerCase()})`, h('div', { class: 'bd' },
      h('div', { class: 'muted', style: 'margin-bottom:8px', text: `${logs.entries.length} entries in the period from ${logs.source}${logs.capped ? ' (the newest part of a large log)' : ''}.` }),
      (logs.templates || []).length ? table([['count', 'Times'], ['level', 'Level'], ['category', 'Category'], ['template', 'Message (numbers and values as #, ?)'], ['last', 'Last']], logs.templates)
        : empty('No log entries in this period', 'The database wrote nothing to its log in this period.')));
  }
  async function insights() {
    const data = await loadMetrics();
    const meta = Object.fromEntries(data.catalog.map((m) => [m.key, m]));
    const keys = [...new Set(G[guide].tabs.flatMap((k) => (T[k].charts || []).flatMap((c) => c.keys)))].filter((k) => meta[k]);
    const found = [];
    for (const k of keys) {
      const pts = (data.series[k] || []).map((p) => p[1]);
      if (pts.length < 4) continue;
      const avg = pts.reduce((a, b) => a + b, 0) / pts.length;
      const sd = Math.sqrt(pts.reduce((a, b) => a + (b - avg) ** 2, 0) / pts.length);
      const i = pts.indexOf(Math.max(...pts)); const max = pts[i];
      if (max > avg + 2 * sd && max > avg * 1.3 && max > 0) {
        found.push({ metric: meta[k].label, peak: formatValue(max, meta[k].unit), average: formatValue(avg, meta[k].unit),
          when: new Date(data.series[k][i][0] * 1000).toLocaleString(), score: (max - avg) / (sd || 1) });
      }
    }
    found.sort((a, b) => b.score - a.score);
    let logPart = null;
    try {
      const until = Math.floor(Date.now() / 1000);
      const { logs } = await withCredentials(() => v1.logsRange(server.name, until - span(), until, true));
      logPart = (logs.templates || []).slice(0, 5);
    } catch (e) { logPart = null; }
    return h('div', {},
      card('Spikes in this period', h('div', { class: 'bd' }, found.length ? table([['metric', 'Metric'], ['peak', 'Peak'], ['average', 'Average'], ['when', 'When']], found)
        : empty('No spikes found', data.collection.enabled ? 'No metric of this guide rose far above its average in the period.' : 'Recording metrics is turned off: there is no history to look for spikes in.'))),
      logPart ? card('Most frequent log messages', h('div', { class: 'bd' }, logPart.length ? table([['count', 'Times'], ['level', 'Level'], ['template', 'Message']], logPart) : empty('None', 'No log entries in the period.'))) : null);
  }

  async function drawTab() {
    const def = T[tab];
    content.replaceChildren(busyLine(def.label.toLowerCase(), { cls: 'busy pad' }));
    try {
      const parts = [];
      if (def.charts) parts.push(...charts(def.charts, await loadMetrics()));
      if (def.live) parts.push(await live(def.live));
      if (def.queries) parts.push(await queries(def.queries));
      if (def.logs) parts.push(await logTemplates());
      if (def.insights) parts.push(await insights());
      content.replaceChildren(...parts);
    } catch (e) { content.replaceChildren(card('', empty('Could not be read', e.message))); toast(e.message, 'bad'); }
  }
  drawGuide();
}
