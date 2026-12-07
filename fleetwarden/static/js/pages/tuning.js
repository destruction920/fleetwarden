// Performance tuning: a DBA's review of one server, area by area - what the sessions wait on now, vacuum (InnoDB purge),
// indexes, the settings compared with this machine, the write path, memory and the instrumentation. Each finding
// says what was seen, why it matters and what to change; the charts under it show the same area over time.
// Read-only: nothing on the server is changed.
import { v1 } from '../api.js';
import { h, icon, remember, remembered, toast } from '../ui.js';
import { card, empty } from '../layout.js';
import { formatValue } from '../charts.js';
import { busyLine } from '../busy.js';
import { withCredentials } from '../credentials.js';
import { chartCard } from './serverpages.js';

const LEVEL = { bad: ['bad', 'Act now'], warn: ['warn', 'Should change'], info: ['', 'Worth knowing'], ok: ['ok', 'Fine'] };
const fmtB = (n) => (n == null ? '-' : formatValue(n, 'bytes'));
const fmtN = (n) => (n == null ? '-' : Number(n).toLocaleString());
const fmtS = (s) => {
  if (s == null) return '-';
  s = Number(s);
  return s < 90 ? `${s.toFixed(s < 10 ? 1 : 0)} s` : s < 5400 ? `${Math.round(s / 60)} min` : s < 172800 ? `${(s / 3600).toFixed(1)} h` : `${(s / 86400).toFixed(1)} days`;
};

// the metrics that show each area over time (charts are left out when the engine has no such metric)
const AREA_CHARTS = {
  now: [{ title: 'Sessions by state', keys: ['active_connections', 'sessions_idle', 'sessions_idle_in_transaction', 'sessions_waiting_lock'], labels: ['Active', 'Idle', 'Idle in transaction', 'Waiting for a lock'] },
    { title: 'Oldest open transaction', keys: ['longest_transaction_seconds'] }, { title: 'Connections, percent of the limit', keys: ['connections_percent'] }],
  vacuum: [{ title: 'Dead and live rows', keys: ['dead_tuples', 'live_tuples'], labels: ['Dead', 'Live'] }, { title: 'Wraparound used', keys: ['xid_wraparound_percent'] },
    { title: 'Undo history not yet purged', keys: ['history_list_length'] }, { title: 'Autovacuum workers busy', keys: ['autovacuum_workers'] }],
  indexes: [{ title: 'Rows read', keys: ['rows_returned_per_sec', 'rows_fetched_per_sec'], labels: ['Returned (scanned)', 'Fetched (by index)'] },
    { title: 'Statements', keys: ['selects_per_sec', 'inserts_per_sec', 'updates_per_sec', 'deletes_per_sec'], labels: ['SELECT', 'INSERT', 'UPDATE', 'DELETE'] }],
  config: [{ title: 'CPU', keys: ['cpu_percent', 'cpu_iowait_percent'], labels: ['Busy', 'Waiting for I/O'] }, { title: 'Memory percent', keys: ['memory_percent'] }],
  writes: [{ title: 'Transaction log written', keys: ['wal_bytes_per_sec'] }, { title: 'Checkpoints forced by WAL volume', keys: ['checkpoints_requested_percent'] },
    { title: 'Dirty pages in the buffer pool', keys: ['dirty_pages_percent'] }, { title: 'Waits for log buffer space', keys: ['log_waits'] }],
  memory: [{ title: 'Cache hit percent', keys: ['cache_hit_percent'] }, { title: 'Temporary data written', keys: ['temp_bytes_per_sec'] },
    { title: 'Temporary tables', keys: ['tmp_tables', 'tmp_disk_tables'], labels: ['In memory', 'On disk'] }, { title: 'Swap percent', keys: ['swap_percent'] }],
  tools: [],
};

// horizontal bars: [{label, value, text, level}] - one scale (the largest value, or a fixed max such as 100%)
function bars(rows, { max = null, empty: none = 'Nothing to show.' } = {}) {
  if (!rows.length) return h('div', { class: 'muted small', text: none });
  const top = max || Math.max(...rows.map((r) => r.value), 1);
  return h('div', { class: 'tn-bars' }, rows.map((r) => h('div', { class: 'tn-bar' },
    h('div', { class: 'l', title: r.label, text: r.label }),
    h('div', { class: 'track' }, h('div', { class: `fill ${r.level || ''}`, style: `width:${Math.max(0.5, Math.min(100, (100 * r.value) / top))}%` })),
    h('div', { class: 'v', text: r.text }))));
}

const block = (title, sub, ...kids) => h('div', { class: 'tn-block' }, h('div', { class: 'tn-bh' }, h('b', { text: title }), sub ? h('span', { class: 'muted small', text: sub }) : null), ...kids);
const mini = (items) => h('div', { class: 'tn-mini' }, items.filter(Boolean).map(([l, v, lvl]) => h('div', { class: `m ${lvl || ''}` }, h('div', { class: 'v', text: v }), h('div', { class: 'l', text: l }))));

function visuals(area, res) {
  const d = res.data; const pg = res.engine === 'postgresql';
  const out = [];
  if (area === 'now') {
    const p = d.pool || {};
    out.push(mini([['Sessions', fmtN(p.total)], ['Active', fmtN(p.active)], pg ? ['Idle in transaction', fmtN(p.idle_in_txn), p.idle_in_txn ? 'warn' : ''] : null,
      ['Waiting for a lock', fmtN(p.waiting_locks), p.waiting_locks ? 'warn' : ''], pg ? ['Blocked', fmtN(p.blocked), p.blocked ? 'bad' : ''] : null,
      ['Oldest transaction', fmtS(p.oldest_xact), p.oldest_xact > 1800 ? 'bad' : p.oldest_xact > 300 ? 'warn' : ''],
      ['Idle in transaction for', fmtS(p.oldest_idle_txn), p.oldest_idle_txn > 300 ? 'bad' : p.oldest_idle_txn > 60 ? 'warn' : ''],
      !pg && p.max ? ['Peak of the limit', `${fmtN(p.peak)} of ${fmtN(p.max)}`, p.peak / p.max > 0.9 ? 'bad' : p.peak / p.max > 0.7 ? 'warn' : ''] : null]));
    const w = (d.waits || []).map((x) => ({ label: pg ? `${x.state || 'unknown'}${x.wtype ? ` · ${x.wtype}: ${x.wevent}` : ''}` : `${x.wtype}${x.wevent ? ` · ${x.wevent}` : ''}`,
      value: Number(x.n) || 0, text: `${x.n}${x.longest ? ` · longest ${fmtS(x.longest)}` : ''}`,
      level: /Lock/i.test(x.wtype) || /lock/i.test(x.wevent) ? 'bad' : /idle in transaction/.test(x.state) ? 'warn' : '' })).slice(0, 12);
    out.push(block('What the sessions are doing', pg ? 'state · wait event type: wait event' : 'command · state', bars(w, { empty: 'No client sessions.' })));
    if (pg && (d.xmin_holders || []).length) {
      out.push(block('Sessions holding back cleanup', 'the oldest snapshots: dead rows newer than these cannot be removed',
        h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, h('thead', {}, h('tr', {}, ['PID', 'User', 'State', 'Snapshot age (transactions)', 'Open for', 'Query'].map((t) => h('th', { text: t })))),
          h('tbody', {}, d.xmin_holders.map((x) => h('tr', {}, h('td', { class: 'mono', text: x.pid }), h('td', { text: x.usr }), h('td', { text: x.state }),
            h('td', { class: 'mono', text: fmtN(x.xmin_age) }), h('td', { text: fmtS(x.secs) }), h('td', { class: 'mono small', style: 'white-space:normal;max-width:420px', text: x.q }))))))));
    }
  } else if (area === 'vacuum') {
    if (pg) {
      out.push(block('Dead rows per table', 'percent of the table\'s rows that are dead (cleanup has not run yet)',
        bars((d.dead_tables || []).slice(0, 12).map((x) => ({ label: `${x.db}.${x.table}`, value: x.dead_percent, text: `${x.dead_percent}% · ${fmtN(x.dead)} dead`,
          level: x.dead_percent > 20 ? 'bad' : x.dead_percent > 10 ? 'warn' : '' })), { max: 100, empty: 'No table has dead rows.' })));
      out.push(block('Transaction ID wraparound', 'percent used per database; at 100% the server stops accepting writes',
        bars((d.databases || []).map((x) => ({ label: x.name, value: x.wraparound_percent, text: `${x.wraparound_percent}% · age ${fmtN(x.xid_age)}`,
          level: x.wraparound_percent > 69.8 ? 'bad' : x.wraparound_percent > 46.6 ? 'warn' : '' })), { max: 100 })));
      if ((d.slots || []).length) {
        out.push(block('Replication slots', 'an inactive slot keeps transaction log and holds back cleanup',
          h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, h('thead', {}, h('tr', {}, ['Slot', 'Kind', 'Active', 'Log kept', 'Snapshot age'].map((t) => h('th', { text: t })))),
            h('tbody', {}, d.slots.map((x) => h('tr', {}, h('td', { text: x.name }), h('td', { text: x.kind }), h('td', {}, h('span', { class: `chip ${x.active ? 'ok' : 'bad'}`, text: x.active ? 'yes' : 'no' })),
              h('td', { text: fmtB(x.retained) }), h('td', { class: 'mono', text: fmtN(x.xmin_age || x.catalog_age) }))))))));
      }
    } else {
      out.push(mini([['Undo history not purged', fmtN(d.history_list_length), d.history_list_length > 1000000 ? 'bad' : d.history_list_length > 100000 ? 'warn' : ''],
        ['Oldest transaction', fmtS((d.pool || {}).oldest_xact)]]));
      const frag = (d.tables || []).filter((x) => x.free > 0).sort((a, b) => b.free - a.free).slice(0, 10);
      out.push(block('Free space inside tables', 'space freed by deletes that the table keeps (OPTIMIZE TABLE returns it)',
        bars(frag.map((x) => { const pct = (100 * x.free) / Math.max(1, x.data + x.index + x.free); return { label: x.table, value: pct, text: `${fmtB(x.free)} · ${pct.toFixed(0)}%`, level: pct > 20 && x.free > 104857600 ? 'warn' : '' }; }),
          { max: 100, empty: 'No table keeps free space.' })));
    }
  } else if (area === 'indexes') {
    const sc = d.scan_tables || [];
    out.push(block('Tables read by full scans', pg ? 'rows read per full scan (high = a missing index or a query that reads everything)' : 'rows read without an index since the server started',
      bars(sc.slice(0, 12).map((x) => (pg ? { label: `${x.db}.${x.table}`, value: x.rows_per_scan, text: `${fmtN(x.rows_per_scan)} rows/scan · ${fmtN(x.seq_scans)} scans` }
        : { label: x.table, value: x.reads, text: fmtN(x.reads) })), { empty: pg ? 'No table was read by a full scan.' : (d.performance_schema ? 'No table was read without an index.' : 'performance_schema is off, so this is not known.') })));
    if (!pg && (d.tables || []).length) {
      out.push(block('Largest tables', 'data and indexes', bars(d.tables.slice(0, 10).map((x) => ({ label: x.table, value: x.data + x.index, text: `${fmtB(x.data)} + ${fmtB(x.index)} index` })))));
    }
  } else if (area === 'config') {
    const rows = d.settings || [];
    out.push(block('Settings compared with this machine', `${rows.filter((r) => !r.ok).length} to review of ${rows.length}`,
      h('div', { class: 'tablewrap' }, h('table', { class: 'grid tn-cfg' }, h('thead', {}, h('tr', {}, ['', 'Setting', 'Now', 'Starting point', 'Why'].map((t) => h('th', { text: t })))),
        h('tbody', {}, rows.map((r) => h('tr', { class: r.ok ? '' : 'review' },
          h('td', {}, h('span', { class: `chip ${r.ok ? 'ok' : 'warn'}`, text: r.ok ? 'OK' : 'Review' })),
          h('td', {}, paramLink(r.name)), h('td', { class: 'mono', text: String(r.current ?? '-') }), h('td', { class: 'mono', style: 'white-space:normal', text: String(r.recommended ?? '') }),
          h('td', { class: 'small', style: 'white-space:normal;min-width:260px', text: r.why || '' }))))))));
  } else if (area === 'writes') {
    const w = d.writes || {};
    out.push(pg ? mini([['Checkpoints on schedule', fmtN(w.checkpoints_timed)], ['Checkpoints forced', fmtN(w.checkpoints_requested), w.requested_percent > 30 ? 'bad' : w.requested_percent > 10 ? 'warn' : ''],
      ['Forced share', `${w.requested_percent ?? '-'}%`, w.requested_percent > 30 ? 'bad' : w.requested_percent > 10 ? 'warn' : ''],
      ['Average checkpoint write', w.avg_write_seconds == null ? '-' : `${w.avg_write_seconds} s`], ['Average sync', w.avg_sync_seconds == null ? '-' : `${w.avg_sync_seconds} s`],
      ['Buffers by checkpoints', fmtN(w.buffers_checkpoint)], ['Buffers by background writer', fmtN(w.buffers_clean)], ['Buffers by sessions', fmtN(w.buffers_backend), w.buffers_backend > (w.buffers_checkpoint || 0) ? 'warn' : '']])
      : mini([['Redo written per hour', fmtB(w.redo_per_hour)], ['Redo capacity', fmtB(w.redo_capacity), w.redo_capacity && w.redo_per_hour > w.redo_capacity ? 'warn' : ''],
        ['Dirty pages', `${w.dirty_percent ?? '-'}%`, w.dirty_percent > 75 ? 'warn' : ''], ['Log buffer waits', fmtN(w.log_waits), w.log_waits ? 'warn' : ''],
        ['Waits for free pages', fmtN(w.wait_free), w.wait_free ? 'warn' : ''], ['Binary log', w.binlog ? 'on' : 'off'], ['Flush at commit', String(w.flush_log_at_trx_commit ?? '-')]]));
  } else if (area === 'memory') {
    out.push(block('Cache hit percent', pg ? 'per database, since statistics were last reset (99% or more is normal for OLTP)' : 'InnoDB buffer pool',
      bars((d.cache || []).filter((x) => x.hit_percent != null).map((x) => ({ label: x.database, value: x.hit_percent, text: `${x.hit_percent}%`,
        level: x.hit_percent < 90 ? 'bad' : x.hit_percent < 99 ? 'warn' : 'ok' })), { max: 100, empty: 'No reads counted yet.' })));
    if (pg) {
      const tmp = (d.cache || []).filter((x) => x.temp_bytes > 0).sort((a, b) => b.temp_bytes - a.temp_bytes);
      out.push(block('Temporary files written', 'sorts and hashes that did not fit in work_mem', bars(tmp.map((x) => ({ label: x.database, value: x.temp_bytes, text: `${fmtB(x.temp_bytes)} in ${fmtN(x.temp_files)} files` })),
        { empty: 'No temporary files.' })));
    } else if (d.tmp) {
      const pct = d.tmp.all ? (100 * d.tmp.disk) / d.tmp.all : 0;
      out.push(mini([['Temporary tables', fmtN(d.tmp.all)], ['Of them on disk', `${fmtN(d.tmp.disk)} (${pct.toFixed(0)}%)`, pct > 25 ? 'warn' : '']]));
    }
  } else if (area === 'tools' && pg) {
    out.push(block('Extensions', 'created in the databases read', h('div', { class: 'tn-chips' }, (d.extensions || []).length
      ? d.extensions.map((x) => h('span', { class: 'chip', text: x })) : h('span', { class: 'muted small', text: 'None.' }))));
  }
  return out;
}

let serverName = '';
function paramLink(name) {
  return h('a', { href: `#/servers/${encodeURIComponent(serverName)}/parameters`, class: 'mono', title: 'Open in Server parameters',
    onclick: () => { try { sessionStorage.setItem('fleetwarden.paramFind', name); } catch (e) { /* only a convenience */ } }, text: name });
}

function finding(f) {
  const [cls, word] = LEVEL[f.level];
  const objs = f.objects || [];
  const more = objs.length > 12;
  const objBox = objs.length ? h('div', { class: 'tn-chips' }, objs.slice(0, 12).map((o) => h('span', { class: 'chip mono', text: o })),
    more ? h('button', { type: 'button', class: 'linkbtn small', text: `and ${objs.length - 12} more`, onclick: (e) => { e.currentTarget.parentNode.replaceChildren(...objs.map((o) => h('span', { class: 'chip mono', text: o }))); } }) : null) : null;
  return h('div', { class: `tn-f ${f.level}` },
    h('span', { class: `chip ${cls}`, text: word }),
    h('div', { class: 'grow' }, h('div', { class: 'tn-ft', text: f.title }),
      f.detail ? h('div', { class: 'small', text: f.detail }) : null,
      f.fix ? h('div', { class: 'tn-fix small' }, h('b', { text: 'What to do: ' }), f.fix) : null,
      objBox,
      f.sql ? h('details', { class: 'tn-sql' }, h('summary', { class: 'small', text: 'SQL' }), h('pre', { class: 'mono small', text: f.sql }),
        h('button', { class: 'linkbtn small', type: 'button', text: 'Copy', onclick: async () => { try { await navigator.clipboard.writeText(f.sql); toast('Copied.', 'ok', 1500); } catch (e) { toast('Select the text and press Ctrl+C.', 'info'); } } })) : null,
      f.param ? h('div', { class: 'small' }, 'Setting: ', paramLink(f.param)) : null));
}

export async function drawTuning({ server, body }) {
  serverName = server.name;
  let area = remembered('fleetwarden.tuningArea', 'all');
  let res = null; let metrics = null;
  const head = h('div', { class: 'toolbar' });
  const host = h('div');
  body.replaceChildren(head, host);

  async function read() {
    host.replaceChildren(busyLine('Reviewing the server: sessions, tables, indexes and settings', { cls: 'busy pad' }));
    head.replaceChildren();
    try {
      [res, metrics] = await Promise.all([withCredentials(() => v1.tuning(server.name)), v1.metrics(server.name, '24h').catch(() => null)]);
    } catch (e) {
      host.replaceChildren(card('', empty(e.status === 503 ? 'The server cannot be reached' : 'The review could not be done', e.message,
        h('button', { class: 'btn', type: 'button', text: 'Try again', onclick: read }))));
      return;
    }
    draw();
  }

  function draw() {
    const m = res.machine || {};
    const total = res.findings.filter((f) => f.level === 'bad' || f.level === 'warn').length;
    head.replaceChildren(
      h('div', { class: 'tn-mach muted' }, icon('server', 14),
        h('span', { text: [m.memory ? `${formatValue(m.memory, 'bytes')} memory` : 'memory unknown', m.cores ? `${m.cores} cores` : null,
          m.ssd === true ? 'SSD' : m.ssd === false ? 'spinning disks' : null].filter(Boolean).join(' · ') }),
        h('span', { text: `· read ${new Date(res.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` })),
      h('span', { style: 'flex:1' }),
      h('span', { class: `chip ${total ? 'warn' : 'ok'}`, text: total ? `${total} thing${total === 1 ? '' : 's'} to change` : 'Nothing to change' }),
      h('button', { class: 'btn', type: 'button', text: 'Read again', onclick: read }));
    const tiles = h('div', { class: 'tn-areas', role: 'tablist', 'aria-label': 'Areas' },
      h('button', { type: 'button', role: 'tab', 'aria-selected': String(area === 'all'), class: `tn-area${area === 'all' ? ' on' : ''}`, onclick: () => pick('all') },
        h('div', { class: 'tn-at' }, h('b', { text: 'Everything' })), h('div', { class: 'muted small', text: 'All findings, most urgent first.' }),
        counts({ bad: res.findings.filter((f) => f.level === 'bad').length, warn: res.findings.filter((f) => f.level === 'warn').length, info: res.findings.filter((f) => f.level === 'info').length })),
      res.areas.map((a) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(area === a.id), class: `tn-area ${a.level}${area === a.id ? ' on' : ''}`, onclick: () => pick(a.id) },
        h('div', { class: 'tn-at' }, h('span', { class: `dot ${a.level === 'ok' ? 'ready' : a.level === 'info' ? 'off' : a.level}` }), h('b', { text: a.title })),
        h('div', { class: 'muted small', text: a.summary }), counts(a.counts))));
    const shown = res.areas.filter((a) => area === 'all' || a.id === area);
    host.replaceChildren(...[tiles, ...shown.map((a) => {
      const fs = res.findings.filter((f) => f.area === a.id && (area !== 'all' || f.level !== 'ok'));
      const charts = metrics && area !== 'all' ? (AREA_CHARTS[a.id] || []).map((c) => (c.keys.some((k) => (metrics.series[k] || []).length) ? chartCard(c, metrics, true) : null)).filter(Boolean) : [];
      if (area === 'all' && !fs.length) return null;
      return h('section', { class: 'card tn-sec' },
        h('div', { class: 'hd' }, h('span', { class: `dot ${a.level === 'ok' ? 'ready' : a.level === 'info' ? 'off' : a.level}` }), a.title,
          area === 'all' ? h('button', { class: 'linkbtn', type: 'button', style: 'margin-left:auto;font-weight:400', text: 'Open this area', onclick: () => pick(a.id) }) : null),
        h('div', { class: 'bd' },
          fs.length ? h('div', { class: 'tn-fs' }, fs.map(finding)) : null,
          area !== 'all' ? visuals(a.id, res) : null,
          charts.length ? block('Over the last 24 hours', 'from the metrics the portal records', h('div', { class: 'charts small' }, charts)) : null));
    }).filter(Boolean),
    area === 'all' && !res.findings.some((f) => f.level !== 'ok') ? card('', empty('Nothing to change', 'Every area looks fine. Open an area to see its details.')) : null,
    h('p', { class: 'muted small', text: 'Starting points, not rules: the right values depend on the workload. Change one thing at a time and watch the charts. The review only reads; it changes nothing.' })].filter(Boolean));
  }
  const pick = (a) => { area = a; remember('fleetwarden.tuningArea', a); draw(); };
  const counts = (c) => h('div', { class: 'tn-counts' }, c.bad ? h('span', { class: 'chip bad', text: `${c.bad} act now` }) : null,
    c.warn ? h('span', { class: 'chip warn', text: `${c.warn} should change` }) : null, c.info ? h('span', { class: 'chip', text: `${c.info} to know` }) : null,
    !c.bad && !c.warn && !c.info ? h('span', { class: 'chip ok', text: 'Fine' }) : null);

  await read();
}
