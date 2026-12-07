// The read-only and monitoring pages of a server: Metrics, Logs, Connect, Networking, Databases, Tags,
// Diagnose. Each takes the same context: { server, body, store, href, setServer }.
//
// Nothing here installs or changes anything on the server. Metrics are sampled by the portal and
// kept on the portal's own disk; Networking, Databases and Logs are read live when the page opens.
import { api, v1 } from '../api.js';
import { timePicker } from '../timepick.js';
import { dialog, h, icon, relTime, toast, isLive, remembered, remember, segPicker } from '../ui.js';
import { askPassword, withCredentials } from '../credentials.js';
import { card, diagnosisBlock, empty, kv } from '../layout.js';
import { formatValue, lineChart } from '../charts.js';
import { openRuleDialog, sevLevel } from './alerts.js';
import { tagLine } from '../tagedit.js';
import { busyLine } from '../busy.js';
import { track } from '../notifications.js';


// which metrics are drawn together (always one unit, so one y-axis)
const CHARTS = [
  { title: 'CPU percent', keys: ['cpu_percent'] },
  { title: 'Memory percent', keys: ['memory_percent'] },
  { title: 'Storage percent', keys: ['storage_percent'] },
  { title: 'Connections', keys: ['connections', 'active_connections'], labels: ['Open', 'Active'] },
  { title: 'Transactions per second', keys: ['tps'] },
  { title: 'Queries per second', keys: ['qps'] },
  { title: 'Network', keys: ['net_in_bps', 'net_out_bps'], labels: ['In', 'Out'] },
  { title: 'Disk I/O', keys: ['disk_read_bps', 'disk_write_bps'], labels: ['Read', 'Write'] },
  { title: 'Database size', keys: ['db_size'] },
  { title: 'Storage used', keys: ['storage_used'] },
  { title: 'Load average (1 min)', keys: ['load1'] },
  { title: 'Cache hit percent', keys: ['cache_hit_percent'] },
  { title: 'Longest running query', keys: ['longest_query_seconds'] },
  { title: 'Replication lag', keys: ['replication_lag_seconds'] },
  { title: 'Deadlocks', keys: ['deadlocks'] },
  { title: 'Slow queries', keys: ['slow_queries'] },
  { title: 'Swap percent', keys: ['swap_percent'] },
  { title: 'IOPS', keys: ['read_iops', 'write_iops'], labels: ['Read', 'Write'] },
  { title: 'I/O busy percent', keys: ['io_percent'] },
  { title: 'Commits and rollbacks', keys: ['commits_per_sec', 'rollbacks_per_sec'], labels: ['Commits', 'Rollbacks'] },
  { title: 'Sessions by state', keys: ['active_connections', 'sessions_idle', 'sessions_idle_in_transaction', 'sessions_waiting_lock'], labels: ['Active', 'Idle', 'Idle in transaction', 'Waiting for a lock'] },
  { title: 'Rows read', keys: ['rows_returned_per_sec', 'rows_fetched_per_sec'], labels: ['Returned', 'Fetched'] },
  { title: 'Rows changed', keys: ['rows_inserted_per_sec', 'rows_updated_per_sec', 'rows_deleted_per_sec'], labels: ['Inserted', 'Updated', 'Deleted'] },
  { title: 'Statements', keys: ['selects_per_sec', 'inserts_per_sec', 'updates_per_sec', 'deletes_per_sec'], labels: ['SELECT', 'INSERT', 'UPDATE', 'DELETE'] },
  { title: 'Connections opened and failed', keys: ['connections_opened', 'failed_connections'], labels: ['Opened', 'Failed'] },
  { title: 'Transaction log written', keys: ['wal_bytes_per_sec'] },
  { title: 'Maximum used transaction IDs', keys: ['max_xid_age'] },
  { title: 'Row lock waits', keys: ['row_lock_waits'] },
  { title: 'Temporary files', keys: ['temp_files'] },
  { title: 'Temporary tables on disk', keys: ['tmp_disk_tables'] },
];

// a wait: a spinner and a line that keeps changing ("Counting your databases...")
const loading = (what) => busyLine(what, { cls: 'busy pad' });
const copyButton = (value) => h('button', { class: 'btn', type: 'button', text: 'Copy', onclick: async (e) => {
  const btn = e.currentTarget;
  try { await navigator.clipboard.writeText(value); btn.textContent = 'Copied'; setTimeout(() => { btn.textContent = 'Copy'; }, 1500); } catch (err) { toast('Select the text and copy it with Ctrl+C.', 'info'); }
} });

function failure(err, retry) {
  if (err.status === 423) return [card('', empty('One password is missing', err.message, h('button', { class: 'btn primary', onclick: retry, text: 'Enter password' })))];
  return [err.data && err.data.diagnosis ? diagnosisBlock(err.data.diagnosis) : null,
    card('', empty(err.status === 503 ? 'The server cannot be reached' : 'This could not be read from the server',
      err.status === 503 || !(err.data && err.data.diagnosis) ? err.message : '', h('button', { class: 'btn', onclick: retry, text: 'Try again' })))].filter(Boolean);
}


// A view that opens at once with the values kept from the last read, clearly marked with their time, while
// the server is read again. The fresh values replace them as soon as they arrive; if the read fails, the
// page says so and that the values shown may be out of date.
export function keptView({ host, fetch, render, what }) {
  let alive = true; let timer = null;
  const stamp = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  const bar = (res) => {
    if (res.refreshing) return h('div', { class: 'banner info kept' }, busyLine(what, { cls: 'busy' }),
      h('span', { class: 'muted', style: 'margin-left:auto;font-size:12px', text: `meanwhile showing the copy from ${stamp(res.as_of)}` }));
    if (res.refresh_error) return h('div', { class: 'banner bad' }, icon('warn'), h('div', {}, h('strong', { text: `These values are from ${stamp(res.as_of)} and may be out of date. ` }), `Reading them again failed: ${res.refresh_error}`),
      h('button', { class: 'btn', type: 'button', text: 'Try again', onclick: () => load('refresh') }));
    return h('div', { class: 'kept-ok muted' }, icon('check', 14), h('span', { text: `Read from the server at ${stamp(res.as_of)}` }),
      h('button', { class: 'linkbtn', type: 'button', text: 'Read again', onclick: () => load('refresh') }));
  };
  async function load(how = '') {
    clearTimeout(timer);
    if (!alive) return;
    if (how === 'refresh') host.replaceChildren(loading(what));
    let res;
    try { res = await withCredentials(() => fetch(how)); } catch (err) { host.replaceChildren(...failure(err, () => load('refresh'))); return; }
    if (!isLive(host) && how) { alive = false; return; }
    if (res.pending) {                       // first read still running (started when the server was opened)
      if (how !== 'peek') host.replaceChildren(loading(what));
      timer = setTimeout(() => { if (isLive(host)) load('peek'); else alive = false; }, 1000);
      return;
    }
    const body = render(res);
    host.replaceChildren(bar(res), h('div', { class: res.refreshing || res.refresh_error ? 'kept-old' : '' }, body));
    if (res.refreshing) timer = setTimeout(() => { if (isLive(host)) load('peek'); else alive = false; }, 1000);
  }
  return load();
}

// ----------------------------------------------------------------- metrics
// Dashboards, as the tuning manual groups them: what to look at first, where the time goes, vacuum (purge), the write
// path, replication and the machine. Charts whose metrics this engine does not have, or that measured nothing in the
// period, are left out; a section with nothing left says so.
const DASHBOARDS = [
  { id: 'overview', title: 'Overview', sections: [
    { title: 'Health', charts: [CHARTS[0], CHARTS[1], CHARTS[2], { title: 'Connections, percent of the limit', keys: ['connections_percent'] }] },
    { title: 'Load', charts: [CHARTS[3], CHARTS[4], CHARTS[5], CHARTS[19], { title: 'Cache hit percent', keys: ['cache_hit_percent'] }, CHARTS[24]] },
  ] },
  { id: 'time', title: 'Where the time goes', sections: [
    { title: 'Sessions', charts: [CHARTS[20], { title: 'Threads running', keys: ['threads_running'] },
      { title: 'Longest running query', keys: ['longest_query_seconds'] },
      { title: 'Oldest open transaction', keys: ['longest_transaction_seconds', 'oldest_backend_seconds'], labels: ['Transaction', 'Session'] },
      { title: 'Idle in transaction for', keys: ['idle_in_transaction_seconds'] }] },
    { title: 'Locks', charts: [{ title: 'Sessions waiting for a lock', keys: ['sessions_waiting_lock'] }, { title: 'Deadlocks', keys: ['deadlocks'] },
      { title: 'Row lock waits', keys: ['row_lock_waits', 'table_lock_waits'], labels: ['Row', 'Table'] }, { title: 'Row lock time (ms)', keys: ['row_lock_time_ms'] },
      { title: 'Queries cancelled by recovery conflicts', keys: ['conflicts'] }] },
    { title: 'Work done', charts: [CHARTS[23], CHARTS[21], CHARTS[22], { title: 'Slow queries', keys: ['slow_queries'] },
      { title: 'Bytes to and from clients', keys: ['db_bytes_in', 'db_bytes_out'], labels: ['In', 'Out'] }] },
    { title: 'Sorts and temporary data', charts: [{ title: 'Temporary files', keys: ['temp_files'] }, { title: 'Temporary data written', keys: ['temp_bytes_per_sec'] },
      { title: 'Temporary tables', keys: ['tmp_tables', 'tmp_disk_tables'], labels: ['In memory', 'On disk'] }] },
  ] },
  { id: 'vacuum', title: 'Vacuum and maintenance', mysqlTitle: 'Purge and maintenance', sections: [
    { title: 'Dead rows and autovacuum', charts: [{ title: 'Dead and live rows', keys: ['dead_tuples', 'live_tuples'], labels: ['Dead', 'Live'] },
      { title: 'Autovacuum workers busy', keys: ['autovacuum_workers'] }, { title: 'Undo history not yet purged', keys: ['history_list_length'] }] },
    { title: 'Transaction ID wraparound', charts: [{ title: 'Wraparound used', keys: ['xid_wraparound_percent'] }, { title: 'Oldest transaction ID age', keys: ['max_xid_age'] }] },
    { title: 'Data integrity', charts: [{ title: 'Checksum failures', keys: ['checksum_failures'] }, { title: 'Sessions ended abnormally', keys: ['sessions_ended_abnormally'] }] },
  ] },
  { id: 'writes', title: 'Write path', sections: [
    { title: 'Transaction log', charts: [{ title: 'Transaction log written', keys: ['wal_bytes_per_sec'] }, { title: 'Transaction log on disk', keys: ['wal_storage'] },
      { title: 'Waits for log buffer space', keys: ['log_waits'] }] },
    { title: 'Checkpoints and flushing', charts: [{ title: 'Checkpoints', keys: ['checkpoints'] }, { title: 'Checkpoints forced by WAL volume', keys: ['checkpoints_requested_percent'] },
      { title: 'Buffers written by checkpoints', keys: ['checkpoint_buffers'] }, { title: 'Dirty pages in the buffer pool', keys: ['dirty_pages_percent'] }] },
    { title: 'Storage engine I/O', charts: [{ title: 'Data read and written', keys: ['innodb_data_read_bps', 'innodb_data_written_bps'], labels: ['Read', 'Written'] },
      { title: 'Time reading and writing blocks (ms)', keys: ['io_read_time_ms', 'io_write_time_ms'], labels: ['Read', 'Write'] }, CHARTS[7], CHARTS[17]] },
  ] },
  { id: 'replication', title: 'Replication', sections: [
    { title: 'Replicas', charts: [{ title: 'Replication lag', keys: ['replication_lag_seconds'] }, { title: 'Replication lag (bytes)', keys: ['replication_lag_bytes'] },
      { title: 'Connected replicas', keys: ['replicas'] }] },
    { title: 'Replication slots', charts: [{ title: 'Inactive slots', keys: ['inactive_slots'] }, { title: 'Transaction log kept by slots', keys: ['slot_retained_wal'] }] },
  ] },
  { id: 'machine', title: 'Machine', sections: [
    { title: 'Compute', charts: [{ title: 'CPU', keys: ['cpu_percent', 'cpu_iowait_percent'], labels: ['Busy', 'Waiting for I/O'] }, CHARTS[10]] },
    { title: 'Memory', charts: [CHARTS[1], { title: 'Memory used', keys: ['memory_used'] }, CHARTS[16]] },
    { title: 'Storage', charts: [CHARTS[2], { title: 'Storage used and free', keys: ['storage_used', 'storage_free'], labels: ['Used', 'Free'] }, CHARTS[8],
      { title: 'Backups on disk', keys: ['backup_storage'] }] },
    { title: 'Disk I/O', charts: [CHARTS[7], CHARTS[17], CHARTS[18], { title: 'Disk queue depth', keys: ['disk_queue_depth'] }] },
    { title: 'Network', charts: [CHARTS[6]] },
  ] },
];

// the alert rules that watch a chart's metrics on this server: a chip in the header, dashed threshold lines in the chart
function alertState(keys, alerting) {
  if (!alerting) return null;
  const rules = alerting.rules.filter((r) => keys.includes(r.metric));
  const on = rules.filter((r) => r.enabled);
  const firing = on.filter((r) => r.firing.includes(alerting.server.name));
  const pending = on.filter((r) => !firing.includes(r) && r.pending.includes(alerting.server.name));
  return { rules, on, firing, pending };
}

function alertChip(def, keys, st, alerting) {
  if (!st) return null;
  const may = alerting.store.can('alerts.manage', alerting.server);
  const add = () => openRuleDialog({ store: alerting.store, server: alerting.server, preset: { metric: keys[0], name: def.title }, onDone: alerting.onChange });
  if (!st.rules.length) {
    return may ? h('button', { type: 'button', class: 'al none', title: 'No alert rule watches this metric. Add one.', onclick: add }, '+ Alert') : null;
  }
  const [cls, text] = st.firing.length ? ['firing', `Firing · ${st.firing.length}`] : st.pending.length ? ['pending', 'Pending'] : st.on.length ? ['ok', `OK · ${st.on.length} rule${st.on.length === 1 ? '' : 's'}`] : ['', 'Rules off'];
  let closeIt = () => {};
  return h('button', { type: 'button', class: `al ${cls}`, title: st.rules.map((r) => `${r.name}: ${r.condition}${r.enabled ? '' : ' (off)'}`).join('\n'), onclick: () => {
    dialog({
      title: `Alert rules for "${def.title}"`, wide: true,
      body: h('div', { class: 'list' }, st.rules.map((r) => h('div', { class: 'li' },
        h('span', { class: `chip ${!r.enabled ? '' : st.firing.includes(r) ? 'bad' : st.pending.includes(r) ? 'warn' : 'ok'}`,
          text: !r.enabled ? 'Off' : st.firing.includes(r) ? 'Firing' : st.pending.includes(r) ? 'Pending' : 'Normal' }),
        h('div', { class: 'grow', style: 'white-space:normal' }, h('b', { text: r.name }), h('div', { class: 'muted small', text: `${r.condition} · ${r.severity_label} · ${r.scope_label}` })),
        r.may_manage ? h('button', { class: 'linkbtn', type: 'button', text: 'Edit', onclick: () => { closeIt(); openRuleDialog({ store: alerting.store, server: alerting.server, rule: r, onDone: alerting.onChange }); } }) : null))),
      actions: (close) => { closeIt = close; return [may ? h('button', { class: 'btn', text: 'Add another rule', onclick: () => { close(); add(); } }) : null,
        h('a', { class: 'btn', href: `#/servers/${encodeURIComponent(alerting.server.name)}/alerts`, text: 'All alerts of this server', onclick: close }),
        h('button', { class: 'btn primary', text: 'Close', onclick: close })].filter(Boolean); },
    });
  } }, text);
}

export function chartCard(def, data, compact = false, onRemove = null, agg = 'avg', alerting = null) {
  const meta = Object.fromEntries(data.catalog.map((m) => [m.key, m]));
  const keys = def.keys.filter((k) => meta[k]);
  if (!keys.length) return null;
  const unit = meta[keys[0]].unit;
  const series = keys.map((k) => ({ label: (def.labels && def.labels[def.keys.indexOf(k)]) || meta[k].label, points: data.series[k] || [] }));
  const last = keys.map((k) => (data.latest[k] ? formatValue(data.latest[k][1], unit) : '--')).join(' / ');
  const st = alertState(keys, alerting);
  // a threshold of a rule that adds the samples of its window up is not comparable with one sample: no line for it
  const thresholds = st ? st.on.filter((r) => r.aggregation !== 'sum').map((r) => ({ value: Number(r.threshold), label: r.severity_label,
    level: sevLevel(r.severity), firing: st.firing.includes(r) })) : [];
  const aggWord = { min: 'minimum', max: 'maximum', sum: 'sum' }[agg];
  return h('section', { class: 'card metric', title: keys.map((k) => meta[k].description).join(' ') },
    h('div', { class: 'hd' }, def.title, aggWord ? h('span', { class: 'muted', text: ` (${aggWord})`, style: 'margin-left:4px' }) : null,
      alertChip(def, keys, st, alerting),
      h('span', { class: 'muted', style: 'margin-left:auto', text: last }),
      onRemove ? h('button', { class: 'linkbtn', type: 'button', title: 'Remove this chart', 'aria-label': 'Remove this chart', text: '×', style: 'margin-left:8px', onclick: onRemove }) : null),
    h('div', { class: 'bd' }, lineChart({ series, unit, since: data.range.since, until: data.range.until, step: Math.max(data.range.step, data.collection.interval), compact, height: compact ? 130 : 190, thresholds })));
}

const measured = (def, data) => def.keys.some((k) => (data.series[k] || []).length);

function availability(points) {
  return points && points.length ? formatValue((100 * points.reduce((a, p) => a + p[1], 0)) / points.length, 'percent') : '--';
}

function collectionLine(data, store, onChange) {
  const c = data.collection; const st = c.status || {};
  const parts = [];
  if (!c.enabled) parts.push(c.health ? 'Recording metrics is turned off (servers are still checked automatically).' : 'Recording metrics and automatic checks are turned off.');
  else if (!c.included) parts.push('This server is excluded from fleet operations, so it is not sampled.');
  else parts.push(st.at ? `Last sample ${relTime(st.at)}` : 'Waiting for the first sample', `one every ${c.interval} seconds`, `kept ${c.retention_days} days`);
  return h('div', { class: 'muted', style: 'display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:2px 0 14px' },
    h('span', { text: `${parts.join(' · ')}. Samples are stored on the machine that runs the portal; nothing is installed on the server.` }),
    store.can('servers.edit') ? h('button', { class: 'linkbtn', type: 'button', text: 'Background checks and metrics', onclick: onChange }) : null);
}

async function settingsDialog(done) {
  const { settings, storage } = await api.get('/api/v1/metrics/settings');
  const onOff = (v) => h('select', {}, h('option', { value: 'on', text: 'On', selected: v }), h('option', { value: 'off', text: 'Off', selected: !v }));
  const on = onOff(settings.enabled);
  const health = onOff(settings.health);
  const every = h('input', { type: 'number', min: 15, max: 3600, value: settings.interval });
  const keep = h('input', { type: 'number', min: 1, max: 730, value: settings.retention_days });
  const err = h('div', { class: 'banner bad', hidden: true });
  const f = (label, control, hint) => h('div', { class: 'field' }, h('label', { text: label }), control, hint ? h('div', { class: 'hint', text: hint }) : null);
  dialog({
    title: 'Background checks and metrics',
    body: h('div', {}, err,
      f('Check servers automatically', health, 'Every interval the portal checks that each included server can be reached and its database answers, so status is always current.'),
      f('Record metrics', on, 'Also store the measurements of each check for the charts. Applies to every server that is included in fleet operations.'),
      f('Check every (seconds)', every, 'From 15 to 3600.'), f('Keep samples for (days)', keep, 'Older samples are deleted automatically.'),
      h('p', { class: 'muted', style: 'margin-bottom:0', text: `${storage.samples.toLocaleString()} samples, ${formatValue(storage.bytes, 'bytes')}, in ${storage.path}` })),
    actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: 'Save', onclick: async () => {
        try {
          await api.put('/api/settings', { settings: { metrics_collection: on.value, health_checks: health.value, metrics_interval_seconds: String(every.value), metrics_retention_days: String(keep.value) } });
          close(); toast('Collection settings saved. They apply from the next sample.', 'ok'); done();
        } catch (e) { err.replaceChildren(icon('warn'), h('div', { text: e.message })); err.hidden = false; }
      } })],
  });
}

export async function drawMetrics({ server, body, store }) {
  // Like a cloud portal's metrics explorer: dashboards by topic, preset or custom time range, average / minimum /
  // maximum / sum per point, every metric of the engine, and charts anyone adds (kept in this browser). Each chart
  // shows the alert rules that watch it (a chip and dashed threshold lines) and can get a rule with one click.
  let agg = 'avg'; let timer = null; let last = null; let rules = [];
  let board = remembered('fleetwarden.metricsBoard', 'overview');
  let charts = savedCharts(server) || [];
  const family = server.engine && server.engine.family;
  const BOARDS = [...DASHBOARDS.map((d) => [d.id, family === 'mysql' && d.mysqlTitle ? d.mysqlTitle : d.title]), ['all', 'All metrics'], ['mine', 'My charts']];
  if (!BOARDS.some(([k]) => k === board)) board = 'overview';
  const host = h('div');
  const picker = timePicker({ key: 'metrics', def: '1h', onChange: () => load() });
  const aggSel = h('select', { 'aria-label': 'Combine the samples of each point by', onchange: (e) => { agg = e.target.value; load(); } },
    [['avg', 'Average'], ['min', 'Minimum'], ['max', 'Maximum'], ['sum', 'Sum']].map(([v, t]) => h('option', { value: v, text: t })));
  const tabs = h('div', { class: 'seg dash-tabs', role: 'tablist', 'aria-label': 'Dashboards' });
  const drawTabs = () => tabs.replaceChildren(...BOARDS.map(([k, label]) => h('button', { type: 'button', role: 'tab', class: k === board ? 'on' : '',
    'aria-selected': String(k === board), text: label, onclick: () => { board = k; remember('fleetwarden.metricsBoard', k); drawTabs(); draw(); } })));
  drawTabs();
  const refresh = h('button', { class: 'btn', type: 'button', text: 'Refresh', onclick: () => load() });
  const collect = server.enabled ? h('button', { class: 'btn', type: 'button', text: 'Collect now', title: 'Take a sample now instead of waiting for the next one', onclick: async (e) => {
    const btn = e.currentTarget; btn.disabled = true;
    try { const { status } = await v1.collectMetrics(server.name); toast(status.ok ? 'A new sample was taken.' : `The sample failed: ${status.error}`, status.ok ? 'ok' : 'bad'); await load(); }
    catch (err) { toast(err.message, 'bad'); } finally { btn.disabled = false; }
  } }) : null;
  body.replaceChildren(h('div', { class: 'toolbar' }, picker.el, aggSel, h('span', { style: 'flex:1' }), refresh, collect), tabs, host);
  const alerting = () => ({ rules, server, store, onChange: () => load() });

  function grid(defs, data, opts = {}) {
    const cards = defs.map((c, i) => chartCard(c, data, opts.compact, opts.remove ? () => opts.remove(i) : null, agg, alerting())).filter(Boolean);
    return cards.length ? h('div', { class: opts.compact ? 'charts small' : 'charts' }, cards) : null;
  }

  function dashboard(data) {
    if (board === 'mine') {
      const remove = (i) => { charts = charts.filter((_, n) => n !== i); saveCharts(server, charts); draw(); };
      return [h('div', { class: 'dash-hd' }, h('h3', { text: 'My charts' }), h('span', { class: 'muted small', text: 'Kept in this browser.' }),
        h('span', { style: 'flex:1' }),
        h('button', { class: 'btn', type: 'button', text: 'Add chart', onclick: () => addChartDialog(data.catalog, (c) => { charts = [...charts, c]; saveCharts(server, charts); draw(); }) }),
        charts.length ? h('button', { class: 'btn', type: 'button', text: 'Remove all', onclick: () => { charts = []; saveCharts(server, null); draw(); } }) : null),
      charts.length ? grid(charts, data, { remove }) : card('', empty('No charts of your own yet', 'Add a chart: one metric, or several with the same unit in one chart.'))];
    }
    if (board === 'all') {
      const groups = [...new Set(data.catalog.map((m) => m.group))].filter((g) => g !== 'Availability');
      return groups.map((g) => {
        const defs = data.catalog.filter((m) => m.group === g).map((m) => ({ title: m.label, keys: [m.key] }));
        const shown = defs.filter((d) => measured(d, data));
        return h('div', { class: 'dash-sec' }, h('div', { class: 'dash-hd' }, h('h3', { text: g }),
          h('span', { class: 'muted small', text: shown.length < defs.length ? `${defs.length - shown.length} not measured in this period` : '' })),
        grid(shown, data, { compact: true }) || h('div', { class: 'muted small', style: 'margin-bottom:14px', text: 'Nothing measured in this period.' }));
      });
    }
    const d = DASHBOARDS.find((x) => x.id === board);
    const secs = d.sections.map((sec) => {
      const shown = sec.charts.filter((c) => c.keys.some((k) => data.catalog.some((m) => m.key === k)) && measured(c, data));
      const exists = sec.charts.some((c) => c.keys.some((k) => data.catalog.some((m) => m.key === k)));
      if (!exists) return null;                               // a section this engine has nothing for
      return h('div', { class: 'dash-sec' }, h('div', { class: 'dash-hd' }, h('h3', { text: sec.title })),
        grid(shown, data) || h('div', { class: 'muted small', style: 'margin-bottom:14px', text: 'Nothing measured in this period.' }));
    }).filter(Boolean);
    const tip = { vacuum: 'tuning', writes: 'tuning', time: 'queries' }[board];
    return [...secs, tip ? h('div', { class: 'muted small', style: 'margin-top:4px' }, tip === 'tuning' ? 'What to change: ' : 'Which statements: ',
      h('a', { href: `#/servers/${encodeURIComponent(server.name)}/${tip}`, text: tip === 'tuning' ? 'Performance tuning' : 'Queries' })) : null];
  }

  function draw() {
    const data = last; if (!data) return;
    const st = data.collection.status || {};
    const w = picker.get();
    const span = w.live ? w.label.split(' · ')[0].toLowerCase() : 'chosen period';
    const firing = rules.filter((r) => r.firing.includes(server.name)).length;
    const tiles = [
      ['Server reachable', availability(data.series.server_up), `of samples in the ${span}`],
      ['Database up', availability(data.series.db_up), 'of samples in this period'],
      ['CPU', data.latest.cpu_percent ? formatValue(data.latest.cpu_percent[1], 'percent') : '--', 'now'],
      ['Memory', data.latest.memory_percent ? formatValue(data.latest.memory_percent[1], 'percent') : '--', 'now'],
      ['Storage', data.latest.storage_percent ? formatValue(data.latest.storage_percent[1], 'percent') : '--', data.latest.storage_free ? `${formatValue(data.latest.storage_free[1], 'bytes')} free` : 'now'],
      ['Connections', data.latest.connections ? formatValue(data.latest.connections[1], 'count') : '--', data.latest.connections_percent ? `${formatValue(data.latest.connections_percent[1], 'percent')} of the limit` : 'now'],
    ];
    const any = Object.values(data.series).some((p) => p.length);
    host.replaceChildren(...[
      collectionLine(data, store, () => settingsDialog(load)),
      st.error ? h('div', { class: 'banner bad' }, icon('warn'), h('div', {}, h('strong', { text: 'The last sample failed. ' }), st.error)) : null,
      st.note && !st.error ? h('div', { class: 'banner info' }, icon('info'), h('div', {}, h('strong', { text: 'Only machine metrics are collected. ' }), st.note),
        store.can('servers.edit', server) && data.needs_password ? h('button', { class: 'btn primary', type: 'button', text: 'Enter password', onclick: async () => {
          if (await askPassword({ needs: 'service', server: server.name, account: server.service_account })) { await v1.collectMetrics(server.name).catch(() => null); load(); }
        } }) : null) : null,
      h('div', { class: 'kpis' }, tiles.map(([l, v, s]) => h('div', { class: 'kpi' }, h('div', { class: 'l', text: l }), h('div', { class: 'v', text: v }), h('div', { class: 's', text: s }))),
        h('a', { class: `kpi kpi-link${firing ? ' bad' : ''}`, href: `#/servers/${encodeURIComponent(server.name)}/alerts` }, h('div', { class: 'l', text: 'Alerts' }),
          h('div', { class: 'v', text: firing ? `${firing} firing` : rules.some((r) => r.enabled) ? 'None firing' : 'No rules' }),
          h('div', { class: 's', text: `${rules.filter((r) => r.enabled).length} rule${rules.filter((r) => r.enabled).length === 1 ? '' : 's'} watch this server` }))),
      any ? h('div', { class: 'dash' }, ...dashboard(data).filter(Boolean))
        : card('', empty('No samples in this period', data.collection.enabled ? `The portal takes a sample every ${data.collection.interval} seconds. Charts appear after the second one.` : 'Recording metrics is turned off: turn it on to see history.')),
    ].filter(Boolean));
  }

  async function load() {
    clearTimeout(timer);
    const w = picker.get();
    try {
      const [m, r] = await Promise.all([v1.metrics(server.name, null, { agg, since: w.since, until: w.until, step: w.step }), v1.alertRules(server.name).catch(() => null)]);
      last = m; if (r) rules = r.rules;
    } catch (err) { host.replaceChildren(card('', empty('Metrics are unavailable', err.message))); return; }
    draw();
    // a recent window follows the time by itself (a custom one is fixed)
    if (w.live && ['30m', '1h', '4h'].includes(w.range)) timer = setTimeout(() => { if (isLive(body)) load(); }, Math.max(15, last.collection.interval) * 1000);
  }
  host.replaceChildren(loading('metrics'));
  await load();
}

// "Add chart": every metric of this engine, grouped; the metrics of one chart share one unit (one y-axis)
function addChartDialog(catalog, onAdd) {
  const chosen = new Set();
  const title = h('input', { type: 'text', placeholder: 'Chart title (optional)', 'aria-label': 'Chart title' });
  const search = h('input', { type: 'search', placeholder: 'Find a metric', 'aria-label': 'Find a metric', oninput: () => drawList() });
  const list = h('div', { class: 'metric-pick' });
  const groups = [...new Set(catalog.map((m) => m.group))];
  function drawList() {
    const unit = chosen.size ? catalog.find((m) => chosen.has(m.key)).unit : null;
    const q = search.value.trim().toLowerCase();
    list.replaceChildren(...groups.map((g) => {
      const items = catalog.filter((m) => m.group === g && (!q || `${m.label} ${m.description}`.toLowerCase().includes(q)));
      if (!items.length) return null;
      return h('div', {}, h('div', { class: 'pick-group', text: g }), ...items.map((m) => h('label', { class: 'pick', title: m.description },
        h('input', { type: 'checkbox', checked: chosen.has(m.key), disabled: unit && m.unit !== unit && !chosen.has(m.key),
          onchange: (e) => { if (e.target.checked) chosen.add(m.key); else chosen.delete(m.key); drawList(); } }),
        h('span', { text: m.label }), h('span', { class: 'muted', text: ` — ${m.description}` }))));
    }).filter(Boolean));
  }
  drawList();
  dialog({
    title: 'Add a chart', wide: true,
    body: h('div', {}, h('div', { style: 'display:flex;gap:8px;margin-bottom:8px' }, search, title),
      h('div', { class: 'muted', style: 'margin-bottom:6px', text: 'Pick one or more metrics with the same unit.' }), list),
    actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: 'Add', onclick: () => {
        if (!chosen.size) { toast('Pick at least one metric.', 'bad'); return; }
        const keys = [...chosen];
        onAdd({ title: title.value.trim() || keys.map((k) => catalog.find((m) => m.key === k).label).join(', '), keys });
        close();
      } })],
  });
}

const chartsKey = (server) => `fleetwarden.charts.${server.name}`;
function savedCharts(server) {
  try { const v = JSON.parse(localStorage.getItem(chartsKey(server)) || 'null'); return Array.isArray(v) && v.length ? v : null; } catch (e) { return null; }
}
function saveCharts(server, list) {
  try { if (list) localStorage.setItem(chartsKey(server), JSON.stringify(list)); else localStorage.removeItem(chartsKey(server)); } catch (e) { /* only a convenience */ }
}

// four small charts for the Overview page, over a time range the viewer picks (remembered in this browser)
const TILE_RANGES = [['1h', '1 hour'], ['6h', '6 hours'], ['24h', '24 hours'], ['7d', '7 days'], ['30d', '30 days']];
export async function overviewCharts({ server, href }) {
  const host = h('div');
  let range = remembered('fleetwarden.overviewRange', '1h');
  if (!TILE_RANGES.some(([k]) => k === range)) range = '1h';
  const picks = [CHARTS[0], CHARTS[1], CHARTS[2], CHARTS[3]];
  const grid = h('div', { class: 'charts small' });
  const draw = (data) => grid.replaceChildren(...picks.map((c) => chartCard(c, data, true)));
  try {
    const data = await v1.metrics(server.name, range);
    if (!Object.values(data.series).some((p) => p.length) && range === '1h') return null;      // nothing recorded at all
    draw(data);
  } catch (e) { return null; }
  const pick = segPicker(TILE_RANGES, range, async (v) => {
    range = v; remember('fleetwarden.overviewRange', v);
    grid.style.opacity = '0.5';
    try { draw(await v1.metrics(server.name, range)); } catch (e) { toast(e.message, 'bad'); }
    grid.style.opacity = '';
  }, 'Monitoring time range', true);
  host.append(h('div', { class: 'sechd' }, h('h3', { text: 'Monitoring' }), pick, h('a', { href: href('metrics'), text: 'See all metrics', style: 'margin-left:auto' })), grid);
  return host;
}

// ------------------------------------------------------------------- logs
export async function drawLogs({ server, body, href }) {
  // Like a cloud portal's diagnostic logs: one row per entry (time, level, category, database, user, application,
  // client, message), newest first, with filters, the server's own logging settings, and a CSV export for audits.
  let lines = 1000; let data = null; let level = 'all'; let category = ''; let db = ''; let user = ''; let hidePortal = true; let open = null;
  const host = h('div');
  const search = h('input', { type: 'search', placeholder: 'Search messages', 'aria-label': 'Search messages', oninput: () => draw() });
  // how much of the log: the newest lines, or a time range (the last hour, today, ... or from - to)
  let range = null;               // null: by lines; else { since, until } in seconds
  const toInput = (ts) => new Date((ts - new Date().getTimezoneOffset() * 60) * 1000).toISOString().slice(0, 16);
  const fromEl = h('input', { type: 'datetime-local', 'aria-label': 'From' });
  const untilEl = h('input', { type: 'datetime-local', 'aria-label': 'To' });
  const customBox = h('span', { class: 'custom-range', hidden: true }, fromEl, h('span', { class: 'muted', text: 'to' }), untilEl,
    h('button', { class: 'btn', type: 'button', text: 'Apply', onclick: () => {
      const a = Math.floor(new Date(fromEl.value).getTime() / 1000); const b = Math.floor(new Date(untilEl.value).getTime() / 1000);
      if (!a || !b || b <= a) { toast('Choose a start before the end.', 'bad'); return; }
      range = { since: a, until: b }; load();
    } }));
  const TIMES = [['h1', 'Last hour', 3600], ['today', 'Today', 0], ['h24', 'Last 24 hours', 86400], ['d7', 'Last 7 days', 604800], ['custom', 'Custom range...', 0]];
  const count = h('select', { 'aria-label': 'How much of the log to read', onchange: (e) => {
    const v = e.target.value; customBox.hidden = v !== 'custom';
    const now = Math.floor(Date.now() / 1000);
    if (/^\d+$/.test(v)) { lines = Number(v); range = null; load(); return; }
    if (v === 'custom') { if (!fromEl.value) { fromEl.value = toInput(now - 3600); untilEl.value = toInput(now); } return; }
    const start = v === 'today' ? Math.floor(new Date(new Date().toDateString()).getTime() / 1000) : now - TIMES.find((x) => x[0] === v)[2];
    range = { since: start, until: now }; load();
  } }, [h('optgroup', { label: 'Newest lines' }, [200, 1000, 2000, 5000].map((n) => h('option', { value: n, text: `Last ${n} lines`, selected: n === lines }))),
    h('optgroup', { label: 'Time range' }, TIMES.map(([v, t]) => h('option', { value: v, text: t })))]);
  const portalBox = h('input', { type: 'checkbox', checked: hidePortal, onchange: (e) => { hidePortal = e.target.checked; draw(); } });
  const exportBtn = h('button', { class: 'btn', type: 'button', text: 'Export CSV', onclick: () => exportCsv() });
  const meta = h('div', { class: 'muted', style: 'font-size:12.5px;margin:-4px 0 10px' });
  body.replaceChildren(h('div', { class: 'toolbar' }, search, count, customBox,
    h('label', { class: 'muted', style: 'display:flex;gap:6px;align-items:center;white-space:nowrap', title: 'Health checks and metrics of the portal itself (application fleetwarden-portal)' }, portalBox, "Hide the portal's own queries"),
    h('span', { style: 'flex:1' }), h('button', { class: 'btn', type: 'button', text: 'Refresh', onclick: () => load() }), exportBtn), meta, host);

  const LEVEL_TABS = [['all', 'All'], ['error', 'Errors'], ['warning', 'Warnings'], ['info', 'Information']];
  const fmtTime = (ts) => (ts ? String(ts).replace(/\.(\d{3})\d*/, '.$1') : '');
  const visible = () => {
    const q = search.value.trim().toLowerCase();
    return (data.entries || []).filter((e) => (!hidePortal || !e.portal)
      && (!category || e.category === category) && (!db || e.db === db) && (!user || e.user === user)
      && (!q || `${e.message} ${(e.extra || []).map((x) => x.text).join(' ')} ${e.user || ''} ${e.db || ''} ${e.app || ''} ${e.client || ''}`.toLowerCase().includes(q)));
  };

  function recordingCard() {
    const rec = data.recording || [];
    if (!rec.length) return null;
    const item = (r) => h('div', { class: `rec ${r.on ? 'on' : 'off'}` },
      h('span', { class: 'mark', text: r.on ? '✓' : '✗' }),
      h('div', {}, h('strong', { text: r.what }), h('div', { class: 'muted' }, h('span', { class: 'mono', text: r.param }), ` = ${r.value}`)));
    const note = h('p', { class: 'muted', style: 'margin:12px 0 0' }, 'To record more, change these under ', h('a', { href: href('parameters'), text: 'Server parameters' }),
      ' (category "Reporting and Logging"). Logging every statement can make the log very large.');
    const summary = h('summary', { class: 'hd' }, 'What this server records in its log',
      h('span', { class: 'muted', text: `${rec.filter((r) => r.on).length} of ${rec.length} turned on, from the logging parameters` }));
    return h('details', { class: 'card logrec' }, summary, h('div', { class: 'bd' }, h('div', { class: 'recgrid' }, rec.map(item)), note));
  }

  function draw() {
    if (!data) return;
    const base = visible();
    const rows = base.filter((e) => level === 'all' || e.severity === level || (level === 'info' && e.severity === 'debug')).slice().reverse();
    const all = data.entries || [];
    const opts = (key) => [...new Set(all.filter((e) => !hidePortal || !e.portal).map((e) => e[key]).filter(Boolean))].sort();
    const n = (sev) => base.filter((e) => sev === 'all' || e.severity === sev || (sev === 'info' && e.severity === 'debug')).length;
    const select = (label, value, values, set) => h('select', { 'aria-label': label, onchange: (ev) => { set(ev.target.value); draw(); } },
      h('option', { value: '', text: `All ${label.toLowerCase()}` }), values.map((v) => h('option', { value: v, text: v, selected: v === value })));
    const levelChip = (sev) => h('span', { class: `lvl ${sev}`, text: { error: 'Error', warning: 'Warning', info: 'Info', debug: 'Debug' }[sev] || sev });
    const table = h('table', { class: 'grid logs' },
      h('colgroup', {}, ['232px', '80px', '150px', '170px', ''].map((w) => h('col', { style: w ? `width:${w}` : '' }))),
      h('thead', {}, h('tr', {}, ['Time', 'Level', 'Category', 'User @ database', 'Message'].map((t) => h('th', { text: t })))),
      h('tbody', {}, rows.slice(0, 1000).flatMap((e) => {
        const isOpen = open === e;
        const tr = h('tr', { class: `${e.severity}${isOpen ? ' open' : ''}`, onclick: () => { open = isOpen ? null : e; draw(); } },
          h('td', { class: 'mono', text: fmtTime(e.ts) }), h('td', {}, levelChip(e.severity)), h('td', { text: e.category }),
          h('td', { text: e.user || e.db ? `${e.user || ''}${e.db ? ' @ ' + e.db : ''}` : '' }),
          h('td', { class: 'msg' }, h('span', { text: e.message.split('\n')[0] }), e.extra && e.extra.length ? h('span', { class: 'muted', text: `  +${e.extra.length}` }) : null));
        if (!isOpen) return [tr];
        return [tr, h('tr', { class: 'detail' }, h('td', { colspan: 5 },
          h('div', { class: 'kvline' }, [['Level', e.level], ['User', e.user], ['Database', e.db], ['Application', e.app], ['Client', e.client],
            ['Process', e.pid], ['SQL state', e.sqlstate], ['Backend', e.backend]].filter((x) => x[1]).map(([k, v]) => h('span', {}, h('span', { class: 'muted', text: `${k} ` }), h('span', { class: 'mono', text: v })))),
          h('pre', { class: 'mono', text: e.message }),
          (e.extra || []).map((x) => h('div', {}, h('div', { class: 'muted', style: 'margin-top:8px', text: x.label }), h('pre', { class: 'mono', text: x.text })))))];
      })));
    host.replaceChildren(...[recordingCard(),
      h('div', { class: 'toolbar', style: 'flex-wrap:wrap' },
        h('div', { class: 'seg', role: 'tablist' }, LEVEL_TABS.map(([k, t]) => h('button', { type: 'button', class: level === k ? 'on' : '', onclick: () => { level = k; draw(); } }, `${t} (${n(k)})`))),
        select('Categories', category, [...new Set(all.map((e) => e.category))].sort(), (v) => { category = v; }),
        select('Databases', db, opts('db'), (v) => { db = v; }),
        select('Users', user, opts('user'), (v) => { user = v; })),
      card('', rows.length ? h('div', {}, h('div', { class: 'tablewrap' }, table),
        rows.length > 1000 ? h('div', { class: 'muted', style: 'padding:10px 16px', text: `Showing the newest 1000 of ${rows.length} entries. Narrow the filters or export to CSV for all of them.` }) : null)
        : empty('Nothing matches', 'Change the filters, or read more of the log.'))].filter(Boolean));
    const fmt = { jsonlog: 'JSON log', csvlog: 'CSV log', stderr: 'text log' }[data.format] || 'log';
    const hidden = (data.entries || []).filter((e) => e.portal).length;
    const when = data.window ? ` · ${new Date(data.window.since * 1000).toLocaleString()} to ${new Date(data.window.until * 1000).toLocaleString()}${data.capped || data.truncated ? ' (the newest part only: a very large log)' : ''}` : '';
    meta.textContent = `${rows.length} of ${(data.entries || []).length} entries${when} · ${fmt}: ${data.source}${hidePortal && hidden ? ` · ${hidden} of the portal's own hidden` : ''}`;
  }

  function exportCsv() {
    const cell = (v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`;
    const head = ['Time', 'Level', 'Severity', 'Category', 'Database', 'User', 'Application', 'Client', 'Process', 'SQL state', 'Message', 'Detail'];
    const out = [head.map(cell).join(',')].concat(visible().map((e) => [fmtTime(e.ts), e.level, e.severity, e.category, e.db, e.user, e.app, e.client, e.pid, e.sqlstate,
      e.message, (e.extra || []).map((x) => `${x.label}: ${x.text}`).join(' | ')].map(cell).join(',')));
    const a = h('a', { href: URL.createObjectURL(new Blob(['﻿' + out.join('\r\n')], { type: 'text/csv' })),
      download: `${server.name}_log_${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.csv` });
    document.body.appendChild(a); a.click(); a.remove();
  }

  async function load() {
    host.replaceChildren(loading('logs'));
    try {
      data = (await withCredentials(() => (range ? v1.logsRange(server.name, range.since, range.until) : v1.logs(server.name, lines)))).logs;
      open = null;
      if (!(data.entries || []).length) { host.replaceChildren(card('', empty('The log is empty', `Nothing has been written to ${data.source} yet.`))); meta.textContent = ''; return; }
      draw();
    } catch (err) { meta.textContent = ''; host.replaceChildren(...failure(err, load)); }
  }
  if (!server.enabled) { host.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to read its log.'))); return; }
  await load();
}

// ---------------------------------------------------------------- connect
export async function drawConnect({ server, body }) {
  body.replaceChildren(loading('connect'));
  const { connect } = await v1.connect(server.name);
  const groups = {};
  connect.items.forEach((i) => (groups[i.group] ||= []).push(i));
  const TITLES = { Server: ['Connect to the server', 'Sign in to the machine itself.'], Applications: ['Connect an application', 'Replace <user> and <password> with a database account. The portal never shows passwords.'] };
  body.replaceChildren(
    card('Endpoint', h('div', { class: 'bd' }, kv([['Host', h('span', { class: 'mono', text: connect.host })], ['Port', connect.port], ['Default database', connect.database]]))),
    ...Object.entries(groups).map(([g, items]) => card(TITLES[g][0], h('div', { class: 'bd' }, h('p', { class: 'muted', style: 'margin-top:0', text: TITLES[g][1] }),
      items.map((i) => h('div', { class: 'snippet' }, h('div', {}, h('strong', { text: i.title }), i.description ? h('span', { class: 'muted', text: ` - ${i.description}` }) : null),
        h('div', { class: 'inputrow' }, h('input', { type: 'text', readonly: true, class: 'mono', value: i.value, 'aria-label': i.title, onfocus: (e) => e.target.select() }), copyButton(i.value))))))));
}

// ------------------------------------------------------------- networking
// What the database listens on and who may connect. Changes are made here too: every change is checked by the
// server, applied, and put back automatically when anything fails (also when the portal could not sign in any more).
const HBA_TYPES = ['local', 'host', 'hostssl', 'hostnossl', 'hostgssenc', 'hostnogssenc'];
const HBA_METHODS = ['scram-sha-256', 'md5', 'trust', 'reject', 'peer', 'ident', 'password', 'cert', 'ldap', 'radius', 'pam', 'gss', 'sspi', 'bsd'];
const LISTEN_EDITABLE = { postgresql: ['listen_addresses', 'ssl', 'password_encryption', 'max_connections'],
  mysql: ['bind_address', 'max_connections', 'require_secure_transport'] };

const opDone = (id) => new Promise((resolve) => {
  const tick = async () => {
    try { const op = (await v1.operation(id)).operation; if (op.status !== 'running') { resolve(op); return; } } catch (e) { /* next round */ }
    setTimeout(tick, 1500);
  };
  tick();
});

async function runChange(start, okText) {
  try {
    const { operation } = await withCredentials(start);
    track(operation);
    const op = await opDone(operation.id);
    if (op.status === 'success') toast(okText, 'ok'); else toast(op.error || 'The change failed.', 'bad', 12000);
    return op.status === 'success';
  } catch (e) { toast(e.message, 'bad', 9000); return false; }
}

export async function drawNetworking(ctx) {
  const { server, body, store } = ctx;
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to read its network settings.'))); return; }
  const pg = server.engine.family === 'postgresql';
  const mayEdit = store.can('network.change', server) && !server.conflict;
  const again = () => drawNetworking(ctx);
  body.replaceChildren(loading('network settings'));
  await keptView({ host: body, what: 'network settings', fetch: (how) => v1.networking(server.name, how), render: ({ networking: n }) => {
    const editable = LISTEN_EDITABLE[pg ? 'postgresql' : 'mysql'];
    // ---- listening
    const listenBody = h('div', { class: 'bd' });
    function showListen() {
      listenBody.replaceChildren(
        kv([...(n.listening.length ? [['Addresses in use', h('span', { class: 'mono', text: n.listening.join(', ') })]] : []),
          ...n.settings.map((x) => [x.name, h('span', { class: 'mono', text: x.value })])]),
        mayEdit ? h('div', { style: 'margin-top:10px' }, h('button', { class: 'btn', type: 'button', text: 'Edit', onclick: editListen })) : null);
    }
    function editListen() {
      const inputs = {};
      const rows = n.settings.filter((x) => editable.includes(x.name)).map((x) => {
        inputs[x.name] = h('input', { type: 'text', class: 'mono', value: x.value, 'aria-label': x.name });
        return h('div', { class: 'field' }, h('label', { class: 'mono', text: x.name }), inputs[x.name]);
      });
      listenBody.replaceChildren(h('div', { class: 'formgrid' }, rows),
        h('div', { class: 'muted', style: 'margin-top:6px', text: 'Port is changed under Server parameters and Properties together.' }),
        h('div', { style: 'margin-top:10px;display:flex;gap:8px' },
          h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: () => saveListen(inputs) }),
          h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: showListen })));
    }
    async function saveListen(inputs) {
      const old = Object.fromEntries(n.settings.map((x) => [x.name, x.value]));
      const changed = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()]).filter(([k, v]) => v !== old[k]));
      if (!Object.keys(changed).length) { showListen(); return; }
      let restart = false;
      try {
        const { parameters } = await v1.parameters(server.name);
        restart = parameters.some((p) => changed[p.name] !== undefined && p.apply === 'static');
      } catch (e) { restart = true; }
      const list = Object.entries(changed).map(([k, v]) => `${k}: ${old[k]} → ${v}`).join('\n');
      const apply = await new Promise((resolve) => dialog({
        title: 'Save network settings',
        body: h('div', {}, h('pre', { class: 'mono', style: 'margin:0;white-space:pre-wrap', text: list }),
          h('p', { class: 'muted', text: restart ? 'Needs a restart of the database to take effect.' : 'Takes effect with a reload; nobody is disconnected.' })),
        actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(null); } }),
          restart ? h('button', { class: 'btn', text: 'Save, restart later', onclick: () => { close(); resolve('none'); } }) : null,
          h('button', { class: 'btn primary', text: restart ? 'Save and restart now' : 'Save and apply', onclick: () => { close(); resolve(restart ? 'restart' : 'reload'); } })].filter(Boolean),
      }));
      if (!apply) return;
      const oldValues = Object.fromEntries(Object.keys(changed).map((k) => [k, old[k]]));
      if (await runChange(() => v1.changeParameters(server.name, changed, oldValues, apply), 'Network settings saved.')) again();
    }
    showListen();

    // ---- who may connect
    const rulesBody = h('div');
    const cols = pg ? [['type', 'Type'], ['database', 'Database'], ['user', 'User'], ['address', 'Address'], ['method', 'Method']]
      : [['user', 'Account'], ['address', 'Allowed from'], ['method', 'Authentication']];
    function showRules() {
      rulesBody.replaceChildren(n.rules.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, [...cols.map(([, t]) => h('th', { text: t })), !pg && mayEdit ? h('th', { text: '' }) : null])),
        h('tbody', {}, n.rules.map((r) => h('tr', {}, ...cols.map(([k]) => h('td', { class: 'mono', text: r[k] || '' })),
          !pg && mayEdit ? h('td', {}, h('button', { class: 'linkbtn', type: 'button', text: 'Change host', onclick: () => changeHost(r) })) : null))))) :
        empty('No rules could be read', 'This version of the database does not expose its access rules.'),
      pg && mayEdit ? h('div', { class: 'bd' }, h('button', { class: 'btn', type: 'button', text: 'Edit rules', onclick: editRules })) : null);
    }

    async function changeHost(r) {
      const input = h('input', { type: 'text', class: 'mono', value: r.address, 'aria-label': 'New host' });
      const ok = await new Promise((resolve) => dialog({
        title: `Where ${r.user} may connect from`,
        body: h('div', {}, h('div', { class: 'field' }, h('label', { text: 'Host' }), input),
          h('p', { class: 'muted', text: '% = anywhere, 10.0.0.% = a network, localhost = this machine only. Password and rights stay. If the portal cannot sign in afterwards, the change is undone.' })),
        actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(false); } }),
          h('button', { class: 'btn primary', text: 'Save', onclick: () => { close(); resolve(true); } })],
      }));
      if (!ok || input.value.trim() === r.address) return;
      if (await runChange(() => v1.setAccountHost(server.name, r.user, r.address, input.value.trim()), 'Account changed.')) again();
    }

    async function editRules() {
      rulesBody.replaceChildren(busyLine('access rules', { cls: 'busy pad' }));
      let data;
      try { data = await withCredentials(() => v1.accessRules(server.name)); } catch (e) { toast(e.message, 'bad', 9000); showRules(); return; }
      if (data.errors.length) {
        rulesBody.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', {},
          h('strong', { text: 'pg_hba.conf has lines the server cannot use. ' }), 'Fix them on the server first: ', data.errors.join('; '))));
        return;
      }
      const rules = data.rules.map((r) => ({ ...r }));
      const tbody = h('tbody');
      const sel = (opts, value, onchange) => h('select', { onchange }, opts.map((o) => h('option', { value: o, text: o, selected: o === value })));
      const move = (i, j) => { [rules[i], rules[j]] = [rules[j], rules[i]]; draw(); };
      function draw() {
        tbody.replaceChildren(...rules.map((r, i) => h('tr', {},
          h('td', {}, sel(HBA_TYPES, r.type, (e) => { r.type = e.target.value; draw(); })),
          h('td', {}, h('input', { type: 'text', class: 'mono', value: r.database, 'aria-label': 'Database', oninput: (e) => { r.database = e.target.value; } })),
          h('td', {}, h('input', { type: 'text', class: 'mono', value: r.user, 'aria-label': 'User', oninput: (e) => { r.user = e.target.value; } })),
          h('td', {}, r.type === 'local' ? h('span', { class: 'muted', text: 'local socket' })
            : h('input', { type: 'text', class: 'mono', value: r.address, placeholder: '10.0.0.0/8', 'aria-label': 'Address', oninput: (e) => { r.address = e.target.value; } })),
          h('td', {}, sel(HBA_METHODS.includes(r.method) ? HBA_METHODS : [r.method, ...HBA_METHODS], r.method, (e) => { r.method = e.target.value; })),
          h('td', { class: 'nowrap' },
            h('button', { class: 'linkbtn', type: 'button', title: 'Move up', text: '↑', disabled: i === 0, onclick: () => move(i, i - 1) }),
            h('button', { class: 'linkbtn', type: 'button', title: 'Move down', text: '↓', disabled: i === rules.length - 1, onclick: () => move(i, i + 1) }),
            h('button', { class: 'linkbtn', type: 'button', text: 'Remove', onclick: () => { rules.splice(i, 1); draw(); } })))));
      }
      draw();
      rulesBody.replaceChildren(
        h('div', { class: 'tablewrap' }, h('table', { class: 'grid hbaedit' },
          h('thead', {}, h('tr', {}, ['Type', 'Database', 'User', 'Address', 'Method', ''].map((t) => h('th', { text: t })))), tbody)),
        h('div', { class: 'bd' },
          h('button', { class: 'btn', type: 'button', text: 'Add rule', onclick: () => { rules.push({ type: 'host', database: 'all', user: 'all', address: '', method: 'scram-sha-256', options: '' }); draw(); } }),
          h('div', { class: 'muted', style: 'margin-top:8px', text: 'First matching rule wins. On save: backup, check by the server, reload, sign-in test. Any failure puts the old file back.' }),
          h('div', { style: 'margin-top:10px;display:flex;gap:8px' },
            h('button', { class: 'btn primary', type: 'button', text: 'Save rules', onclick: async (e) => {
              const btn = e.currentTarget; btn.disabled = true;
              if (await runChange(() => v1.setAccessRules(server.name, rules, data.based_on), 'Access rules saved and in force.')) again(); else btn.disabled = false;
            } }),
            h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: showRules }))));
    }
    showRules();

    return h('div', {},
      server.conflict ? h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: 'Changes are blocked while this entry is in conflict (see Overview).' })) : null,
      card('Listening', listenBody),
      card(n.rules_kind, rulesBody, `${n.rules.length} ${n.rules.length === 1 ? 'rule' : 'rules'}`));
  } });
}

// -------------------------------------------------------------- databases
export async function drawDatabases({ server, body }) {
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to list its databases.'))); return; }
  body.replaceChildren(loading('databases'));
  await keptView({ host: body, what: 'databases', fetch: (how) => v1.databases(server.name, how), render: ({ databases }) => {
      const hasOwner = databases.some((d) => d.owner); const hasTables = databases.some((d) => 'tables' in d);
      const total = databases.reduce((a, d) => a + d.size, 0);
      return card('Databases', databases.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Name', hasOwner ? 'Owner' : null, 'Encoding', 'Collation', 'Size', hasTables ? 'Tables' : 'Connections'].filter(Boolean).map((t) => h('th', { text: t })))),
        h('tbody', {}, databases.map((d) => h('tr', {}, h('td', { style: 'font-weight:600', text: d.name }), hasOwner ? h('td', { text: d.owner }) : null,
          h('td', { text: d.encoding || '' }), h('td', { class: 'muted', text: d.collation || '' }), h('td', { text: formatValue(d.size, 'bytes') }),
          h('td', { text: String(hasTables ? d.tables : d.connections) })))))) : empty('No databases', 'The server has no user databases.'),
      `${databases.length} ${databases.length === 1 ? 'database' : 'databases'} · ${formatValue(total, 'bytes')}`);
  } });
}

// ------------------------------------------------------------------- tags
// (only people who manage this server may change its tags: tags can decide who may do what)
export async function drawTags({ server, body, store, setServer }) {
  const mayTag = store.can('servers.edit', server);
  const rows = h('div');
  const add = (k = '', v = '') => rows.appendChild(tagLine({ name: k, value: v, disabled: !mayTag, onRemove: (line) => line.remove() }));
  Object.entries(server.custom).forEach(([k, v]) => add(k, v));
  if (mayTag) add();
  const banner = h('div', { class: 'banner bad', hidden: true });
  const save = h('button', { class: 'btn primary', type: 'button', text: 'Apply', onclick: async () => {
    const custom = {};
    rows.querySelectorAll('.kvedit').forEach((line) => { const [k, v] = line.querySelectorAll('input'); if (k.value.trim()) custom[k.value.trim()] = v.value.trim(); });
    save.disabled = true; banner.hidden = true;
    try { const res = await v1.updateServer(server.name, { custom }); setServer(res.server); toast('Tags saved.', 'ok'); }
    catch (err) { banner.replaceChildren(icon('warn'), h('div', { text: err.message })); banner.hidden = false; } finally { save.disabled = false; }
  } });
  body.replaceChildren(banner, h('div', { class: 'form' }, h('section', { class: 'fsec' }, h('h3', { text: 'Tags' }),
    h('p', { text: 'Name and value pairs that describe this server, for example environment = production or owner = payments. Pick a name and value from the lists (names already used on your servers come first) or type your own. A name is letters, digits and underscores; a value is one word. Tags can also decide who may do what (Users and roles).' }),
    rows, mayTag ? h('button', { type: 'button', class: 'btn', text: 'Add tag', onclick: () => add() }) : null),
  mayTag ? h('div', { class: 'actionbar' }, save) : null));
}

// ------------------------------------------------------------ monitoring settings (one server)
// Like a cloud portal's "Diagnostic settings": whether this server's metrics are recorded and how long they are kept.
// Each can follow the fleet's default or be set for this server only. Nothing is installed on the server.
export async function drawMonitoringSettings({ server, body }) {
  // Like a cloud portal's "Diagnostic settings": whether this server's metrics are recorded and how long they are kept.
  // Each follows the default for all servers unless it is set here. Nothing is installed on the server.
  body.replaceChildren(loading('monitoring settings'));
  let d;
  try { d = await v1.monitoringSettings(server.name); } catch (e) { body.replaceChildren(card('', empty('Could not be read', e.message))); return; }
  const DAYS = [1, 3, 7, 14, 30, 60, 90, 180, 365];
  const daysText = (n) => (n === 365 ? '1 year' : n === 180 ? '6 months' : `${n} day${n === 1 ? '' : 's'}`);
  const defRec = d.fleet.enabled ? 'On' : 'Off';
  const can = d.may_change;
  const radio = (group, value, label, hint, checked) => h('label', { class: 'opt' },
    h('input', { type: 'radio', name: group, value, checked, disabled: !can }), h('span', {}, h('strong', { text: label }), hint ? h('span', { class: 'muted', text: ` ${hint}` }) : null));
  const own = d.own.recording || 'fleet';
  const recBox = h('div', { class: 'opts' },
    radio('rec', 'on', 'On', 'every sample of this server is kept', own === 'on'),
    radio('rec', 'off', 'Off', 'the server is still checked; nothing is kept', own === 'off'),
    radio('rec', 'fleet', `Default for all servers (currently ${defRec})`, '', own === 'fleet'));
  const ownLoad = d.own.load_sampling || 'fleet';
  const loadBox = h('div', { class: 'opts' },
    radio('load', 'on', 'On', 'active sessions are read once a second, one connection at a time', ownLoad === 'on'),
    radio('load', 'off', 'Off', 'no database load chart for this server', ownLoad === 'off'),
    radio('load', 'fleet', `Default for all servers (currently ${d.fleet.load_sampling ? 'On' : 'Off'})`, '', ownLoad === 'fleet'));
  const ownDays = d.own.retention_days || 0;
  const keep = h('select', { 'aria-label': 'Keep metrics for', disabled: !can },
    [h('option', { value: 'fleet', text: `Default for all servers (currently ${daysText(d.fleet.retention_days)})`, selected: !ownDays }),
      ...[...new Set([...DAYS, ...(ownDays && !DAYS.includes(ownDays) ? [ownDays] : [])])].sort((a, b) => a - b)
        .map((n) => h('option', { value: n, text: daysText(n), selected: n === ownDays }))]);
  const st = d.stored;
  const perDay = st.samples && st.newest > st.oldest ? st.samples / Math.max(1, (st.newest - st.oldest) / 86400) : null;
  const estimate = () => {
    const days = keep.value === 'fleet' ? d.fleet.retention_days : Number(keep.value);
    return perDay ? `About ${Math.round(perDay * days).toLocaleString()} values for ${daysText(days)} at the current rate.` : '';
  };
  const est = h('div', { class: 'hint', text: estimate() });
  keep.addEventListener('change', () => { est.textContent = estimate(); });
  const save = can ? h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: async () => {
    const rec = body.querySelector('input[name="rec"]:checked').value;
    try {
      await v1.setMonitoringSettings(server.name, { recording: rec, retention_days: keep.value === 'fleet' ? 'fleet' : Number(keep.value),
        load_sampling: body.querySelector('input[name="load"]:checked').value });
      toast('Monitoring settings saved.', 'ok'); drawMonitoringSettings({ server, body });
    } catch (e) { toast(e.message, 'bad', 9000); }
  } }) : null;
  const from = (src) => (src === 'server' ? 'set for this server' : 'default for all servers');
  body.replaceChildren(
    card('Metrics recording', h('div', { class: 'bd' },
      h('div', { class: 'field' }, h('label', { text: 'Record metrics for this server' }), recBox,
        h('div', { class: 'hint', text: 'Recorded metrics give the charts, the metrics explorer, troubleshooting guides and alert time windows their history.' })),
      h('div', { class: 'field' }, h('label', { text: 'Keep metrics for' }), keep, est,
        h('div', { class: 'hint', text: 'Older samples of this server are removed automatically, once an hour.' })),
      h('div', { class: 'field' }, h('label', { text: 'Sample database load (Query performance)' }), loadBox,
        h('div', { class: 'hint', text: 'Reads which sessions are active and what they wait for. Read-only; kept as long as the metrics.' })),
      h('div', { style: 'margin-top:6px;display:flex;gap:10px;align-items:center' }, save,
        can ? null : h('span', { class: 'muted', text: 'Changing these needs the "Manage servers" permission on this server.' })))),
    card('Summary', h('div', { class: 'bd' }, kv([
      ['Recording', `${d.effective.recording ? 'On' : 'Off'} (${from(d.effective.recording_source)})`],
      ['Kept for', `${daysText(d.effective.retention_days)} (${from(d.effective.retention_source)})`],
      ['Sample interval', `Every ${d.fleet.interval} seconds (same for all servers)`],
      ['Database load sampling', `${d.effective.sampling ? `On, every ${d.effective.every} s` : 'Off'} (${from(d.effective.sampling_source)})`],
      ['Health checks', `${d.fleet.health ? 'On' : 'Off'} (same for all servers)`],
      ['Stored now', st.samples ? `${st.samples.toLocaleString()} values, ${new Date(st.oldest * 1000).toLocaleDateString()} to ${new Date(st.newest * 1000).toLocaleString()}` : 'Nothing yet'],
      ['Stored where', 'On the machine that runs the portal. Nothing is installed on the server.'],
    ]), d.may_change_fleet ? h('div', { style: 'margin-top:12px' }, h('button', { class: 'btn', type: 'button', text: 'Change the defaults for all servers',
      onclick: () => settingsDialog(() => drawMonitoringSettings({ server, body })) })) : null)));
}

// ------------------------------------------------------------ server logs (the log files themselves)
// As a cloud portal's "Server logs": the database's own log files on the server, from the last N days (N is kept
// for this server), with their size and kind, each downloadable; and how long the server itself keeps them.
export async function drawServerLogs({ server, body, href }) {
  if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to list its log files.'))); return; }
  const DAYS = [1, 2, 3, 7, 14, 30, 60, 90];
  let days = null; let kind = ''; let data = null;
  const host = h('div');
  const nameFilter = h('input', { type: 'search', placeholder: 'Search for files with names that contain', 'aria-label': 'File name contains', oninput: () => draw() });
  const kindSel = h('select', { 'aria-label': 'Log type', onchange: (e) => { kind = e.target.value; draw(); } });
  const daysSel = h('select', { 'aria-label': 'Show files from the last', onchange: (e) => { days = Number(e.target.value); load(); } });
  const keepBtn = h('button', { class: 'btn', type: 'button', text: 'Save as default for this server', onclick: async () => {
    try { await v1.setServerLogsDays(server.name, days); toast(`This server now lists ${days} day${days === 1 ? '' : 's'} of log files.`, 'ok'); load(); } catch (e) { toast(e.message, 'bad'); }
  } });
  const refresh = h('button', { class: 'btn', type: 'button', text: 'Refresh', onclick: () => load() });
  body.replaceChildren(
    h('div', { class: 'toolbar' }, h('label', { class: 'muted', text: 'Files from the last' }), daysSel, keepBtn, h('span', { style: 'flex:1' }), refresh),
    h('div', { class: 'toolbar' }, nameFilter, kindSel), host);
  const size = (b) => formatValue(b, 'bytes');
  function draw() {
    if (!data) return;
    const q = nameFilter.value.trim().toLowerCase();
    const kinds = [...new Set(data.files.map((f) => f.kind))];
    kindSel.replaceChildren(h('option', { value: '', text: 'All log types' }), ...kinds.map((k) => h('option', { value: k, text: k, selected: k === kind })));
    const list = data.files.filter((f) => (!q || f.name.toLowerCase().includes(q)) && (!kind || f.kind === kind));
    const dl = (f) => `/api/v1/servers/${encodeURIComponent(server.name)}/server-logs/download?folder=${encodeURIComponent(f.folder)}&name=${encodeURIComponent(f.name)}&days=${data.days}`;
    host.replaceChildren(
      card(`Log files (${list.length})`, list.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Name', 'Last update', 'Size', 'Log type', 'Folder', ''].map((t) => h('th', { text: t })))),
        h('tbody', {}, list.map((f) => h('tr', {},
          h('td', { class: 'mono', text: f.name }), h('td', { class: 'nowrap', text: new Date(f.modified * 1000).toLocaleString() }), h('td', { class: 'nowrap', text: size(f.size) }),
          h('td', { text: f.kind }), h('td', { class: 'mono muted', text: f.folder }),
          h('td', {}, h('a', { class: 'linkbtn', href: dl(f), download: f.name, text: 'Download' })))))))
        : empty('No log files in this period', `Nothing was written to the log folders (${data.places.join(', ')}) in the last ${data.days} day${data.days === 1 ? '' : 's'}.`),
      `last ${data.days} day${data.days === 1 ? '' : 's'}`),
      card('How long the server keeps its own logs', h('div', { class: 'bd' },
        h('p', { style: 'margin-top:0' }, h('strong', { text: data.keeps.summary || '' })),
        kv((data.keeps.settings || []).map((x) => [x.name, h('span', { class: 'mono', text: x.value })])),
        h('p', { class: 'muted', style: 'margin-bottom:0' }, 'These are the database\'s own settings: change them under ', h('a', { href: href('parameters'), text: 'Server parameters' }),
          '. The list above only shows files; the portal never deletes them.'))));
  }
  async function load() {
    host.replaceChildren(loading('log files'));
    try { data = await withCredentials(() => v1.serverLogs(server.name, days)); } catch (e) { host.replaceChildren(card('', empty('The log files could not be listed', e.message))); return; }
    days = data.days;
    daysSel.replaceChildren(...[...new Set([...DAYS, data.days])].sort((a, b) => a - b).map((n) => h('option', { value: n, text: `${n} day${n === 1 ? '' : 's'}${n === data.saved_days ? ' (default)' : ''}`, selected: n === data.days })));
    keepBtn.hidden = !data.may_change || data.days === data.saved_days;
    draw();
  }
  await load();
}
