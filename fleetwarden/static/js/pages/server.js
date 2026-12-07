// A single server: Azure-style resource page with a section menu.
import { v1 } from '../api.js';
import { buildServerForm } from '../serverform.js';
import { confirmDialog, dialog, h, icon, relTime, remember, remembered, segPicker, statusBadge, statusLabel, toast } from '../ui.js';
import { askPassword, withCredentials } from '../credentials.js';
import { runProbe } from '../probe.js';
import { activityLine, activityText, card, cmd, diagnosisBlock, divider, empty, kv, pageHeader } from '../layout.js';
import { drawConnect, drawDatabases, drawLogs, drawMetrics, drawNetworking, drawTags, keptView, overviewCharts, drawMonitoringSettings, drawServerLogs } from './serverpages.js';
import { describe, showDetails, track } from '../notifications.js';
import { busyLine } from '../busy.js';
import { drawBackups } from './backups.js';
import { openUpgradePane, upgradeHint } from './upgrade.js';
import { drawServerAlerts } from './alerts.js';
import { drawQueryPerformance } from './queryperf.js';
import { drawTroubleshooting } from './troubleshoot.js';
import { drawTuning } from './tuning.js';
import { drawServerSql } from './sqlreader.js';

// The left menu, grouped by what each part is for (in the order people know from cloud portals):
// the database itself, how it is reached, protection, monitoring, and last how the portal treats this server.
const MENU = [
  ['', [['overview', 'Overview', 'server'], ['activity', 'Activity log', 'list'], ['tags', 'Tags', 'tag'], ['diagnose', 'Diagnose and solve problems', 'wrench']]],
  ['Database', [['databases', 'Databases', 'db'], ['sql', 'SQL reader', 'list'], ['parameters', 'Server parameters', 'pulse']]],
  ['Access', [['connect', 'Connect', 'plug'], ['networking', 'Networking', 'globe']]],
  ['Data protection', [['backups', 'Backups', 'disk']]],
  ['Monitoring', [['metrics', 'Metrics', 'chart'], ['alerts', 'Alerts', 'bell'], ['queries', 'Query performance', 'pulse'], ['tuning', 'Performance tuning', 'gauge'], ['troubleshoot', 'Troubleshooting guides', 'wrench'], ['logs', 'Logs', 'file'], ['serverlogs', 'Server logs', 'disk']]],
  ['Settings', [['properties', 'Properties', 'settings'], ['monitoring', 'Monitoring settings', 'chart'], ['operations', 'Fleet operations', 'power']]],
];

export async function renderServer({ params, navigate, store }) {
  const [name, first = 'overview'] = params;
  let section = first;
  let server;
  try { server = (await v1.server(name)).server; } catch (err) {
    return h('div', { class: 'page' }, pageHeader({ trail: [['Home', '#/home'], ['Servers', '#/servers'], [name]], title: name, ic: 'server' }),
      card('', empty('Server not found', err.message, h('a', { class: 'btn', href: '#/servers', text: 'Back to servers' }))));
  }
  // Each section draws into its own box, kept while this page is open: going back to a section shows it at once, and
  // the answer of a section that was left lands in that section's box, never in the one shown now.
  const host = h('div');
  const views = new Map();                      // section -> {el, at}
  let root = null;
  const pageAlive = { get isConnected() { return !!root && root.isConnected; } };
  const viewFor = (sec) => {
    if (!views.has(sec)) { const el = h('div'); el.keptBy = pageAlive; views.set(sec, { el, at: Date.now() }); }
    return views.get(sec).el;
  };
  const href = (s) => `#/servers/${encodeURIComponent(server.name)}/${s}`;

  const may = (perm) => store.can(perm, server);
  const NEEDS = { properties: 'servers.edit', logs: 'logs.read', serverlogs: 'logs.read', queries: 'queries.read' };   // sections shown only with this permission
  const menu = h('nav', { class: 'rmenu', 'aria-label': 'Server sections' }, MENU.map(([grp, all]) => [grp, all.filter(([key]) => !NEEDS[key] || may(NEEDS[key]))]).map(([grp, items]) => [
    grp ? h('div', { class: 'grp', text: grp }) : null,
    items.map(([key, label, ic]) => h('a', { href: href(key), class: key === section ? 'on' : '' }, icon(ic, 16), label)),
  ]));

  const reload = async () => { server = (await v1.server(server.name)).server; await store.refreshServers(); navigate(href(section), true); };

  // One "Refresh": asks the server again (can it be reached, does the database answer - in the background) and reads
  // the open section again. The button says "Refreshing..." until the check is in; the status updates by itself (the
  // watch below picks it up). Opening a server whose last check is old starts a check unasked.
  let announce = false;
  const refreshBtn = cmd('Refresh', 'refresh', () => refreshAll(), {
    title: 'Check the server again (reachable, database answering) and read this page again' });
  refreshBtn.classList.add('refresh-cmd');
  const showChecking = () => {
    const busy = !!server.checking;
    refreshBtn.disabled = busy;
    refreshBtn.replaceChildren(icon('refresh'), busy ? 'Refreshing...' : 'Refresh');
    refreshBtn.classList.toggle('busy', busy);
  };
  async function refreshAll() {
    if (server.enabled) await startCheck(true);
    try { server = (await v1.server(server.name)).server; await store.refreshServers(); } catch (e) { toast(e.message, 'bad'); return; }
    showChecking(); syncPower(); drawPending();
    show(section, true);
    if (!server.enabled) toast('Read again. The server is excluded from fleet operations, so it is not checked.', 'ok');
  }
  async function startCheck(byHand) {
    try {
      server = (await v1.healthCheck(server.name, true)).server;
      announce = announce || byHand; showChecking();
      clearTimeout(watch); watch = setTimeout(tick, 1500);
    } catch (err) { if (byHand) toast(err.message, 'bad'); }
  }
  // Like a cloud VM: a running database offers Stop and Restart, a stopped one offers Start; the others are greyed out.
  const power = {
    start: cmd('Start database', 'power', () => runAction('start'), { kind: 'primary' }),
    stop: cmd('Stop database', 'x', () => runAction('stop'), { kind: 'danger' }),
    restart: cmd('Restart database', 'refresh', () => runAction('restart')),
    reload: cmd('Reload config', 'refresh', () => runAction('reload')),
  };
  const TIPS = {
    start: 'Starts the database service. The server (VM) itself is not touched.',
    stop: 'Stops the database service. The server (VM) keeps running.',
    restart: 'Restarts the database service only. The server (VM) is not rebooted.',
    reload: 'The database re-reads its configuration, without a restart and without disconnecting anyone',
  };
  function syncPower() {
    const db = (server.health || {}).database;
    const running = db === 'up'; const notRunning = db === 'stopped' || db === 'down';
    const off = { start: running, stop: notRunning, restart: notRunning, reload: notRunning };
    Object.entries(power).forEach(([k, btn]) => {
      // in conflict (another cluster holds the port, or the saved version is not the one running): nothing changes
      // the server until it is resolved, so the wrong cluster can never be started, stopped or restarted
      btn.disabled = !!server.conflict || !!off[k];
      btn.title = server.conflict ? 'Blocked until the conflict shown on Overview is resolved.'
        : off[k] ? (running ? 'The database is already running.' : 'The database is not running. Start it first.') : TIPS[k];
    });
    if (upgradeBtn) {
      upgradeBtn.disabled = !!server.conflict;
      upgradeBtn.title = server.conflict ? 'Blocked until the conflict shown on Overview is resolved.' : 'Update to a newer build or upgrade to a newer major version';
    }
  }
  const upgradeBtn = cmd('Upgrade', 'up', () => openUpgrade(), { title: 'Update to a newer build or upgrade to a newer major version' });
  syncPower();
  queueMicrotask(() => drawPending());
  const actions = () => h('div', { class: 'cmdbar' },
    refreshBtn,
    server.enabled && server.capabilities && server.capabilities.control && !['docker', 'podman', 'kubernetes'].includes(server.connection)   // a container is started and stopped with its own tools
      && (may('db.control') || may('params.change')) ? [divider(),
      may('db.control') ? [power.start, power.stop, power.restart] : null, power.reload] : null,
    server.enabled && may('upgrade.run') && !['docker', 'podman', 'kubernetes'].includes(server.connection)
      ? [divider(), upgradeBtn] : null,
    may('servers.delete') ? [divider(),
      cmd('Delete', 'trash', async () => {
        if (!(await confirmDialog({ title: `Delete ${server.name}?`, message: 'The server is removed from the portal. The database itself is not touched.', confirmLabel: 'Delete', danger: true }))) return;
        try { await v1.deleteServer(server.name); await store.refreshServers(); toast('Server deleted.', 'ok'); navigate('#/servers'); } catch (e) { toast(e.message, 'bad'); }
      }, { kind: 'danger' })] : null);


  const openUpgrade = () => openUpgradePane({ server, store, onDone: () => reload().catch(() => {}) });

  // ------------------------------------------------------------ operations
  const opHost = h('div');
  // Saved changes that are not in effect yet: a yellow strip on every page of this server until they are.
  const pendHost = h('div');
  function drawPending() {
    const pend = server.pending;
    if (!pend || !pend.changed_params || !pend.changed_params.length) { pendHost.replaceChildren(); return; }
    const params = pend.params || {};
    const restart = pend.pending === 'restart';
    const names = restart ? pend.restart_required_params : pend.changed_params;
    const one = (n) => {
      const p = params[n] || {};
      if (p.outside) return `${n} (changed outside the portal)`;
      return p.old != null && p.new != null ? `${n} ${p.old} \u2192 ${p.new}` : p.new != null ? `${n} \u2192 ${p.new}` : n;
    };
    const list = names.slice(0, 4).map(one).join(', ') + (names.length > 4 ? ` and ${names.length - 4} more` : '');
    const canApply = restart ? may('db.control') : (may('db.control') || may('params.change'));
    const show = () => dialog({
      wide: true,
      title: restart ? 'Changes waiting for a restart' : 'Changes waiting for a reload',
      body: h('div', {}, h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Parameter', 'Old', 'New', 'Needs', 'Saved'].map((t) => h('th', { text: t })))),
        h('tbody', {}, pend.changed_params.map((n) => {
          const p = params[n] || {};
          return h('tr', {}, h('td', { class: 'mono', text: n }), h('td', { class: 'mono muted', text: p.old != null ? p.old : '' }),
            h('td', { class: 'mono', style: 'font-weight:600;overflow-wrap:anywhere', text: p.new != null ? p.new : '' }),
            h('td', { text: p.needs === 'restart' ? 'Restart' : 'Reload' }),
            h('td', { class: 'muted', text: p.outside ? 'outside the portal' : p.at ? `${relTime(p.at)}${p.by ? ' by ' + p.by : ''}` : '' }));
        })))),
        h('p', { class: 'muted', style: 'margin-bottom:0', text: (restart ? 'They are in the configuration files. The database uses them after its next restart.' : 'They are in the configuration file. A reload applies them; nobody is disconnected.')
          + (pend.changed_params.some((n) => (params[n] || {}).outside) ? ' "Outside the portal": PostgreSQL reports it as waiting, but it was not changed here (edited in a file or with ALTER SYSTEM).' : '') })),
      actions: (close) => [h('button', { class: 'btn', text: 'Close', onclick: close }),
        canApply ? h('button', { class: 'btn primary', text: restart ? 'Restart database' : 'Reload config', onclick: () => { close(); runAction(restart ? 'restart' : 'reload'); } }) : null].filter(Boolean),
    });
    pendHost.replaceChildren(h('div', { class: 'pendstrip', role: 'status' }, icon('warn', 15),
      h('span', { class: 'grow' }, h('strong', { text: restart ? 'Restart required: ' : 'Reload required: ' }),
        `${names.length === 1 ? '1 saved change waits' : `${names.length} saved changes wait`} (${list}).`),
      h('button', { class: 'linkbtn', type: 'button', text: 'Show changes', onclick: show }),
      canApply ? h('button', { class: 'linkbtn', type: 'button', text: restart ? 'Restart now' : 'Reload now', onclick: () => runAction(restart ? 'restart' : 'reload') }) : null));
  }
  const LABEL = { start: 'Start database', stop: 'Stop database', restart: 'Restart database', reload: 'Reload configuration', set_params: 'Save parameters' };
  const CONFIRM = {
    stop: 'Only the database service is stopped; the server (VM) keeps running. Every client is disconnected and applications that use this database stop working until it is started again.',
    restart: 'Only the database service is restarted; the server (VM) is not rebooted. Every client is briefly disconnected.',
  };
  let pollTimer = null;

  // Only what is useful here: a slim line while it runs, nothing when it worked (a notification says so), and the
  // reason with what to do when it failed. The full output is in Notifications (Details).
  function opCard(op) {
    const { title, text } = describe(op);
    const details = h('button', { class: 'linkbtn', type: 'button', text: 'Details', onclick: () => showDetails(op.id) });
    if (op.status === 'running') {
      return h('div', { class: 'banner info opline' }, h('span', { class: 'spin' }), h('div', { style: 'flex:1' }, h('strong', { text: `${title}... ` }), 'You can leave this page; Notifications shows when it is done.'), details);
    }
    if (op.status === 'success') return null;
    return h('div', {}, h('div', { class: 'banner bad opline' }, icon('warn'), h('div', { style: 'flex:1' }, h('strong', { text: `${title}. ` }), op.error || text), details,
      h('button', { class: 'iconbtn', type: 'button', title: 'Close', 'aria-label': 'Close', onclick: () => opHost.replaceChildren() }, icon('x', 14))),
    op.diagnosis ? diagnosisBlock(op.diagnosis) : null);
  }

  async function follow(id) {
    clearInterval(pollTimer);
    const tick = async () => {
      try {
        const { operation } = await v1.operation(id);
        opHost.replaceChildren(...[opCard(operation)].filter(Boolean));
        if (operation.status !== 'running') {
          clearInterval(pollTimer);                          // the notification announces the outcome
          server = (await v1.server(server.name)).server; await store.refreshServers(); syncPower(); drawPending();
          if (section === 'overview') drawOverview();
          else if (section === 'parameters') drawParameters();
        }
      } catch (e) { clearInterval(pollTimer); toast(e.message, 'bad'); }
    };
    pollTimer = setInterval(tick, 1000); tick();
  }

  async function runAction(action) {
    if (CONFIRM[action] && !(await confirmDialog({ title: `${LABEL[action]} ${server.name}?`, message: CONFIRM[action], confirmLabel: LABEL[action], danger: true }))) return;
    try {
      const { operation } = await withCredentials(() => v1.action(server.name, action));
      track(operation);
      opHost.replaceChildren(...[opCard(operation)].filter(Boolean));
      follow(operation.id);
    } catch (e) { if (e.status !== 423) toast(e.message, 'bad'); }
  }

  if (server.enabled && !['databases', 'parameters', 'networking'].includes(section)) v1.warmViews(server.name).catch(() => {});
  v1.currentOperation().then(({ operation }) => { if (operation && operation.servers.includes(server.name)) follow(operation.id); }).catch(() => {});


  // ------------------------------------------------------ connection test
  const STATUS_ICON = { ok: ['check', 'var(--ok)'], fail: ['x', 'var(--bad)'], skipped: ['chevron', 'var(--muted)'] };
  async function runConnectionTest(e, into = opHost) {
    const opHost = into;   // eslint-disable-line no-shadow
    const btn = e.currentTarget; btn.disabled = true;
    opHost.replaceChildren(card('Testing the connection...', h('div', { class: 'muted', style: 'padding:16px', text: 'Checking each step. This can take up to a minute when a server does not answer.' })));
    try {
      const { result, server: fresh } = await withCredentials(() => v1.testConnection(server.name));
      server = fresh; await store.refreshServers();
      opHost.replaceChildren(card(result.ok ? 'Connection test passed' : 'Connection test failed',
        h('div', {},
          h('div', { class: 'list' }, result.stages.map((st) => h('div', { class: 'li', style: 'align-items:flex-start' },
            h('span', { style: `color:${STATUS_ICON[st.status][1]};margin-top:2px` }, icon(STATUS_ICON[st.status][0], 18)),
            h('div', { class: 'grow', style: 'white-space:normal' }, h('strong', { text: st.label }),
              h('div', { class: 'muted', text: st.status === 'skipped' ? 'Skipped because an earlier step failed.' : st.description }),
              st.status === 'fail' ? h('div', { style: 'margin-top:8px' }, diagnosisBlock(st.diagnosis, st.detail || 'This step failed.')) : null,
              st.status === 'fail' && st.detail ? h('details', { style: 'margin-top:6px' }, h('summary', { class: 'muted', text: 'Technical details' }),
                h('pre', { class: 'mono', style: 'white-space:pre-wrap;margin:6px 0 0;font-size:12px', text: st.detail })) : null)))),
          result.ok ? h('div', { style: 'padding:12px 16px', class: 'muted', text: result.server_version ? `The portal reached the database, logged in and ran a query (${result.server_version}).` : 'The portal can reach this server, switch to the service account and find the database tools.' }) : null),
        null));
      toast(result.ok ? 'Connection test passed.' : 'Connection test found a problem.', result.ok ? 'ok' : 'bad');
      if (section === 'overview') drawOverview();
    } catch (err) {
      opHost.replaceChildren(...(err.data && err.data.diagnosis ? [diagnosisBlock(err.data.diagnosis)] : []));
      if (err.status !== 423) toast(err.message, 'bad', 8000);
    } finally { btn.disabled = false; }
  }

  // ------------------------------------------------------------ server parameters
  // Like a managed cloud database: values are edited right in the table, the tabs split them by how a change takes
  // effect (dynamic = right away, static = after a restart), and Save writes them and applies them in one go.
  const staged = new Map();          // parameter name -> new value, kept while the page is open
  async function drawParameters() {
    const body = viewFor('parameters');
    let rows = [], fromFile = false, page = 0, tab = 'all', q = '', category = '';
    try { q = (sessionStorage.getItem('fleetwarden.paramFind') || '').toLowerCase(); sessionStorage.removeItem('fleetwarden.paramFind'); } catch (e) { /* only a convenience */ }
    const PAGE = 50;
    const holder = h('div');
    const mayEdit = may('params.change') && server.enabled && server.capabilities && server.capabilities.parameters_set;
    const byName = () => Object.fromEntries(rows.map((r) => [r.name, r]));
    const TYPE = { dynamic: 'Dynamic', static: 'Static', readonly: 'Read-only' };
    const TABS = [['all', 'All', () => true], ['modified', 'Modified', (r) => r.modified || staged.has(r.name)],
      ['static', 'Static', (r) => r.apply === 'static'], ['dynamic', 'Dynamic', (r) => r.apply === 'dynamic'], ['readonly', 'Read-only', (r) => r.apply === 'readonly']];

    const allowed = (r) => {
      if (r.vartype === 'bool') return 'on, off';
      if (r.vartype === 'enum') return r.enumvals.length > 6 ? `${r.enumvals.slice(0, 6).join(', ')} and ${r.enumvals.length - 6} more` : r.enumvals.join(', ');
      if ((r.vartype === 'integer' || r.vartype === 'real') && r.min_val !== '') return `${r.min_val} - ${r.max_val}`;
      return r.vartype === 'string' ? 'Text' : '';
    };
    // what the database would accept; a wrong value must never reach the file (a static one could stop a restart)
    const problem = (r, v) => {
      const t = String(v).trim();
      if (!t && r.vartype !== 'string') return 'Enter a value.';
      if (r.vartype === 'bool' && !/^(on|off|true|false|yes|no|1|0)$/i.test(t)) return 'Use on or off.';
      if (r.vartype === 'enum' && !r.enumvals.some((x) => x.toLowerCase() === t.toLowerCase())) return `Use one of: ${r.enumvals.join(', ')}.`;
      if (r.vartype === 'integer' || r.vartype === 'real') {
        const m = t.match(/^(-?\d+(?:\.\d+)?)\s*([A-Za-z]*)$/);
        if (!m || (r.vartype === 'integer' && m[1].includes('.') && !m[2])) return r.vartype === 'integer' ? 'Use a whole number (a unit such as MB is allowed).' : 'Use a number.';
        if (!m[2] && r.min_val !== '' && (Number(m[1]) < Number(r.min_val) || Number(m[1]) > Number(r.max_val))) return `Use a value from ${r.min_val} to ${r.max_val}.`;
      }
      return '';
    };

    const counter = h('span', { class: 'muted' });
    const saveBtn = h('button', { class: 'cmd primary', type: 'button', onclick: () => saveChanges() }, icon('check'), 'Save');
    const discardBtn = h('button', { class: 'cmd', type: 'button', onclick: () => { staged.clear(); draw(); } }, icon('x'), 'Discard');
    // Recent changes, each with Undo: puts the values from before the change back through the same Save step
    // (same checks, same backup, same choice of restart now or later, same automatic rollback)
    const showHistory = async () => {
      let list; let closeIt = () => {};
      try { list = (await v1.parameterHistory(server.name)).changes; } catch (e) { toast(e.message, 'bad'); return; }
      dialog({
        wide: true, title: 'Recent parameter changes',
        body: list.length ? h('div', { class: 'phist' }, list.map((c) => {
          const undoable = c.changes.filter((x) => x.old != null && byName()[x.name]);
          return h('div', { class: 'phist-item' },
            h('div', { class: 'phist-head' }, h('strong', { text: new Date(c.ts * 1000).toLocaleString() }),
              h('span', { class: 'muted', text: `${relTime(c.ts)}${c.user ? ` by ${c.user}` : ''} · ${{ restart: 'restarted', reload: 'saved', none: 'saved' }[c.applied] || 'saved'}` }),
              h('button', { class: 'btn', type: 'button', style: 'margin-left:auto', disabled: !undoable.length,
                title: undoable.length ? 'Put the values from before this change back' : 'The values before this change are not known',
                onclick: async (e) => {
                  e.currentTarget.disabled = true;
                  try { const d = await withCredentials(() => v1.parameters(server.name, 'refresh')); rows = d.parameters; fromFile = d.from_file; } catch (err) { toast(err.message, 'bad'); return; } finally { closeIt(); }
                  staged.clear(); undoable.forEach((x) => staged.set(x.name, String(x.old))); tab = 'modified'; draw(); saveChanges();
                } },
              icon('undo', 14), 'Undo')),
            h('table', { class: 'grid compact' }, h('tbody', {}, c.changes.map((x) => h('tr', {},
              h('td', { class: 'mono', text: x.name }), h('td', { class: 'mono muted', text: x.old != null ? x.old : '(unknown)' }),
              h('td', { class: 'muted', text: '→' }), h('td', { class: 'mono', style: 'font-weight:600', text: x.new }))))));
        })) : empty('No changes yet', 'Parameter changes made from the portal are listed here, newest first.'),
        actions: (close) => { closeIt = close; return [h('button', { class: 'btn primary', text: 'Close', onclick: close })]; },
      });
    };
    const historyBtn = h('button', { class: 'cmd', type: 'button', onclick: showHistory }, icon('undo'), 'Change history');
    const syncBar = () => {
      const bad = [...staged.entries()].some(([k, v]) => byName()[k] && problem(byName()[k], v));
      saveBtn.disabled = !staged.size || bad; discardBtn.disabled = !staged.size;
      counter.textContent = staged.size ? `${staged.size} ${staged.size === 1 ? 'change' : 'changes'} not saved${bad ? ' (fix the values marked in red)' : ''}` : '';
    };

    // the value cell: a dropdown or a box, right in the table
    const valueCell = (r) => {
      const current = staged.has(r.name) ? staged.get(r.name) : r.value;
      const canEdit = mayEdit && !fromFile && r.apply !== 'readonly';
      if (!canEdit) return h('td', { class: 'mono', text: `${r.value}${r.unit ? ' ' + r.unit : ''}` });
      const err = h('div', { class: 'perr', hidden: true });
      const choices = r.vartype === 'bool' ? ['on', 'off'] : r.vartype === 'enum' ? r.enumvals : null;
      const control = choices
        ? h('select', { 'aria-label': r.name }, choices.map((c) => h('option', { value: c, text: c, selected: c === current })))
        : h('input', { value: current, 'aria-label': r.name, spellcheck: 'false', autocomplete: 'off' });
      const tr = () => control.closest('tr');
      const changed = () => {
        const v = control.value;
        if (String(v) === String(r.value)) staged.delete(r.name); else staged.set(r.name, String(v).trim());
        const msg = staged.has(r.name) ? problem(r, v) : '';
        err.textContent = msg; err.hidden = !msg; control.classList.toggle('bad', !!msg);
        if (tr()) tr().classList.toggle('changed', staged.has(r.name));
        syncBar();
      };
      control.addEventListener(choices ? 'change' : 'input', changed);
      const reset = r.default != null && String(current) !== String(r.default)
        ? h('button', { type: 'button', class: 'linkbtn', style: 'font-size:12px', title: `Set back to the default value (${r.default})`, text: 'Reset to default',
          onclick: () => { control.value = r.default; changed(); } }) : null;
      return h('td', {}, h('div', { class: 'pval' }, control, r.unit ? h('span', { class: 'muted', text: r.unit }) : null), err, reset);
    };

    const draw = () => {
      const matchTab = TABS.find((t) => t[0] === tab)[2];
      const base = rows.filter((r) => (!category || r.category === category) && (!q || `${r.name} ${r.description}`.toLowerCase().includes(q)));
      const matching = base.filter(matchTab);
      const pages = Math.max(1, Math.ceil(matching.length / PAGE));
      page = Math.min(page, pages - 1);
      const view = matching.slice(page * PAGE, page * PAGE + PAGE);
      const cats = [...new Set(rows.map((r) => r.category).filter(Boolean))].sort();
      const tabs = h('div', { class: 'seg', role: 'tablist' }, TABS.filter(([k]) => k === 'all' || k === 'modified' || rows.some((r) => r.apply)).map(([k, label, fn]) =>
        h('button', { type: 'button', class: tab === k ? 'on' : '', onclick: () => { tab = k; page = 0; draw(); } }, `${label} (${base.filter(fn).length})`)));
      const search = h('input', { type: 'search', placeholder: 'Search parameters', 'aria-label': 'Search parameters', value: q,
        oninput: (e) => { q = e.target.value.trim().toLowerCase(); page = 0; draw(); const s = holder.querySelector('[aria-label="Search parameters"]'); s.focus(); s.setSelectionRange(s.value.length, s.value.length); } });
      holder.replaceChildren(...[
        fromFile ? h('div', { class: 'banner warn' }, icon('warn'), h('div', {}, h('strong', { text: 'The database is not answering. ' }),
          'These values come from the configuration file. Start the database to change them here.')) : null,
        mayEdit ? h('div', { class: 'cmdbar' }, saveBtn, discardBtn, h('span', { class: 'div' }), historyBtn, h('span', { class: 'div' }), counter) : null,
        !mayEdit && server.capabilities && !server.capabilities.parameters_set ? h('div', { class: 'banner info' }, icon('info'), h('div', { text: `Changing parameters is not available for ${server.engine.name} yet; they can be viewed.` })) : null,
        h('div', { class: 'filters' }, search,
          h('select', { 'aria-label': 'Category', onchange: (e) => { category = e.target.value; page = 0; draw(); } },
            h('option', { value: '', text: 'All categories' }), cats.map((c) => h('option', { value: c, text: c, selected: c === category })))),
        tabs,
        card('', matching.length ? h('div', {},
          h('div', { class: 'tablewrap' }, h('table', { class: 'grid params' },
            h('colgroup', {}, ['23%', '23%', '16%', '11%', '27%'].map((w) => h('col', { style: `width:${w}` }))),
            h('thead', {}, h('tr', {}, ['Parameter name', 'Value', 'Allowed values', 'Type', 'Description'].map((t) => h('th', { text: t })))),
            h('tbody', {}, view.map((r) => h('tr', { class: staged.has(r.name) ? 'changed' : '' },
              h('td', {}, h('div', { class: 'mono pname', text: r.name }), r.category ? h('div', { class: 'muted pcat', text: r.category }) : null),
              valueCell(r),
              h('td', { class: 'muted pallowed', text: allowed(r), title: r.vartype === 'enum' ? r.enumvals.join(', ') : '' }),
              h('td', {}, r.apply ? h('span', { class: `chip ${r.apply === 'static' ? 'warn' : ''}`, text: TYPE[r.apply] }) : null,
                r.pending_restart ? h('div', {}, h('span', { class: 'chip bad', style: 'margin-top:4px', text: 'Restart pending' })) : null),
              h('td', { class: 'muted pdesc', text: r.description || '' })))))),
          h('div', { style: 'display:flex;gap:10px;align-items:center;padding:12px 16px;border-top:1px solid var(--border)' },
            h('span', { class: 'muted', text: `${matching.length} parameters · page ${page + 1} of ${pages}` }),
            h('button', { class: 'btn', style: 'margin-left:auto', disabled: page === 0, onclick: () => { page--; draw(); }, text: 'Previous' }),
            h('button', { class: 'btn', disabled: page >= pages - 1, onclick: () => { page++; draw(); }, text: 'Next' })))
          : empty('No parameters match', 'Change the search, the tab or the category.'))].filter(Boolean));
      syncBar();
    };

    // Save: dynamic changes apply right away; when a static one is among them, choose to restart now or later
    const saveChanges = () => {
      const list = [...staged.entries()].filter(([k]) => byName()[k]);
      if (!list.length) return;
      const statics = list.filter(([k]) => byName()[k].apply === 'static');
      const canRestart = may('db.control');
      const send = async (apply, close) => {
        close();
        const old = Object.fromEntries(list.map(([k]) => [k, byName()[k].value]));
        try {
          const { operation } = await withCredentials(() => v1.changeParameters(server.name, Object.fromEntries(list), old, apply));
          staged.clear(); draw();
          track(operation);
          opHost.replaceChildren(...[opCard(operation)].filter(Boolean));
          follow(operation.id);
        } catch (e) { if (e.status !== 423) toast(e.message, 'bad', 8000); }
      };
      dialog({
        wide: true,
        title: `Save ${list.length} parameter ${list.length === 1 ? 'change' : 'changes'}`,
        body: h('div', {},
          h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
            h('thead', {}, h('tr', {}, ['Parameter', 'Now', 'New value', 'Takes effect'].map((t) => h('th', { text: t })))),
            h('tbody', {}, list.map(([k, v]) => h('tr', {}, h('td', { class: 'mono', text: k }), h('td', { class: 'mono muted', text: `${byName()[k].value}${byName()[k].unit ? ' ' + byName()[k].unit : ''}` }),
              h('td', { class: 'mono', style: 'font-weight:600', text: v }),
              h('td', { text: byName()[k].apply === 'static' ? 'After a restart' : 'Right away' })))))),
          h('p', { class: 'muted', style: 'margin-bottom:0', text: statics.length
            ? `${statics.length === 1 ? 'One change is static' : `${statics.length} changes are static`}: the database must restart to use ${statics.length === 1 ? 'it' : 'them'}. A restart briefly disconnects every client. The configuration file is backed up first.`
            : 'The values are written to the configuration file (a backup copy is kept first) and the configuration is reloaded. Nobody is disconnected.' }),
          statics.length && !canRestart ? h('p', { class: 'muted', text: 'You may not restart the database: someone who may start and stop it has to restart it later.' }) : null),
        actions: (close) => statics.length ? [
          h('button', { class: 'btn', text: 'Cancel', onclick: close }),
          h('button', { class: 'btn', text: 'Save, restart later', onclick: () => send('reload', close) }),
          h('button', { class: 'btn primary', text: 'Save and restart', disabled: !canRestart, title: canRestart ? '' : 'Needs the "Start and stop the database" permission', onclick: () => send('restart', close) }),
        ] : [
          h('button', { class: 'btn', text: 'Cancel', onclick: close }),
          h('button', { class: 'btn primary', text: 'Save', onclick: () => send('reload', close) }),
        ],
      });
    };

    if (!server.enabled) { body.replaceChildren(card('', empty('Server excluded', 'Include the server in fleet operations to read its parameters.'))); return; }
    body.replaceChildren(card('Server parameters', busyLine('parameters', { cls: 'busy pad' })));
    await keptView({ host: body, what: 'parameters', fetch: (how) => v1.parameters(server.name, how), render: (data) => {
      rows = data.parameters; fromFile = data.from_file;
      if (!data.refreshing) v1.server(server.name).then((r) => { server = r.server; drawPending(); }).catch(() => {});
      draw();                 // search, tabs and paging redraw into the same box afterwards
      return holder;
    } });
  }

  // The status keeps itself current: the portal checks every server in the background, and this page
  // picks the result up without anyone pressing a button. A change for the worse is announced.
  let lastChecked = null;
  async function recheck() {
    try { server = (await v1.healthCheck(server.name)).server; await store.refreshServers(); } catch (e) { toast(e.message, 'bad'); }
    if (section === 'overview') drawOverview();
  }
  let watch = null;
  const tick = async () => {
    if (root && !root.isConnected) { clearTimeout(watch); return; }
    try {
      const fresh = (await v1.server(server.name)).server;
      const changed = fresh.status !== server.status || JSON.stringify(fresh.health) !== JSON.stringify(server.health) || fresh.checked_at !== server.checked_at;
      const worse = changed && fresh.status !== server.status && !['ready', 'stopped'].includes(fresh.status);
      const finished = server.checking && !fresh.checking;
      server = fresh;
      showChecking(); syncPower(); drawPending();
      if (changed && section === 'overview') drawOverview();
      else if (changed) views.delete('overview');      // drawn again when it is opened
      else if (lastChecked && lastChecked.isConnected) lastChecked.textContent = server.status === 'disabled' ? 'Excluded' : relTime(server.checked_at);
      if (finished && announce) {
        announce = false;
        toast(`${server.name}: ${statusLabel(server.status)}${server.status === 'ready' && server.health.database === 'unknown' ? ' (database not checked)' : ''}.`, server.status === 'ready' ? 'ok' : 'bad');
      } else if (worse) toast(`${server.name}: ${statusLabel(server.status)}.`, 'bad', 8000);
    } catch (e) { /* the next round tries again */ }
    watch = setTimeout(tick, server.status === 'unknown' || server.checking ? 1500 : 15000);   // fast while a check runs
  };
  watch = setTimeout(tick, 3000);
  showChecking();
  // never checked, or last checked more than a minute ago: check now, unasked
  if (server.enabled && !server.checking && (server.status === 'unknown' || !server.checked_at || Date.now() / 1000 - server.checked_at > 60)) startCheck(false);

  function tagStrip() {
    const tags = Object.entries(server.custom || {});
    const edit = may('servers.edit') ? h('a', { href: href('tags'), text: tags.length ? '(edit)' : 'Add tags' }) : null;
    return h('div', { class: 'tagstrip' }, h('span', { class: 'k' }, 'Tags ', edit),
      tags.length ? h('div', { class: 'chips' }, tags.map(([k, v]) => h('span', { class: 'chip', text: v ? `${k} : ${v}` : k })))
        : h('span', { class: 'muted', text: may('servers.edit') ? '' : 'None' }));
  }

  async function drawOverview() {
    const body = viewFor('overview');
    const eng = server.engine;
    const methodOf = store.catalog.connection.methods.find((m) => m.value === server.connection) || { label: server.connection, address: null };
    const banners = [];
    const hl = server.health || {};
    const reason = () => (hl.diagnosis ? diagnosisBlock(hl.diagnosis) : hl.detail ? h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: hl.detail })) : null);
    if (server.status === 'unreachable') banners.push(h('div', { class: 'banner bad' }, icon('warn'), h('div', {}, h('strong', { text: 'The portal cannot reach this server.' }))), reason());
    const majorOf = (v) => {
      const p = String(v || '').match(/\d+/g) || [];
      if (!p.length) return '';
      return eng.family === 'postgresql' ? (Number(p[0]) >= 10 || p.length < 2 ? p[0] : `${p[0]}.${p[1]}`) : p.slice(0, 2).join('.');
    };
    const repoint = async (version, dataDir, port) => {
      try {
        const settings = { ...server.settings };
        if (dataDir) settings.data_dir = dataDir;
        if (port) settings.port = port;
        await v1.updateServer(server.name, { settings, ...(version ? { version } : {}) });
        toast(`This entry is now ${eng.name}${version ? ' ' + version : ''}${dataDir ? ' (' + dataDir + ')' : ''}.`, 'ok');
        await v1.healthCheck(server.name).catch(() => {});
        location.reload();
      } catch (e) { toast(e.message, 'bad'); }
    };
    // another cluster holds this entry's port (two clusters set to the same port, or the server was rebuilt or
    // restored as another version): this entry's own database is not running
    const heldByOther = /is answered by another cluster/.test(server.conflict || '');
    // short lines: what this entry is, what answers instead, what is blocked, one button
    const facts = (rows) => h('div', { class: 'kvmini', style: 'margin-top:6px' }, rows.filter(Boolean).map(([k, v]) =>
      h('div', {}, h('span', { class: 'muted', text: `${k}: ` }), h('span', { class: 'mono', text: v }))));
    const blockedLine = h('div', { style: 'margin-top:6px', text: 'Start, stop, settings, upgrades and backups are blocked until this is fixed.' });
    const fixButton = (label, onclick) => (may('servers.edit') ? h('div', { style: 'margin-top:8px' },
      h('button', { class: 'btn', type: 'button', text: label, onclick }),
      h('span', { class: 'muted', style: 'margin-left:8px', text: 'Changes only the portal\'s record. Nothing on the server changes.' })) : null);
    const entryPort = server.settings.port || (server.detected && server.detected.port) || '';
    if (heldByOther) {
      const m = (server.conflict || '').match(/another cluster \((?:[A-Za-z]+ ([\d.]+), )?data folder ([^)]+)\)/) || [];
      const otherFull = m[1] || '', otherVersion = majorOf(otherFull), otherDir = (m[2] || '').trim();
      banners.push(h('div', { class: 'banner warn' }, icon('warn'), h('div', {},
        h('strong', { text: 'Conflict: this entry\'s cluster is not running' }),
        facts([['This entry', `${eng.name} ${server.version || ''} · ${server.settings.data_dir || ''}${entryPort ? ' · port ' + entryPort : ''}`],
          [`Answering on port ${entryPort || '?'}`, `${eng.name} ${otherFull} · ${otherDir}`]]),
        blockedLine,
        otherDir ? fixButton(`Make this entry ${eng.name} ${otherVersion}`, () => repoint(otherVersion, otherDir)) : null)));
    } else if (server.status === 'db_down') {
      banners.push(h('div', { class: 'banner bad' }, icon('warn'), h('div', {},
        h('strong', { text: 'The database is not answering. ' }), 'Signing in to the server worked; the database itself did not answer a query.',
        hl.detail ? h('div', { style: 'margin-top:6px' }, h('span', { class: 'muted', text: 'Message from the database: ' }), h('span', { class: 'mono', text: hl.detail })) : null)));
      if (hl.diagnosis) banners.push(diagnosisBlock(hl.diagnosis));
    }
    // saved as one version, but the database this entry reaches runs another (no data folder saved)
    const foundVersion = (server.detected && server.detected.version) || '';
    if (server.conflict && !heldByOther) {
      const others = ((server.detected && server.detected.instances) || []);
      const verOf = (inst) => ((inst.bin_dir || inst.data_dir || '').match(/(?:pgsql[-/]|postgresql\/?|mysql-|mariadb-)(\d+(?:\.\d+)?)/) || [])[1] || '';
      banners.push(h('div', { class: 'banner warn' }, icon('warn'), h('div', {},
        h('strong', { text: 'Conflict: saved version is not the one running' }),
        facts([['This entry', `${eng.name} ${server.version}`], [`Running on port ${entryPort || '?'}`, `${eng.name} ${foundVersion}`]]),
        blockedLine,
        others.length > 1 ? h('div', { class: 'tablewrap', style: 'margin-top:8px' }, h('table', { class: 'grid' },
          h('thead', {}, h('tr', {}, ['Version', 'Port', 'Data folder', ''].map((x) => h('th', { text: x })))),
          h('tbody', {}, others.map((inst) => h('tr', {}, h('td', { text: verOf(inst) || 'unknown' }), h('td', { class: 'mono', text: inst.port || 'unknown' }),
            h('td', { class: 'mono', text: inst.data_dir || 'unknown' }),
            h('td', {}, may('servers.edit') ? h('button', { class: 'btn', type: 'button', text: 'Use this one', onclick: () => repoint(verOf(inst), inst.data_dir, inst.port), disabled: !inst.port && !inst.data_dir }) : null)))))) : null,
        fixButton(`Make this entry ${eng.name} ${majorOf(foundVersion)}`, () => repoint(majorOf(foundVersion))))));
    }
    if (hl.needs === 'instance') {
      const list = (server.detected && server.detected.instances) || [];
      const use = async (inst) => {
        try {
          const settings = { ...server.settings };
          if (inst.port) settings.port = inst.port;
          if (inst.data_dir) settings.data_dir = inst.data_dir;
          await v1.updateServer(server.name, { settings });
          toast(`This entry is now the instance on port ${inst.port || '?'}.`, 'ok');
          await recheck();
        } catch (e) { toast(e.message, 'bad'); }
      };
      banners.push(card('Several database instances run on this server', h('div', { class: 'bd' },
        h('p', { style: 'margin-top:0', text: 'Choose which one this entry is. To manage the others too, add each of them as its own server with the same address and its own port.' }),
        h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
          h('thead', {}, h('tr', {}, ['Port', 'Data folder', 'Programs', ''].map((x) => h('th', { text: x })))),
          h('tbody', {}, list.map((inst) => h('tr', {}, h('td', { class: 'mono', text: inst.port || 'unknown' }), h('td', { class: 'mono', text: inst.data_dir || 'unknown' }),
            h('td', { class: 'mono muted', text: inst.bin_dir || '' }),
            h('td', {}, may('servers.edit') ? h('button', { class: 'btn', type: 'button', text: 'Use this one', onclick: () => use(inst), disabled: !inst.port && !inst.data_dir }) : null)))))),
        list.some((i) => !i.port || !i.data_dir) ? h('p', { class: 'muted', style: 'margin-bottom:0', text: `Some details are unknown until the Linux password of "${server.service_account}" is saved (Properties, Permissions).` }) : null)));
    }
    if (server.status === 'ready' && hl.needs === 'service') {
      banners.push(h('div', { class: 'banner info' }, icon('info'), h('div', {}, h('strong', { text: 'One password is missing. ' }),
        `Enter the Linux password of the "${server.service_account}" account to check the database and collect its metrics.`),
      may('servers.edit') ? h('button', { class: 'btn primary', type: 'button', text: 'Enter password', onclick: async () => {
        if (await askPassword({ needs: 'service', server: server.name, account: server.service_account })) await recheck();
      } }) : null));
    }
    const sv = (k) => server.settings[k] || (server.inherited[k] ? `${server.inherited[k]} (fleet default)` : '');
    const versionHint = h('span');
    // in conflict: the version saved for this entry, and no upgrade hint (its cluster is not the one answering)
    const versionText = h('span', { text: server.conflict ? `${server.version || ''} (saved)` : (server.detected && server.detected.version) || server.version || '' });
    if (server.enabled && may('upgrade.run') && !server.conflict) upgradeHint(server, openUpgrade, versionText).then((x) => versionHint.replaceChildren(x));
    body.replaceChildren(...banners.filter(Boolean),
      card('Essentials', h('div', { class: 'bd' }, kv([
        ['Status', server.status === 'unknown' && server.enabled ? h('span', { class: 'badge' }, h('span', { class: 'dot unknown' }), 'Checking...') : statusBadge(server.status)], ['Last checked', (lastChecked = h('span', { text: server.status === 'disabled' ? 'Excluded' : relTime(server.checked_at) }))],
        ['Server', server.status === 'unknown' || server.status === 'disabled' ? 'Not checked' : server.status === 'unreachable' ? 'Not reachable' : 'Reachable'],
        ['Database', hl.database === 'stopped' ? `Stopped${hl.intent && hl.intent.by ? ' by ' + hl.intent.by : ''}${hl.intent && hl.intent.at ? ', ' + relTime(hl.intent.at) : ''}`
          : { up: 'Running', down: 'Not answering' }[hl.database] || 'Not checked'],
        ['Engine', eng.name], ['Version', h('span', {}, versionText, versionHint)],
        ['Connection', methodOf.label],
        ...(methodOf.address ? [[methodOf.address.label, server.address ? h('span', { class: 'mono', text: server.address }) : `${server.name} (server name)`]] : []),
        ['Database port', server.settings.port || (eng.default_port ? `${eng.default_port} (engine default)` : '')],
        ...(server.connection === 'ssh' ? [['SSH user', sv('ssh_user')], ['SSH port', sv('ssh_port')], ['Jump host', sv('ssh_jump')]] : []),
        ['Fleet operations', server.enabled ? 'Included' : 'Excluded'],
      ]), tagStrip())));
    const monitor = h('div');
    body.appendChild(monitor);
    overviewCharts({ server, href }).then((node) => { if (node) monitor.replaceChildren(node); });
    const log = h('div', { class: 'list' }, h('div', { class: 'muted', style: 'padding:14px 16px', text: 'Loading...' }));
    body.appendChild(card('Recent activity', log, h('a', { href: href('activity'), text: 'See all' })));
    try {
      const { entries } = await v1.serverActivity(server.name, 5);
      log.replaceChildren(...(entries.length ? entries.map((e) => h('div', { class: 'li' }, h('span', { class: `dot ${e.status === 'success' ? 'ready' : 'unreachable'}` }),
        h('span', { class: 'grow', text: activityLine(e, { withServer: false }) }), h('span', { class: 'muted', text: relTime(e.ts) }))) : [h('div', { class: 'empty', text: 'No activity yet.' })]));
    } catch (e) { log.replaceChildren(h('div', { class: 'empty', text: 'Activity is unavailable.' })); }
  }

  // Properties: every setting of the server on one page, one Save. The old addresses (/connection, /database)
  // open this page at their part.
  const SETTINGS_PAGES = { properties: 'basics', connection: 'connection', database: 'database' };
  async function drawSettings(page) {
    const body = viewFor(page);
    const focus = SETTINGS_PAGES[page];
    if (!may('servers.edit')) { body.replaceChildren(card('', empty('You cannot change these settings', 'Changing how the portal reaches this server needs the "Edit server settings" permission on it.'))); return; }
    const [fleet] = await Promise.all([store.loadFleet(), store.loadCredentials()]);
    const form = buildServerForm({ catalog: store.catalog, fleet, server, credentials: store.credentials });
    const banner = h('div', { class: 'banner bad', hidden: true });
    const save = h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: async () => {
      form.clearErrors(); banner.hidden = true;
      if (form.checking) { toast('Wait for the check of the server to finish.', 'info'); return; }
      if (!form.validateConnection() || !form.validateDatabase()) { const bad = body.querySelector('.bad, .err:not([hidden])'); if (bad) bad.scrollIntoView({ block: 'center', behavior: 'smooth' }); return; }
      save.disabled = true;
      try {
        const res = await v1.updateServer(server.name, form.read());
        server = res.server; await store.refreshServers(); toast('Properties saved.', 'ok');
        navigate(`#/servers/${encodeURIComponent(server.name)}/properties`, true);
      } catch (err) {
        if (!form.showError(err.field, err.message)) { banner.replaceChildren(icon('warn'), h('div', { text: err.message })); banner.hidden = false; }
      } finally { save.disabled = false; }
    } });
    form.probeBox.replaceChildren(h('button', { class: 'btn', type: 'button', text: 'Detect from the server', onclick: () => runProbe(form) }));
    form.signinBox.replaceChildren(h('button', { class: 'btn', type: 'button', text: 'Test sign-in', title: 'Signs in to the database with this user and password, without saving', onclick: () => { runProbe(form); form.probeBox.scrollIntoView({ block: 'start', behavior: 'smooth' }); } }));
    if (server.capabilities && server.capabilities.sql_query && server.enabled) {
      form.readerBox.replaceChildren(h('button', { class: 'btn', type: 'button', onclick: () => createReaderDialog() }, icon('plus'), 'Create read-only user on the server'));
    }
    const parts = [['basics', 'Server details'], ['connection', 'Connection'], ['database', 'Database']];
    const blocks = Object.fromEntries(parts.map(([k]) => [k, h('div', { class: 'propblock', 'data-part': k }, form.panels[k])]));
    const jump = h('div', { class: 'seg', role: 'navigation', 'aria-label': 'Parts of the properties', style: 'margin-bottom:14px' },
      parts.map(([k, t]) => h('button', { type: 'button', text: t, onclick: () => blocks[k].scrollIntoView({ block: 'start', behavior: 'smooth' }) })));
    body.replaceChildren(banner, jump, h('div', { class: 'form' }, parts.map(([k]) => blocks[k]),
      h('div', { class: 'actionbar', style: 'position:sticky;bottom:0;background:var(--bg);z-index:2' }, save,
        h('a', { class: 'btn', href: href('overview'), text: 'Discard', style: 'text-decoration:none' }),
        h('span', { class: 'muted', text: 'Saves every part of this page.' }))));
    if (focus !== 'basics') requestAnimationFrame(() => blocks[focus].scrollIntoView({ block: 'start' }));
  }

  // The portal creates a read-only database user for the SQL reader, with a long random password that it keeps encrypted.
  function createReaderDialog() {
    const pg = server.engine.family === 'postgresql';
    const user = h('input', { id: 'ru-name', value: 'portal_reader', spellcheck: 'false', autocomplete: 'off' });
    const err = h('div', { class: 'banner bad', hidden: true });
    dialog({
      title: 'Create read-only user',
      body: h('div', {}, err,
        h('p', { style: 'margin-top:0', text: `The portal signs in with its own access and creates a new database user on ${server.name} that can only read:` }),
        h('ul', { style: 'margin:0 0 12px 18px;padding:0' }, (pg
          ? ['pg_read_all_data: read every table (PostgreSQL 14 and later)', 'pg_monitor: read the statistics views', 'every session read-only by default', 'no superuser, cannot create users or databases']
          : ['SELECT and SHOW VIEW on all databases', 'PROCESS: see running queries', 'can sign in from this server only (localhost and 127.0.0.1)']).map((x) => h('li', { text: x }))),
        h('div', { class: 'field' }, h('label', { for: 'ru-name', text: 'User name' }), user,
          h('div', { class: 'hint', text: 'A new name: an existing database user is never changed. Lower-case letters, digits and underscores.' })),
        h('p', { class: 'muted', style: 'margin-bottom:0', text: 'The password is generated, saved encrypted, and never shown: only the portal uses it. The user becomes this server\'s SQL reader user.' })),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Create user', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true; btn.textContent = 'Creating...';
          try {
            const res = await withCredentials(() => v1.createReaderUser(server.name, user.value.trim()));
            server = res.server; await store.refreshServers(); close();
            toast(res.check.ok ? `Created ${user.value.trim()}; it signed in. The SQL reader now uses it.` : `Created ${user.value.trim()}, but it could not sign in: ${res.check.detail}`, res.check.ok ? 'ok' : 'bad', 9000);
            (res.notes || []).forEach((n) => toast(n, 'info', 12000));
            navigate(href('properties'), true);
          } catch (ex) {
            btn.disabled = false; btn.textContent = 'Create user';
            if (ex.status === 423) return;
            err.replaceChildren(icon('warn'), h('div', {}, h('div', { text: ex.message }), ex.data && ex.data.diagnosis ? diagnosisBlock(ex.data.diagnosis) : null)); err.hidden = false;
          }
        } }),
      ],
    });
  }

  const ACTIVITY_RANGES = [[24, '24 hours'], [168, '7 days'], [720, '30 days'], [2160, '90 days'], [0, 'All']];
  async function drawActivity() {
    const body = viewFor('activity');
    let hours = remembered('fleetwarden.activityRange', 168);
    if (!ACTIVITY_RANGES.some(([v]) => v === hours)) hours = 168;
    const list = h('div');
    const pick = segPicker(ACTIVITY_RANGES, hours, (v) => { hours = v; remember('fleetwarden.activityRange', v); load(); });
    body.replaceChildren(h('div', { class: 'toolbar' }, pick), list);
    async function load() {
      list.replaceChildren(card('Activity log', h('div', { class: 'muted', style: 'padding:16px', text: 'Loading...' })));
      let entries; let total;
      try { ({ entries, total } = await v1.serverActivity(server.name, 500, hours ? { hours } : {})); } catch (e) { list.replaceChildren(card('Activity log', empty('Activity could not be read', e.message))); return; }
      const label = ACTIVITY_RANGES.find(([v]) => v === hours)[1];
      list.replaceChildren(card('Activity log', entries.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['When', 'Operation', 'User', 'Result'].map((t) => h('th', { text: t })))),
        h('tbody', {}, entries.map((e) => h('tr', {}, h('td', { class: 'nowrap', text: new Date(e.ts * 1000).toLocaleString() }),
          h('td', { style: 'white-space:normal', text: activityText(e) + (e.status && e.status !== 'success' && e.error ? ` (${e.error})` : '') }), h('td', { text: e.user || '-' }),
          h('td', {}, h('span', { class: `chip ${e.status === 'success' ? 'ok' : 'bad'}`, text: e.status || '-' })))))))
        : empty('No activity in this period', hours ? `Nothing was done on this server in the last ${label}.` : 'Operations on this server appear here.'),
      `${total > entries.length ? `newest ${entries.length} of ${total}` : `${entries.length} ${entries.length === 1 ? 'entry' : 'entries'}`}${hours ? `, last ${label}` : ''}`));
    }
    await load();
  }

    async function drawOperations() {
    const body = viewFor('operations');
    const on = server.enabled;
    const toggle = h('button', { class: `btn ${on ? '' : 'primary'}`, disabled: !may('servers.edit'), text: on ? 'Exclude from fleet operations' : 'Include in fleet operations', onclick: async (e) => {
      const btn = e.currentTarget; btn.disabled = true;
      try { await v1.updateServer(server.name, { enabled: !on }); await reload(); toast(on ? 'The server is now excluded from fleet operations.' : 'The server is now included in fleet operations.', 'ok'); } catch (err) { toast(err.message, 'bad'); btn.disabled = false; }
    } });
    body.replaceChildren(card('Fleet operations', h('div', { class: 'bd' },
      kv([['Status', h('span', { class: 'badge' }, h('span', { class: `dot ${on ? 'ready' : 'off'}` }), on ? 'Included' : 'Excluded')]]),
      h('p', { class: 'muted', style: 'margin:14px 0', text: 'Health checks, metrics and the SQL reader include only servers that are included. An excluded server stays registered and nothing is run against it until you include it again.' }),
      toggle)));
  }

  // Diagnose and solve problems: one run checks the common problems; each finding says what it means, what to do,
  // and opens the page that fixes it. The connection test (each step the portal needs) stays at the bottom.
  function drawDiagnose() {
    const body = viewFor('diagnose');
    const findings = h('div');
    const result = h('div');
    const ICON = { bad: 'warn', warn: 'warn', info: 'info', ok: 'check' };
    const TITLE = { bad: 'Problems', warn: 'Warnings', info: 'Worth knowing', ok: 'All good' };
    const COUNT = { bad: (n) => `${n} problem${n === 1 ? '' : 's'}`, warn: (n) => `${n} warning${n === 1 ? '' : 's'}`, info: (n) => `${n} to note`, ok: (n) => `${n} OK` };
    async function check(e) {
      const btn = e && e.currentTarget; if (btn) btn.disabled = true;
      findings.replaceChildren(busyLine('checks', { cls: 'busy pad' }));
      try {
        const d = await withCredentials(() => v1.diagnose(server.name));
        const groups = ['bad', 'warn', 'info', 'ok'].map((st) => [st, d.findings.filter((f) => f.status === st)]).filter(([, l]) => l.length);
        findings.replaceChildren(
          h('div', { class: 'diag-sum' }, ['bad', 'warn', 'info', 'ok'].map((st) => h('span', { class: `chip ${st === 'bad' ? 'bad' : st === 'warn' ? 'warn' : st === 'ok' ? 'ok' : ''}`,
            text: COUNT[st](d.counts[st]) })), h('span', { class: 'muted', text: `checked ${relTime(d.at)}` })),
          ...groups.map(([st, list]) => card(TITLE[st], h('div', { class: 'diag-list' }, list.map((f) => h('div', { class: `diag-item ${st}` },
            h('span', { class: 'ic' }, icon(ICON[st], 16)),
            h('div', { class: 'grow' }, h('div', { class: 'ttl' }, h('span', { class: 'muted', text: `${f.area} · ` }), f.title), h('div', { class: 'txt', text: f.detail }),
              f.fix ? h('div', { class: 'fix' }, h('strong', { text: 'What to do: ' }), f.fix) : null),
            f.link ? h('a', { class: 'btn', href: href(f.link), text: 'Open' }) : null))))));
      } catch (err) { findings.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: err.message }))); }
      if (btn) btn.disabled = false;
    }
    const runChecks = h('button', { class: 'btn primary', type: 'button', text: 'Check again', onclick: check });
    const runTest = h('button', { class: 'btn', type: 'button', text: 'Run connection test', disabled: !server.enabled, onclick: (e) => runConnectionTest(e, result) });
    body.replaceChildren(
      card('Diagnose and solve problems', h('div', { class: 'bd' },
        h('p', { style: 'margin-top:0', text: 'Checks the common problems at once: availability, conflicts, alerts, failed operations, backups, storage, connections, long transactions, locks, vacuum and replication. Each finding says what to do and opens the page that fixes it. Reads only.' }),
        runChecks)),
      findings,
      card('Connection test', h('div', { class: 'bd' },
        h('p', { style: 'margin-top:0', text: 'Each step the portal needs, one by one: reaching the server, switching to the database account, finding the client and the service.' }),
        kv([['Status', statusBadge(server.status)], ['Last checked', server.status === 'disabled' ? 'Excluded' : relTime(server.checked_at)]]),
        h('div', { style: 'margin-top:14px' }, runTest))), result);
    check();
  }

  const ctx = { get server() { return server; }, get body() { return viewFor(section); }, store, href, navigate, setServer: (sv) => { server = sv; store.refreshServers(); } };
  const PAGES = { overview: drawOverview, parameters: drawParameters, operations: drawOperations, activity: drawActivity, diagnose: drawDiagnose,
    metrics: () => drawMetrics(ctx), alerts: () => drawServerAlerts(ctx), queries: () => drawQueryPerformance(ctx), tuning: () => drawTuning(ctx), sql: () => drawServerSql(ctx), troubleshoot: () => drawTroubleshooting(ctx), monitoring: () => drawMonitoringSettings(ctx), serverlogs: () => drawServerLogs(ctx), logs: () => drawLogs(ctx), backups: () => drawBackups(ctx), upgrade: () => { drawOverview(); openUpgrade(); }, connect: () => drawConnect(ctx), networking: () => drawNetworking(ctx), databases: () => drawDatabases(ctx), tags: () => drawTags(ctx) };
  // How long a section shown before is reused as it is when opened again (then it is read again). The status, the
  // pending changes and running operations above the sections stay live all the time.
  const KEEP_MS = { overview: 60000 };
  function show(sec, force = false) {
    if (sec === 'upgrade') { show('overview', force); openUpgrade(); return; }
    section = SETTINGS_PAGES[sec] || PAGES[sec] ? sec : 'overview';
    menu.querySelectorAll('a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === href(section)));
    const kept = views.get(section);
    const redraw = !kept || force || Date.now() - kept.at > (KEEP_MS[section] || 300000);
    if (redraw) views.delete(section);
    host.replaceChildren(viewFor(section));
    if (redraw) (SETTINGS_PAGES[section] ? () => drawSettings(section) : PAGES[section])();
  }
  root = h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Servers', '#/servers'], [server.name]], title: server.name, ic: 'server', subtitle: `${server.engine.name}${server.version ? ' ' + server.version : ''}` }),
    actions(), pendHost, opHost, h('div', { class: 'blade' }, menu, host));
  // resume: the page was kept while the person was elsewhere (main.js); the status keeps itself current again
  root.serverPage = { name: server.name, show, resume: () => { clearTimeout(watch); watch = setTimeout(tick, 300); } };       // main.js: another section of this server opens here, without reloading the page
  show(section);
  return root;
}
