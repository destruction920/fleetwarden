// Alerting, as Grafana and the cloud portals do it:
//   Alerts             - what fires now, what is pending, the history; grouped by rule, server or severity
//   Alert rules        - one metric of one server, a group or every server, over a window, against a threshold;
//                        shown by rule or by metric (so every metric shows whether something watches it)
//   Contact points     - where notifications go: email, Slack, Teams, Google Chat, Discord, Telegram, PagerDuty, webhook
//   Notification policies - which contact points get which alerts (matched in order), grouping and repeats
//   Silences           - no notifications for some servers / rules until a time (alerts still fire)
import { v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, relTime, toast, remember, remembered, segPicker } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';
import { formatValue } from '../charts.js';

const SEV_CLASS = { 0: 'bad', 1: 'bad', 2: 'warn', 3: '', 4: '' };
const SEV_WORD = ['critical', 'error', 'warning', 'informational', 'verbose'];
export const sevLevel = (s) => (s <= 1 ? 'bad' : s === 2 ? 'warn' : 'info');
const OPS = ['>', '>=', '<', '<='];
const AGGS = { avg: 'Average', min: 'Minimum', max: 'Maximum', sum: 'Sum' };
const mins = (w) => (w < 60 ? `${w} min` : w % 1440 === 0 ? `${w / 1440} day${w === 1440 ? '' : 's'}` : `${w / 60} h`);
const field = (label, ...nodes) => h('div', { class: 'field' }, h('label', { text: label }), ...nodes);
const hint = (text) => h('div', { class: 'hint', text });
const sevChip = (s, label) => h('span', { class: `chip ${SEV_CLASS[s] || ''}`, text: `${s} - ${label}` });
// a threshold as people read it (up/down metrics are 1 / 0)
const thr = (v, unit) => (unit === 'state' ? `${v} (1 = up, 0 = down)` : formatValue(v, unit));
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
let catalogCache = null;
async function catalog() {
  if (!catalogCache) { try { catalogCache = (await v1.metricsSettings()).catalog || []; } catch (e) { return []; } }
  return catalogCache;
}

export async function renderAlerts({ store }) {
  const body = h('div');
  const page = h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Alerts']], title: 'Alerts', ic: 'bell', subtitle: 'Alert rules of every server, where their notifications go, and silences' }), body);
  await alertsView({ host: body, store });
  return page;
}

export async function drawServerAlerts({ server, body, store }) {
  await alertsView({ host: body, store, server });
}

// a list of checkboxes with a filter, for picking servers, groups, rules, contact points
function checkList(items, selected, { placeholder = 'Find', height = 180, empty: none = 'Nothing to choose from.' } = {}) {
  const chosen = new Set(selected || []);
  const find = h('input', { type: 'search', placeholder, 'aria-label': placeholder, oninput: () => draw() });
  const list = h('div', { class: 'ck-list', style: `max-height:${height}px` });
  const count = h('span', { class: 'muted small' });
  function draw() {
    const q = find.value.trim().toLowerCase();
    const shown = items.filter(([, label]) => !q || String(label).toLowerCase().includes(q));
    list.replaceChildren(...(shown.length ? shown.map(([v, label, sub]) => h('label', { class: 'pick' },
      h('input', { type: 'checkbox', checked: chosen.has(v), onchange: (e) => { if (e.target.checked) chosen.add(v); else chosen.delete(v); count.textContent = chosen.size ? `${chosen.size} chosen` : ''; } }),
      h('span', { text: label }), sub ? h('span', { class: 'muted', text: ` ${sub}` }) : null)) : [h('div', { class: 'muted small', style: 'padding:6px', text: none })]));
    count.textContent = chosen.size ? `${chosen.size} chosen` : '';
  }
  draw();
  const el = h('div', { class: 'ck' }, items.length > 8 ? h('div', { class: 'ck-head' }, find, count) : null, list);
  el.value = () => [...chosen];
  return el;
}

// ------------------------------------------------------------------ the rule dialog (also opened from Metrics)
export async function openRuleDialog({ store, server = null, rule = null, preset = {}, onDone = () => {} }) {
  const [cat, data] = await Promise.all([catalog(), v1.alertRules(server ? server.name : '')]);
  const family = server && server.engine ? server.engine.family : null;
  const metrics = cat.filter((m) => !family || !m.families || m.families.includes(family));
  const r = rule || { name: '', server: server ? server.name : '*', metric: 'cpu_percent', aggregation: 'avg', operator: '>', threshold: '',
    window_minutes: 5, for_minutes: 0, severity: 2, contact: '', enabled: true, ...preset };
  const servers = (store.servers || []).map((s) => s.name);
  const scopeOpts = [['*', 'All servers'], ...data.groups.map((g) => [`group:${g.id}`, `Group: ${g.name} (${g.servers.length})`]), ...servers.map((s) => [s, s])];
  const el = {
    name: h('input', { type: 'text', value: r.name, 'aria-label': 'Rule name', placeholder: 'For example: Storage 85% full' }),
    server: h('select', { 'aria-label': 'Watches' }, scopeOpts.map(([v, t]) => h('option', { value: v, text: t, selected: v === r.server }))),
    metric: h('select', { 'aria-label': 'Metric' }, [...new Set(metrics.map((m) => m.group))].map((g) => h('optgroup', { label: g },
      metrics.filter((m) => m.group === g).map((m) => h('option', { value: m.key, text: m.label + (m.families && !family ? ` (${m.families.join(', ')} only)` : ''), selected: m.key === r.metric }))))),
    aggregation: h('select', { 'aria-label': 'Combine samples by' }, data.aggregations.map((v) => h('option', { value: v, text: AGGS[v] || v, selected: v === r.aggregation }))),
    operator: h('select', { 'aria-label': 'Condition', style: 'width:70px' }, OPS.map((o) => h('option', { value: o, text: o, selected: o === r.operator }))),
    threshold: h('input', { type: 'number', step: 'any', value: r.threshold, 'aria-label': 'Threshold', style: 'width:120px' }),
    window: h('select', { 'aria-label': 'Time window' }, data.windows.map((w) => h('option', { value: w, text: mins(w), selected: w === r.window_minutes }))),
    pending: h('select', { 'aria-label': 'Pending period' }, data.pending_options.map((w) => h('option', { value: w, text: w ? mins(w) : 'Fire at once', selected: w === (r.for_minutes || 0) }))),
    severity: h('select', { 'aria-label': 'Severity' }, Object.entries(data.severities).map(([v, t]) => h('option', { value: v, text: `${v} - ${t}`, selected: Number(v) === r.severity }))),
    contact: h('select', { 'aria-label': 'Send to' }, [['', 'By the notification policies'], ...data.contacts.map((c) => [c.id, `${c.name} (${c.type_label})`])]
      .map(([v, t]) => h('option', { value: v, text: t, selected: v === (r.contact || '') }))),
  };
  const unitHint = hint('');
  const describe = () => {
    const m = metrics.find((x) => x.key === el.metric.value);
    unitHint.textContent = m ? `${m.description} Unit: ${String(m.unit || 'count').replace(/_/g, ' ')}.` : '';
    return m;
  };
  let autoName = !rule && (!r.name || (metrics.find((x) => x.key === r.metric) || {}).label === r.name);
  el.name.addEventListener('input', () => { autoName = false; });
  el.metric.addEventListener('change', () => { const m = describe(); if (autoName && m) el.name.value = m.label; });
  const m0 = describe();
  if (autoName && m0 && !el.name.value) el.name.value = m0.label;
  const err = h('div', { class: 'banner bad', hidden: true });
  dialog({
    title: rule ? 'Edit alert rule' : 'New alert rule', wide: true,
    body: h('div', {}, err, h('div', { class: 'formgrid' },
      field('Name', el.name), field('Watches', el.server, hint('One server, a server group (its members as they change), or every server.')),
      field('Metric', el.metric, unitHint),
      h('div', { class: 'field' }, h('label', { text: 'Condition' }), h('div', { style: 'display:flex;gap:6px;flex-wrap:wrap' }, el.aggregation, el.operator, el.threshold),
        hint('The samples in the time window are combined, then compared. "Minimum > x" means: above x the whole time.')),
      field('Time window', el.window), field('Pending period', el.pending, hint('How long the condition must hold before the alert fires.')),
      field('Severity', el.severity), field('Send to', el.contact, hint('Normally the notification policies decide. A contact point chosen here always gets this rule\'s alerts.')))),
    actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: rule ? 'Save' : 'Create', onclick: async () => {
        const body = { name: el.name.value.trim(), server: el.server.value, metric: el.metric.value, aggregation: el.aggregation.value, operator: el.operator.value,
          threshold: el.threshold.value, window_minutes: Number(el.window.value), for_minutes: Number(el.pending.value), severity: Number(el.severity.value), contact: el.contact.value };
        try {
          if (rule) await v1.updateAlertRule(rule.id, body); else await v1.createAlertRule(body);
          toast(rule ? 'Rule saved.' : 'Rule created.', 'ok'); close(); onDone();
        } catch (e) { err.replaceChildren(icon('warn'), h('div', { text: e.message })); err.hidden = false; }
      } })],
  });
}

// ------------------------------------------------------------------ the view
async function alertsView({ host, store, server = null }) {
  const TABS = server ? [['fired', 'Alerts'], ['rules', 'Alert rules']]
    : [['fired', 'Alerts'], ['rules', 'Alert rules'], ['contacts', 'Contact points'], ['policies', 'Notification policies'], ['silences', 'Silences']];
  let tab = remembered('fleetwarden.alertsTab', 'fired');
  if (!TABS.some(([k]) => k === tab)) tab = 'fired';
  const tabs = h('div', { class: 'seg', role: 'tablist', 'aria-label': 'Alerting' });
  const content = h('div');
  host.replaceChildren(h('div', { class: 'toolbar' }, tabs, server ? h('span', { style: 'flex:1' }) : null,
    server ? h('a', { class: 'linkbtn', href: '#/alerts', onclick: () => remember('fleetwarden.alertsTab', 'contacts'), text: 'Contact points, policies and silences' }) : null), content);
  const drawTabs = () => tabs.replaceChildren(...TABS.map(([k, label]) =>
    h('button', { type: 'button', role: 'tab', class: k === tab ? 'on' : '', 'aria-selected': String(k === tab), text: label, onclick: () => { tab = k; remember('fleetwarden.alertsTab', k); drawTabs(); load(); } })));
  drawTabs();

  async function load() {
    content.replaceChildren(h('div', { class: 'muted', style: 'padding:12px', text: 'Reading...' }));
    try {
      if (tab === 'fired') await drawFired();
      else if (tab === 'rules') await drawRules();
      else if (tab === 'contacts') await drawContacts();
      else if (tab === 'policies') await drawPolicies();
      else await drawSilences();
    } catch (e) { content.replaceChildren(card('', empty('This could not be read', e.message))); }
  }

  // ---------------------------------------------------------------- alerts
  let state = remembered('fleetwarden.alertsState', 'fired');
  let hours = remembered('fleetwarden.alertsRange', 168);
  let groupBy = remembered('fleetwarden.alertsGroup', 'rule');
  const setState = (s) => { state = s; remember('fleetwarden.alertsState', s); drawFired(); };
  async function drawFired() {
    const res = await v1.alerts({ ...(server ? { server: server.name } : {}), ...(state === 'all' ? (hours ? { hours } : {}) : { state: 'fired' }) });
    const list = state === 'pending' ? res.pending : state === 'fired' ? res.alerts : [...res.pending, ...res.alerts];
    const mayAck = (a) => store.can('alerts.respond', (store.servers || []).find((s) => s.name === a.server) || server);
    const firingNow = state === 'fired' ? res.alerts : [];
    const bySev = [0, 1, 2, 3, 4].map((s) => [s, firingNow.filter((a) => a.severity === s).length]).filter(([, n]) => n);
    const silenced = firingNow.filter((a) => a.silenced).length;
    const tile = (cls, on, n, label, onclick) => h('button', { type: 'button', class: `al-tile ${cls}${on ? ' on' : ''}`, onclick }, h('b', { text: n }), h('span', { text: label }));
    const sum = h('div', { class: 'al-sum' },
      tile(res.firing ? 'bad' : 'ok', state === 'fired', String(res.firing), 'Firing', () => setState('fired')),
      tile(res.pending.length ? 'warn' : '', state === 'pending', String(res.pending.length), 'Pending', () => setState('pending')),
      tile('', state === 'all', '⟲', 'History', () => setState('all')),
      h('div', { class: 'al-sev' }, bySev.map(([s, n]) => h('span', { class: `chip ${SEV_CLASS[s]}`, text: `${n} ${SEV_WORD[s]}` })),
        silenced ? h('span', { class: 'chip', text: `${silenced} silenced` }) : null));
    const groupSel = h('select', { 'aria-label': 'Group by', onchange: (e) => { groupBy = e.target.value; remember('fleetwarden.alertsGroup', groupBy); drawFired(); } },
      [['rule', 'Group by rule'], ['server', 'Group by server'], ['severity', 'Group by severity'], ['', 'No grouping']].map(([v, t]) => h('option', { value: v, text: t, selected: v === groupBy })));
    const tools = h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' }, groupSel,
      state === 'all' ? segPicker([[24, '24 hours'], [168, '7 days'], [720, '30 days'], [2160, '90 days'], [0, 'All']], hours,
        (v) => { hours = v; remember('fleetwarden.alertsRange', v); drawFired(); }, 'Alert history period', true) : null);
    const showRule = groupBy !== 'rule'; const showServer = !server && groupBy !== 'server';
    const stateChip = (a) => {
      if (a.state === 'pending') return h('span', { class: 'chip warn', text: a.fires_at <= Date.now() / 1000 ? 'Pending, fires at the next sample' : `Pending, fires at ${clock(a.fires_at)}` });
      if (a.state === 'fired') return h('span', { class: `chip ${a.silenced ? '' : 'bad'}`, text: a.silenced ? 'Firing (silenced)' : 'Firing' });
      return h('span', { class: 'chip ok', text: 'Resolved' });
    };
    const row = (a) => h('tr', {},
      h('td', {}, sevChip(a.severity, a.severity_label)),
      h('td', {}, stateChip(a)),
      showRule ? h('td', { text: a.rule_name }) : null,
      showServer ? h('td', {}, h('a', { href: `#/servers/${encodeURIComponent(a.server)}/alerts`, text: a.server })) : null,
      h('td', { style: 'white-space:normal', text: a.condition }),
      h('td', { class: 'mono', text: a.state === 'resolved' && a.resolved_value != null ? `${formatValue(a.value, a.unit)} → ${formatValue(a.resolved_value, a.unit)}` : formatValue(a.value, a.unit) }),
      h('td', { text: relTime(a.fired_at), title: new Date(a.fired_at * 1000).toLocaleString() }),
      h('td', { text: a.resolved_at ? relTime(a.resolved_at) : '-' }),
      h('td', { class: 'nowrap' }, a.state === 'pending' ? null : a.acknowledged_by ? h('span', { class: 'muted', text: `seen by ${a.acknowledged_by}` })
        : a.state === 'fired' && mayAck(a) ? [h('button', { class: 'linkbtn', type: 'button', text: 'Acknowledge', title: 'Stops repeated notifications for this alert', onclick: async () => {
          try { await v1.acknowledgeAlert(a.id); drawFired(); } catch (e) { toast(e.message, 'bad'); }
        } }), h('button', { class: 'linkbtn', type: 'button', text: 'Silence', style: 'margin-left:8px', onclick: () => silenceDialog({ servers: [a.server], rules: [a.rule_id] }) })] : null,
      a.notify_error ? h('div', { class: 'muted small', title: a.notify_error, text: 'notification failed' }) : null));
    const head = () => h('thead', {}, h('tr', {}, ['Severity', 'State', showRule ? 'Rule' : null, showServer ? 'Server' : null, 'Condition', 'Value', 'Since', 'Resolved', '']
      .filter((x) => x !== null).map((t) => h('th', { text: t }))));
    let bodyEl;
    if (!list.length) {
      bodyEl = card('', empty(state === 'fired' ? 'No alert is firing' : state === 'pending' ? 'Nothing is pending' : 'No alerts in this period',
        'Alerts appear here when a rule\'s condition is met. Rules are on the "Alert rules" tab.'));
    } else if (!groupBy) {
      bodyEl = card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, head(), h('tbody', {}, list.map(row)))));
    } else {
      const key = (a) => (groupBy === 'rule' ? a.rule_name : groupBy === 'server' ? a.server : `${a.severity} - ${a.severity_label}`);
      const groups = new Map();
      list.forEach((a) => { if (!groups.has(key(a))) groups.set(key(a), []); groups.get(key(a)).push(a); });
      const sorted = [...groups.entries()].sort((x, y) => Math.min(...x[1].map((a) => a.severity)) - Math.min(...y[1].map((a) => a.severity)) || y[1].length - x[1].length);
      bodyEl = h('div', { class: 'al-groups' }, sorted.map(([k, items]) => {
        const nf = items.filter((a) => a.state === 'fired').length;
        return h('details', { class: 'card al-group', open: true },
          h('summary', {}, h('span', { class: `dot ${nf ? 'bad' : items.some((a) => a.state === 'pending') ? 'warn' : 'ready'}` }), h('b', { text: k }),
            h('span', { class: 'muted', text: `${items.length} alert${items.length === 1 ? '' : 's'}${nf && state !== 'fired' ? ` · ${nf} firing` : ''}` })),
          h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, head(), h('tbody', {}, items.map(row)))));
      }));
    }
    content.replaceChildren(sum, tools, bodyEl);
  }

  // ---------------------------------------------------------------- rules
  let view = remembered('fleetwarden.rulesView', 'rules');
  let ruleQ = '';
  async function drawRules() {
    const [data, cat] = await Promise.all([v1.alertRules(server ? server.name : ''), catalog()]);
    const mayHere = server ? store.can('alerts.manage', server) : data.may_manage_fleet;
    const family = server && server.engine ? server.engine.family : null;
    const metrics = cat.filter((m) => !family || !m.families || m.families.includes(family));
    const reload = () => drawRules();
    const search = h('input', { type: 'search', placeholder: 'Find a rule or metric', value: ruleQ, 'aria-label': 'Find', oninput: (e) => { ruleQ = e.target.value.trim().toLowerCase(); paint(); } });
    const tools = h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
      mayHere ? h('button', { class: 'btn primary', type: 'button', text: 'New alert rule', onclick: () => openRuleDialog({ store, server, onDone: reload }) }) : null,
      mayHere ? h('button', { class: 'btn', type: 'button', text: 'Recommended rules', onclick: () => recommendedDialog(data, metrics, reload) }) : null,
      segPicker([['rules', 'By rule'], ['metrics', 'By metric']], view, (v) => { view = v; remember('fleetwarden.rulesView', v); paint(); }, 'Show rules', true),
      search, h('span', { class: 'muted small', text: 'Checked after every sample the portal takes.' }));
    const list = h('div');
    const stateOf = (r) => (!r.enabled ? ['', 'Off'] : r.firing.length ? ['bad', server ? 'Firing' : `Firing (${r.firing.length})`] : r.pending.length ? ['warn', 'Pending'] : ['ok', 'Normal']);
    const ruleRow = (r) => {
      const [cls, label] = stateOf(r);
      return h('tr', {},
        h('td', {}, h('span', { class: `chip ${cls}`, text: label })),
        h('td', {}, h('div', { style: 'font-weight:600', text: r.name }), h('div', { class: 'muted small', text: r.metric_label })),
        h('td', { text: r.scope_label }),
        h('td', { style: 'white-space:normal', text: r.condition }),
        h('td', {}, sevChip(r.severity, r.severity_label)),
        h('td', { class: 'small', text: r.contact_name || 'By policies' }),
        server ? null : h('td', { style: 'white-space:normal', text: r.firing.join(', ') }),
        h('td', {}, h('input', { type: 'checkbox', checked: r.enabled, disabled: !r.may_manage, 'aria-label': 'Rule on', title: 'Rule on', onchange: async (e) => {
          try { await v1.updateAlertRule(r.id, { enabled: e.target.checked }); toast(e.target.checked ? 'Rule on.' : 'Rule off.', 'ok'); reload(); } catch (err) { toast(err.message, 'bad'); reload(); }
        } })),
        h('td', { class: 'nowrap' }, r.may_manage ? [
          h('button', { class: 'linkbtn', type: 'button', text: 'Edit', onclick: () => openRuleDialog({ store, server, rule: r, onDone: reload }) }),
          h('button', { class: 'linkbtn', type: 'button', text: 'Test', style: 'margin-left:8px', title: 'Send a test notification where this rule\'s alerts go', onclick: async () => {
            try { const res = await v1.testAlertRule(r.id); toast(`Test sent to ${res.sent_to.join(', ')}.`, 'ok'); } catch (e) { toast(e.message, 'bad', 9000); }
          } }),
          h('button', { class: 'linkbtn', type: 'button', text: 'Delete', style: 'margin-left:8px', onclick: async () => {
            if (!(await confirmDialog({ title: `Delete "${r.name}"?`, message: 'Its open alerts end. The history stays.', confirmLabel: 'Delete', danger: true }))) return;
            try { await v1.deleteAlertRule(r.id); toast('Rule deleted.', 'ok'); reload(); } catch (e) { toast(e.message, 'bad'); }
          } })] : null));
    };
    const head = () => h('thead', {}, h('tr', {}, ['State', 'Rule', 'Watches', 'Condition', 'Severity', 'Send to', server ? null : 'Firing on', 'On', '']
      .filter((x) => x !== null).map((t) => h('th', { text: t }))));
    function paint() {
      const match = (r) => !ruleQ || `${r.name} ${r.metric_label} ${r.scope_label}`.toLowerCase().includes(ruleQ);
      if (view === 'rules') {
        const rows = data.rules.filter(match);
        const groups = [...new Set(rows.map((r) => r.metric_group || 'Other'))];
        list.replaceChildren(rows.length ? h('div', { class: 'al-groups' }, groups.map((g) => {
          const items = rows.filter((r) => (r.metric_group || 'Other') === g).sort((a, b) => a.severity - b.severity || a.name.localeCompare(b.name));
          const nf = items.filter((r) => r.firing.length).length;
          const np = items.filter((r) => !r.firing.length && r.pending.length).length;
          return h('details', { class: 'card al-group', open: true }, h('summary', {}, h('span', { class: `dot ${nf ? 'bad' : np ? 'warn' : 'ready'}` }), h('b', { text: g }),
            h('span', { class: 'muted', text: `${items.length} rule${items.length === 1 ? '' : 's'}${nf ? ` · ${nf} firing` : ''}${np ? ` · ${np} pending` : ''}` })),
          h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, head(), h('tbody', {}, items.map(ruleRow)))));
        })) : card('', empty(data.rules.length ? 'No rule matches' : 'No alert rules', data.rules.length ? 'Change the search.' : 'Add the recommended rules, or a rule of your own.')));
        return;
      }
      // by metric: every metric of the engine, with what watches it - nothing unwatched goes unnoticed
      const byMetric = new Map(metrics.map((m) => [m.key, []]));
      data.rules.forEach((r) => { if (byMetric.has(r.metric)) byMetric.get(r.metric).push(r); });
      const shown = metrics.filter((m) => !ruleQ || `${m.label} ${m.description}`.toLowerCase().includes(ruleQ) || byMetric.get(m.key).some(match));
      const covered = metrics.filter((m) => byMetric.get(m.key).some((r) => r.enabled)).length;
      list.replaceChildren(h('div', { class: 'muted', style: 'margin:0 0 10px', text: `${covered} of ${metrics.length} metrics have an alert rule that is on.` }),
        h('div', { class: 'al-groups' }, [...new Set(shown.map((m) => m.group))].map((g) => h('details', { class: 'card al-group', open: true },
          h('summary', {}, h('b', { text: g }), h('span', { class: 'muted', text: `${shown.filter((m) => m.group === g && byMetric.get(m.key).length).length} of ${shown.filter((m) => m.group === g).length} watched` })),
          h('div', { class: 'cov-list' }, shown.filter((m) => m.group === g).map((m) => {
            const rs = byMetric.get(m.key);
            const fire = rs.some((r) => r.firing.length); const pend = rs.some((r) => r.pending.length);
            return h('div', { class: 'cov' },
              h('span', { class: `dot ${!rs.length ? 'off' : fire ? 'bad' : pend ? 'warn' : 'ready'}` }),
              h('div', { class: 'grow' }, h('div', { style: 'font-weight:600', text: m.label }), h('div', { class: 'muted small', text: m.description }),
                rs.length ? h('div', { class: 'cov-rules' }, rs.map((r) => h('button', { type: 'button', class: `chip ${r.firing.length ? 'bad' : r.pending.length ? 'warn' : ''}${r.enabled ? '' : ' off'}`,
                  title: `${r.name}: ${r.condition} · ${r.scope_label}${r.enabled ? '' : ' (off)'}`, text: `${r.operator} ${m.unit === 'state' ? r.threshold : formatValue(r.threshold, m.unit)} · ${r.severity_label}`,
                  onclick: () => { if (r.may_manage) openRuleDialog({ store, server, rule: r, onDone: reload }); } }))) : null),
              mayHere ? h('button', { class: 'btn sm', type: 'button', text: rs.length ? 'Add another' : 'Add rule',
                onclick: () => openRuleDialog({ store, server, preset: { metric: m.key, name: m.label }, onDone: reload }) }) : null);
          }))))));
    }
    content.replaceChildren(tools, list);
    paint();
  }

  function recommendedDialog(data, metrics, done) {
    const target = server ? server.name : '*';
    const have = new Set(data.rules.filter((r) => r.server === target).map((r) => `${r.metric}|${Number(r.threshold)}|${r.operator}`));
    const known = new Set(metrics.map((m) => m.key));
    const recs = data.recommended.filter((r) => known.has(r.metric));
    const meta = (k) => metrics.find((m) => m.key === k) || { label: k, unit: '' };
    const boxes = recs.map((r) => {
      const exists = have.has(`${r.metric}|${Number(r.threshold)}|${r.operator}`);
      return [r, h('input', { type: 'checkbox', checked: !exists, disabled: exists })];
    });
    dialog({
      title: 'Recommended alert rules', wide: true,
      body: h('div', {},
        h('p', { class: 'muted', style: 'margin-top:0', text: 'Starting points from DBA practice: alert on symptoms and leading indicators, with a warning before the critical level. '
          + `They are added for ${server ? server.name : 'every server'}. Rules that exist already are not added twice.` }),
        h('div', { class: 'rec-list' }, boxes.map(([r, box]) => h('label', { class: 'pick rec-row' }, box,
          h('span', { class: `chip ${SEV_CLASS[r.severity]}`, text: data.severities[r.severity] }), h('b', { text: r.name }),
          h('span', { class: 'muted', text: ` ${(AGGS[r.aggregation] || r.aggregation).toLowerCase()} ${meta(r.metric).label.toLowerCase()} ${r.operator} ${thr(r.threshold, meta(r.metric).unit)} over ${mins(r.window_minutes)}${r.for_minutes ? `, for ${mins(r.for_minutes)}` : ''}` }),
          box.disabled ? h('span', { class: 'muted small', text: ' (already there)' }) : null)))),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Add the chosen rules', onclick: async () => {
          let made = 0;
          for (const [r, box] of boxes) {
            if (!box.checked || box.disabled) continue;
            try { await v1.createAlertRule({ ...r, server: target }); made += 1; } catch (e) { toast(`${r.name}: ${e.message}`, 'bad'); break; }
          }
          toast(made ? `${made} rule${made === 1 ? '' : 's'} added.` : 'Nothing was added.', 'ok'); close(); done();
        } })],
    });
  }

  // ---------------------------------------------------------------- contact points
  async function drawContacts() {
    const data = await v1.alertContacts();
    const summary = (c) => (c.type === 'email' ? c.settings.addresses : c.type === 'telegram' ? `chat ${c.settings.chat_id}` : c.secrets_set.length ? 'address saved (hidden)' : '');
    const smtp = data.smtp;
    content.replaceChildren(
      h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
        data.may_manage ? h('button', { class: 'btn primary', type: 'button', text: 'New contact point', onclick: () => contactDialog(null, data) }) : null,
        data.may_manage ? h('a', { class: 'btn', href: '#/email', text: 'Email server' }) : null,
        h('span', { class: 'muted small', text: smtp.host ? `Email goes through ${smtp.host}:${smtp.port} from ${smtp.from_address}.` : 'No email server is set (only email contact points need one).' }),
        smtp.host && smtp.last ? (smtp.last.ok
          ? h('span', { class: 'chip ok', title: new Date(smtp.last.at * 1000).toLocaleString(), text: `Last email sent ${relTime(smtp.last.at)}` })
          : h('div', { class: 'banner bad', style: 'flex-basis:100%;margin:0' }, icon('warn'), h('div', {},
            h('b', { text: `The last email could not be sent (${relTime(smtp.last.at)}): ` }), `${smtp.last.error}. `,
            'Password reset links, invitations and alerts by email do not arrive until this works. Fix it under Email server, then press "Save and send me a test".'))) : null),
      data.contacts.length ? h('div', { class: 'cp-grid' }, data.contacts.map((c) => h('section', { class: 'card cp' },
        h('div', { class: 'cp-hd' }, h('span', { class: `cp-ic t-${c.type}`, text: c.type_label.slice(0, 1) }), h('div', { class: 'grow' }, h('b', { text: c.name }), h('div', { class: 'muted small', text: c.type_label })),
          c.last_sent_at ? h('span', { class: `chip ${c.last_error ? 'bad' : 'ok'}`, title: c.last_error || '', text: c.last_error ? 'Last send failed' : `Sent ${relTime(c.last_sent_at)}` }) : h('span', { class: 'chip', text: 'Nothing sent yet' })),
        h('div', { class: 'cp-bd' }, h('div', { class: 'small', style: 'word-break:break-all', text: summary(c) }),
          h('div', { class: 'muted small', text: c.used_by.length ? `Used by ${c.used_by.join(', ')}` : 'Not used by a policy or rule yet.' }),
          c.send_resolved ? null : h('div', { class: 'muted small', text: 'Resolved alerts are not sent.' }),
          c.last_error ? h('div', { class: 'small bad-text', text: c.last_error }) : null),
        data.may_manage ? h('div', { class: 'cp-ft' },
          h('button', { class: 'linkbtn', type: 'button', text: 'Test', onclick: async () => {
            try { await v1.testAlertContact({ id: c.id }); toast(`A test was sent to ${c.name}.`, 'ok'); drawContacts(); } catch (e) { toast(e.message, 'bad', 9000); drawContacts(); }
          } }),
          h('button', { class: 'linkbtn', type: 'button', text: 'Edit', onclick: () => contactDialog(c, data) }),
          h('button', { class: 'linkbtn', type: 'button', text: 'Delete', onclick: async () => {
            if (!(await confirmDialog({ title: `Delete "${c.name}"?`, message: 'Nothing is sent to it any more.', confirmLabel: 'Delete', danger: true }))) return;
            try { await v1.deleteAlertContact(c.id); toast('Contact point deleted.', 'ok'); drawContacts(); } catch (e) { toast(e.message, 'bad', 9000); }
          } })) : null)))
        : card('', empty('No contact points', 'A contact point is where alert notifications go: an email list, a chat channel, PagerDuty or any webhook.')));
  }

  function contactDialog(c, data) {
    const name = h('input', { type: 'text', value: c ? c.name : '', 'aria-label': 'Name', placeholder: 'For example: DBA on-call' });
    let type = c ? c.type : 'email';
    const typePick = h('div', { class: 'cp-types', role: 'radiogroup', 'aria-label': 'Kind' });
    const fieldsHost = h('div', { class: 'formgrid' });
    const resolved = h('input', { type: 'checkbox', checked: c ? c.send_resolved : true });
    const inputs = {};
    const err = h('div', { class: 'banner bad', hidden: true });
    function drawTypes() {
      typePick.replaceChildren(...data.types.map((t) => h('button', { type: 'button', role: 'radio', 'aria-checked': String(t.type === type), class: `cp-type${t.type === type ? ' on' : ''}`,
        onclick: () => { type = t.type; drawTypes(); drawFields(); } }, h('span', { class: `cp-ic t-${t.type}`, text: t.label.slice(0, 1) }), t.label)));
    }
    function drawFields() {
      const t = data.types.find((x) => x.type === type);
      Object.keys(inputs).forEach((k) => delete inputs[k]);
      const same = c && c.type === type;
      fieldsHost.replaceChildren(...t.fields.map((f) => {
        const saved = same && f.kind === 'secret' && c.secrets_set.includes(f.key);
        const input = f.key === 'addresses' ? h('textarea', { rows: 2, 'aria-label': f.label, placeholder: 'dba@example.com, oncall@example.com' }, same ? c.settings[f.key] || '' : '')
          : h('input', { type: f.kind === 'secret' ? 'password' : 'text', autocomplete: 'off', 'aria-label': f.label,
            value: f.kind !== 'secret' && same ? c.settings[f.key] || '' : '', placeholder: saved ? 'Saved - leave empty to keep' : '' });
        inputs[f.key] = input;
        return field(f.label + (f.required ? '' : ' (optional)'), input, f.hint ? hint(f.hint) : null);
      }), ...(type === 'email' && !data.smtp.host ? [h('div', { class: 'banner info' }, icon('info'), h('div', { text: 'Set the email server as well (button "Email server" on the Contact points tab).' }))] : []));
    }
    drawTypes(); drawFields();
    const collect = () => ({ name: name.value.trim(), type, send_resolved: resolved.checked,
      settings: Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()])) });
    const fail = (e) => { err.replaceChildren(icon('warn'), h('div', { text: e.message })); err.hidden = false; };
    dialog({
      title: c ? 'Edit contact point' : 'New contact point', wide: true,
      body: h('div', {}, err, field('Name', name), field('Kind', typePick), fieldsHost,
        h('label', { class: 'pick', style: 'margin-top:8px' }, resolved, h('span', { text: 'Also send when an alert is resolved' }))),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn', text: 'Send a test', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true;
          try { await v1.testAlertContact({ ...collect(), id: c ? c.id : undefined, name: name.value.trim() || 'test' }); toast('Test sent. Check that it arrived.', 'ok'); err.hidden = true; } catch (x) { fail(x); }
          btn.disabled = false;
        } }),
        h('button', { class: 'btn primary', text: c ? 'Save' : 'Create', onclick: async () => {
          try {
            if (c) await v1.updateAlertContact(c.id, collect()); else await v1.createAlertContact(collect());
            toast(c ? 'Contact point saved.' : 'Contact point created.', 'ok'); close(); drawContacts();
          } catch (x) { fail(x); }
        } })],
    });
  }

  // ---------------------------------------------------------------- notification policies
  async function drawPolicies() {
    const data = await v1.alertPolicies();
    const pol = JSON.parse(JSON.stringify(data.policies));
    const cname = (id) => (data.contacts.find((c) => c.id === id) || {}).name || 'a deleted contact point';
    const saveBtn = h('button', { class: 'btn primary', type: 'button', text: 'Save policies', disabled: true, onclick: async () => {
      try { await v1.saveAlertPolicies(pol); toast('Notification policies saved.', 'ok'); drawPolicies(); } catch (e) { toast(e.message, 'bad', 9000); }
    } });
    const mark = () => { saveBtn.disabled = false; saveBtn.textContent = 'Save policies (changed)'; paint(); };
    const list = h('div');
    const matchText = (m = {}) => {
      const parts = [];
      if (m.severities && m.severities.length) parts.push(`severity is ${m.severities.map((s) => String(data.severities[s] || s).toLowerCase()).join(' or ')}`);
      if (m.servers && m.servers.length) parts.push(`server is ${m.servers.join(' or ')}`);
      if (m.groups && m.groups.length) parts.push(`server is in ${m.groups.map((g) => (data.groups.find((x) => x.id === g) || {}).name || 'a deleted group').join(' or ')}`);
      if (m.engines && m.engines.length) parts.push(`engine is ${m.engines.map((e) => (data.engines.find((x) => x.id === e) || {}).name || e).join(' or ')}`);
      if (m.rules && m.rules.length) parts.push(`rule is ${m.rules.map((r) => (data.rules.find((x) => x.id === r) || {}).name || 'a deleted rule').join(' or ')}`);
      return parts.length ? parts.join(', and ') : 'any alert';
    };
    const timing = (p) => `messages grouped for ${p.group_wait} s · ${p.repeat_hours ? `repeated every ${p.repeat_hours} h until acknowledged` : 'not repeated'}`;
    function paint() {
      const d = pol.default;
      list.replaceChildren(h('div', { class: 'pol-flow' },
        pol.routes.map((r, i) => h('section', { class: `card pol${r.mute ? ' mute' : ''}` },
          h('div', { class: 'pol-n', text: String(i + 1) }),
          h('div', { class: 'grow' }, h('b', { text: r.name }),
            h('div', { class: 'small' }, h('span', { class: 'muted', text: 'When ' }), matchText(r.match)),
            h('div', { class: 'small' }, h('span', { class: 'muted', text: r.mute ? 'Then ' : 'Send to ' }), r.mute ? 'send nothing (muted)' : r.contacts.map(cname).join(', ')),
            h('div', { class: 'muted small', text: `${r.continue ? 'Then keep matching the policies below' : 'Then stop'} · ${timing(r)}` })),
          data.may_manage ? h('div', { class: 'pol-acts' },
            h('button', { class: 'linkbtn', type: 'button', text: '↑', title: 'Move up', 'aria-label': 'Move up', disabled: i === 0, onclick: () => { [pol.routes[i - 1], pol.routes[i]] = [pol.routes[i], pol.routes[i - 1]]; mark(); } }),
            h('button', { class: 'linkbtn', type: 'button', text: '↓', title: 'Move down', 'aria-label': 'Move down', disabled: i === pol.routes.length - 1, onclick: () => { [pol.routes[i + 1], pol.routes[i]] = [pol.routes[i], pol.routes[i + 1]]; mark(); } }),
            h('button', { class: 'linkbtn', type: 'button', text: 'Edit', onclick: () => policyDialog(r, data, (x) => { pol.routes[i] = x; mark(); }) }),
            h('button', { class: 'linkbtn', type: 'button', text: 'Delete', onclick: () => { pol.routes.splice(i, 1); mark(); } })) : null)),
        h('section', { class: 'card pol default' },
          h('div', { class: 'pol-n', text: '★' }),
          h('div', { class: 'grow' }, h('b', { text: 'Default policy' }),
            h('div', { class: 'small' }, h('span', { class: 'muted', text: 'Every alert no policy above took: send to ' }),
              d.contacts.length ? d.contacts.map(cname).join(', ') : h('span', { class: 'bad-text', text: 'nobody yet (choose a contact point)' })),
            h('div', { class: 'muted small', text: timing(d) })),
          data.may_manage ? h('div', { class: 'pol-acts' }, h('button', { class: 'linkbtn', type: 'button', text: 'Edit', onclick: () => policyDialog({ ...d, name: 'Default policy', isDefault: true }, data, (x) => {
            pol.default = { contacts: x.contacts, group_wait: x.group_wait, repeat_hours: x.repeat_hours }; mark();
          }) })) : null)));
    }
    content.replaceChildren(
      h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
        data.may_manage ? h('button', { class: 'btn', type: 'button', text: 'Add policy', onclick: () => policyDialog(null, data, (x) => { pol.routes.push(x); mark(); }) }) : null,
        data.may_manage ? saveBtn : null,
        h('span', { class: 'muted small', text: 'Each alert goes down the policies in order; the first that matches decides, unless it says to keep matching. A rule can also name its own contact point.' })),
      ...(data.contacts.length ? [] : [h('div', { class: 'banner info' }, icon('info'), h('div', { text: 'Create a contact point first (Contact points tab).' }))]),
      list);
    paint();
  }

  function policyDialog(p, data, done) {
    const isDefault = !!(p && p.isDefault);
    const r = p || { name: '', match: {}, contacts: [], continue: false, mute: false, group_wait: 30, repeat_hours: 4 };
    const name = h('input', { type: 'text', value: r.name, 'aria-label': 'Name', placeholder: 'For example: Critical to on-call' });
    const m = r.match || {};
    const sev = checkList(Object.entries(data.severities).map(([v, t]) => [Number(v), `${v} - ${t}`]), m.severities, { height: 150 });
    const servers = checkList(data.servers.map((s) => [s, s]), m.servers, { placeholder: 'Find a server', empty: 'No servers yet.' });
    const groups = checkList(data.groups.map((g) => [g.id, g.name]), m.groups, { empty: 'No server groups yet.' });
    const engines = checkList(data.engines.map((e) => [e.id, e.name]), m.engines);
    const rules = checkList(data.rules.map((x) => [x.id, x.name]), m.rules, { placeholder: 'Find a rule', empty: 'No alert rules yet.' });
    const contacts = checkList(data.contacts.map((c) => [c.id, c.name, `(${c.type_label})`]), r.contacts, { empty: 'No contact points yet.' });
    const cont = h('input', { type: 'checkbox', checked: !!r.continue });
    const mute = h('input', { type: 'checkbox', checked: !!r.mute });
    const wait = h('input', { type: 'number', min: 0, max: 600, value: r.group_wait, style: 'width:100px', 'aria-label': 'Group wait' });
    const repeat = h('input', { type: 'number', min: 0, max: 168, step: 'any', value: r.repeat_hours, style: 'width:100px', 'aria-label': 'Repeat interval' });
    const err = h('div', { class: 'banner bad', hidden: true });
    const say = (t) => { err.replaceChildren(icon('warn'), h('div', { text: t })); err.hidden = false; };
    dialog({
      title: isDefault ? 'Default policy' : p ? 'Edit policy' : 'New policy', wide: true,
      body: h('div', {}, err, isDefault ? null : field('Name', name),
        isDefault ? null : h('div', { class: 'pol-match' }, h('h3', { text: 'When the alert matches (every part filled in; an empty part matches anything)' }),
          h('div', { class: 'pol-cols' }, field('Severity', sev), field('Servers', servers), field('Server groups', groups), field('Engines', engines), field('Rules', rules))),
        h('h3', { text: 'Then' }), field('Send to', contacts),
        isDefault ? null : h('label', { class: 'pick' }, mute, h('span', { text: 'Send nothing (mute the matching alerts)' })),
        isDefault ? null : h('label', { class: 'pick' }, cont, h('span', { text: 'Keep matching the policies below as well' })),
        h('div', { style: 'display:flex;gap:16px;flex-wrap:wrap;margin-top:8px' },
          field('Group wait (seconds)', wait, hint('Alerts within this time go out in one message.')),
          field('Repeat every (hours)', repeat, hint('A firing alert nobody acknowledged is sent again. 0 = never.')))),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Done', onclick: () => {
          const x = { ...(p && !isDefault ? p : {}), name: isDefault ? 'Default policy' : name.value.trim(), contacts: contacts.value(), continue: cont.checked, mute: mute.checked,
            group_wait: Number(wait.value), repeat_hours: Number(repeat.value),
            match: { severities: sev.value(), servers: servers.value(), groups: groups.value(), engines: engines.value(), rules: rules.value() } };
          if (!isDefault && !x.name) return say('Give the policy a name.');
          if (!isDefault && !x.mute && !x.contacts.length) return say('Choose a contact point, or make it a policy that sends nothing.');
          done(x); close(); toast('Changed. Press "Save policies" to keep it.', 'info');
        } })],
    });
  }

  // ---------------------------------------------------------------- silences
  async function drawSilences() {
    const data = await v1.alertSilences();
    const when = (ts) => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    content.replaceChildren(
      h('div', { class: 'filters', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
        data.may_manage ? h('button', { class: 'btn primary', type: 'button', text: 'New silence', onclick: () => silenceDialog({}) }) : null,
        h('span', { class: 'muted small', text: 'During a silence, matching alerts still fire and are recorded; nobody is notified.' })),
      data.silences.length ? card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['State', 'Servers', 'Rules', 'From', 'Until', 'Why', 'By', ''].map((t) => h('th', { text: t })))),
        h('tbody', {}, data.silences.map((s) => h('tr', {},
          h('td', {}, h('span', { class: `chip ${s.state === 'active' ? 'warn' : ''}`, text: s.state === 'active' ? 'Active' : s.state === 'pending' ? 'Starts later' : 'Ended' })),
          h('td', { style: 'white-space:normal', text: s.servers.length ? s.servers.join(', ') : 'All servers' }),
          h('td', { style: 'white-space:normal', text: s.rules.length ? s.rule_names.join(', ') : 'All rules' }),
          h('td', { text: when(s.starts) }), h('td', { text: when(s.ends) }), h('td', { style: 'white-space:normal', text: s.comment }), h('td', { text: s.created_by }),
          h('td', {}, s.state !== 'expired' && data.may_manage ? h('button', { class: 'linkbtn', type: 'button', text: 'End now', onclick: async () => {
            try { await v1.endAlertSilence(s.id); toast('Silence ended.', 'ok'); drawSilences(); } catch (e) { toast(e.message, 'bad'); }
          } }) : null)))))))
        : card('', empty('No silences', 'Silence the notifications of some servers or rules, for example during maintenance.')));
  }

  async function silenceDialog({ servers = [], rules = [] }) {
    let data;
    try { data = await v1.alertRules(server ? server.name : ''); } catch (e) { toast(e.message, 'bad'); return; }
    const sv = checkList((store.servers || []).map((s) => [s.name, s.name]), servers.length ? servers : server ? [server.name] : [], { placeholder: 'Find a server', empty: 'No servers yet.' });
    const rl = checkList(data.rules.map((r) => [r.id, r.name]), rules, { placeholder: 'Find a rule', empty: 'No alert rules yet.' });
    let hoursFor = 2;
    const custom = h('input', { type: 'datetime-local', 'aria-label': 'Ends at', hidden: true });
    const dur = segPicker([[1, '1 hour'], [2, '2 hours'], [4, '4 hours'], [24, '1 day'], [168, '1 week'], [0, 'Until...']], hoursFor, (v) => { hoursFor = v; custom.hidden = v !== 0; }, 'How long', true);
    const comment = h('input', { type: 'text', placeholder: 'For example: planned maintenance, change CHG-1234', 'aria-label': 'Why' });
    const err = h('div', { class: 'banner bad', hidden: true });
    dialog({
      title: 'New silence', wide: true,
      body: h('div', {}, err, h('div', { class: 'pol-cols' }, field('Servers (none chosen = all)', sv), field('Rules (none chosen = all)', rl)),
        field('For', h('div', { style: 'display:flex;gap:8px;align-items:center;flex-wrap:wrap' }, dur, custom)), field('Why', comment)),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Silence', onclick: async () => {
          const ends = hoursFor ? Date.now() / 1000 + hoursFor * 3600 : (custom.value ? new Date(custom.value).getTime() / 1000 : 0);
          try {
            await v1.createAlertSilence({ servers: sv.value(), rules: rl.value(), ends, comment: comment.value.trim() });
            toast('Silenced.', 'ok'); close(); if (tab === 'silences' || tab === 'fired') load();
          } catch (e) { err.replaceChildren(icon('warn'), h('div', { text: e.message })); err.hidden = false; }
        } })],
    });
  }

  await load();
}
