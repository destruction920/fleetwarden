// Notifications, like a cloud portal: a bell in the top bar and a panel on the right listing operations
// (start, stop, restart, reload, parameter changes) with their outcome. The technical output of each is one click
// away ("Details"), so the pages themselves only show what is useful. Dismissed items and what was already seen
// are remembered in this browser only.
import { v1 } from './api.js';
import { dialog, h, icon, relTime, toast } from './ui.js';
import { diagnosisBlock } from './layout.js';
import { store } from './store.js';

const KEY = 'fleetwarden_notifications';
let ops = [];
let panel = null; let badge = null; let list = null; let timer = null;
const known = new Map();            // id -> status seen last time (to announce what finished)
const mem = (() => { try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { return {}; } })();
mem.dismissed = mem.dismissed || []; mem.seen = mem.seen || 0;
const save = () => { try { localStorage.setItem(KEY, JSON.stringify({ dismissed: mem.dismissed.slice(-300), seen: mem.seen })); } catch (e) { /* only this browser forgets */ } };

const DB = { start: ['Starting the database', 'Started the database', 'Could not start the database', 'started the database'],
  stop: ['Stopping the database', 'Stopped the database', 'Could not stop the database', 'stopped the database'],
  restart: ['Restarting the database', 'Restarted the database', 'Could not restart the database', 'restarted the database'],
  reload: ['Reloading the configuration', 'Reloaded the configuration', 'Could not reload the configuration', 'reloaded the configuration'] };

export function describe(op) {
  const where = op.servers.filter(Boolean).map((s) => `'${s}'`).join(', ');
  const done = op.status !== 'running'; const ok = op.status === 'success';
  let title; let text;
  if (op.kind === 'check' && op.action === 'updates') {
    const n = op.servers.filter(Boolean).length;
    title = !done ? 'Checking for updates' : ok ? 'Update check finished' : 'Update check failed';
    text = !done ? `Asking the official download sites from ${n} server${n === 1 ? '' : 's'}...` : ok ? 'The Servers list shows what each server can get. Details lists every server.'
      : (op.error || 'see the details');
  } else if (op.kind === 'upgrade' && op.action === 'refresh') {
    title = !done ? 'Refreshing package lists' : ok ? 'Package lists refreshed' : 'Could not refresh the package lists';
    text = !done ? `Downloading the package lists on ${where}...` : ok ? `The package lists on ${where} are up to date.` : `${where}: ${op.error || 'see the details'}`;
  } else if (op.kind === 'upgrade' && (op.action === 'repo' || op.action === 'repo_undo')) {
    const undo = op.action === 'repo_undo';
    title = !done ? (undo ? 'Putting the package sources back' : 'Making a PostgreSQL version available') : ok ? (undo ? 'Package sources put back' : 'PostgreSQL version available')
      : /^Rolled back/.test(op.error || '') ? 'Change undone' : 'Could not change the package sources';
    text = !done ? `Changing the package sources of ${where}...` : ok ? `Done on ${where}. Nothing was installed and nothing restarted.` : `${where}: ${(op.error || 'see the details').replace(/^Rolled back:\s*/, '')}`;
  } else if (op.kind === 'upgrade' && op.action === 'downgrade') {
    title = !done ? 'Going back to an earlier build' : ok ? 'Database downgraded' : /^Rolled back/.test(op.error || '') ? 'Downgrade rolled back' : 'The downgrade failed';
    text = !done ? `Installing the earlier build on ${where} (packages, restart)...` : ok ? `Successfully put the earlier build back on ${where}.`
      : `${where}: ${(op.error || 'see the details').replace(/^Rolled back:\s*/, '')}`;
  } else if (op.kind === 'upgrade') {
    title = !done ? 'Updating the database' : ok ? 'Database updated' : /^Rolled back/.test(op.error || '') ? 'Update rolled back' : 'The update failed';
    text = !done ? `Installing the newer build on ${where} (backup, packages, restart)...` : ok ? `Successfully updated the database on ${where}.`
      : `${where}: ${(op.error || 'see the details').replace(/^Rolled back:\s*/, '')}`;
  } else if (op.kind === 'network') {
    const what = op.action === 'rules' ? 'access rules' : 'account host';
    title = !done ? `Changing the ${what}` : ok ? `Changed the ${what}` : /^Rolled back/.test(op.error || '') ? `The ${what} change was rolled back` : `Could not change the ${what}`;
    text = !done ? `Checking and applying on ${where}...` : ok ? `The new ${what} are in force on ${where}.`.replace('host are', 'host is')
      : `${where}: ${(op.error || 'see the details').replace(/^Rolled back:\s*/, '')}`;
  } else if (op.kind === 'backup' || op.kind === 'backup_verify') {
    const verify = op.kind === 'backup_verify';
    const what = { database: 'database backup', all: 'backup of all databases', cluster: 'full cluster backup' }[op.action] || 'backup';
    title = verify ? (!done ? 'Checking a backup' : ok ? 'Backup checked' : 'Backup check found a problem') : (!done ? `Taking a ${what}` : ok ? `Took a ${what}` : `The ${what} failed`);
    text = verify ? (!done ? `Checking a backup of ${where}...` : ok ? `The backup of ${where} is intact and readable.` : `A backup of ${where}: ${op.error || 'see the details'}`)
      : (!done ? `Taking a ${what} of ${where}...` : ok ? `Successfully took a ${what} of ${where}.` : `The ${what} of ${where} failed: ${op.error || 'see the details'}`);
  } else if (op.kind === 'set_params') {
    title = !done ? 'Saving server parameters' : ok ? 'Saved server parameters' : 'Could not save server parameters';
    const how = { reload: 'and reloaded the configuration', restart: 'and restarted the database' }[op.action] || '(they apply after a reload or restart)';
    text = !done ? `Saving parameters on ${where}...` : ok ? `Successfully saved parameters on ${where} ${how}.` : `Saving parameters on ${where} failed: ${op.error || 'see the details'}`;
    if (done && !ok && /^Rolled back/.test(op.error || '')) {
      title = 'Parameter change rolled back';
      text = `${where}: ${op.error.replace(/^Rolled back:\s*/, '')}`;
    }
  } else {
    const t = DB[op.action] || [`Running ${op.action}`, `Finished ${op.action}`, `${op.action} failed`, op.action];
    title = !done ? t[0] : ok ? t[1] : t[2];
    text = !done ? `${t[0]} on ${where}...` : ok ? `Successfully ${t[3]} on ${where}.` : `${t[2]} on ${where}: ${op.error || 'see the details'}`;
  }
  if (op.user && store.user && op.user !== store.user.username) text += ` By ${op.user}.`;
  return { title, text };
}

export async function showDetails(id) {
  let op;
  try { op = (await v1.operation(id)).operation; } catch (e) { toast(e.message, 'bad'); return; }
  // while the operation runs, the window follows it: new log lines appear as they come (kept scrolled to the end
  // unless the person scrolled up to read)
  const para = h('p', { style: 'margin-top:0' });
  const diag = h('div');
  const meta = h('div', { class: 'muted', style: 'margin:10px 0 4px' });
  const live = h('span', { class: 'live-dot', hidden: true }, h('span', { class: 'spin' }), ' Live');
  const pre = h('pre', { class: 'mono oplog', style: 'max-height:55vh' });
  let timer = null; let titleEl = null;
  const paint = () => {
    const { title, text } = describe(op);
    if (titleEl) titleEl.textContent = title;
    para.textContent = text;
    diag.replaceChildren(...(op.status === 'failed' && op.diagnosis ? [diagnosisBlock(op.diagnosis)] : []));
    meta.textContent = `Started ${new Date(op.started_at * 1000).toLocaleString()}${op.finished_at ? `, took ${Math.max(1, Math.round(op.finished_at - op.started_at))} s` : ''}${op.user ? ` by ${op.user}` : ''}`;
    const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    pre.textContent = (op.output || []).join('\n') || (op.status === 'running' ? 'Starting...' : 'No output.');
    if (atEnd) pre.scrollTop = pre.scrollHeight;
    live.hidden = op.status !== 'running';
  };
  const follow = async () => {
    if (!pre.isConnected) return;
    try { op = (await v1.operation(id)).operation; paint(); } catch (e) { /* next round */ }
    if (op.status === 'running') timer = setTimeout(follow, 1500);
  };
  dialog({
    wide: true, title: describe(op).title,
    body: h('div', {}, para, diag, h('div', { style: 'display:flex;justify-content:space-between;align-items:center' }, meta, live), pre),
    actions: (close) => [h('button', { class: 'btn primary', text: 'Close', onclick: () => { clearTimeout(timer); close(); } })],
  });
  titleEl = pre.closest('.dialog') && pre.closest('.dialog').querySelector('h2');
  paint();
  pre.scrollTop = pre.scrollHeight;
  if (op.status === 'running') timer = setTimeout(follow, 1500);
}

function item(op) {
  const { title, text } = describe(op);
  const st = op.status === 'running' ? 'running' : op.status === 'success' ? 'ok' : 'bad';
  return h('div', { class: `notif ${st}` },
    h('span', { class: 'ic' }, st === 'running' ? h('span', { class: 'spin' }) : icon(st === 'ok' ? 'check' : 'warn', 16)),
    h('div', { class: 'grow' }, h('div', { class: 'ttl', text: title }), h('div', { class: 'txt', text }),
      h('div', { class: 'meta' }, h('button', { class: 'linkbtn', type: 'button', text: 'Details', onclick: () => showDetails(op.id) }),
        h('span', { class: 'muted', text: relTime(op.finished_at || op.started_at) }))),
    op.status === 'running' ? null : h('button', { class: 'iconbtn', type: 'button', title: 'Dismiss', 'aria-label': 'Dismiss', onclick: () => { mem.dismissed.push(op.id); save(); draw(); } }, icon('x', 14)));
}

// alerts that are firing now (metric alerts): always at the top, counted in the badge until resolved
let progress = null; let bellBtn = null;
let firing = []; const seenAlerts = new Set(); let alertsRead = false;
function alertItem(a) {
  return h('div', { class: `notif ${a.severity <= 1 ? 'bad' : 'warn'}` },
    h('span', { class: 'ic' }, icon('bell', 16)),
    h('div', { class: 'grow' }, h('div', { class: 'ttl', text: `Alert: ${a.rule_name}` }), h('div', { class: 'txt', text: `${a.server}: ${a.condition}` }),
      h('div', { class: 'meta' }, h('a', { href: `#/servers/${encodeURIComponent(a.server)}/alerts`, text: 'Open', onclick: () => { panel.hidden = true; } }),
        h('span', { class: 'muted', text: `${a.severity_label}, fired ${relTime(a.fired_at)}` }))));
}

function draw() {
  const shown = ops.filter((o) => !mem.dismissed.includes(o.id));
  const fresh = shown.filter((o) => o.status === 'running' || (o.finished_at || o.started_at) > mem.seen).length + firing.length;
  badge.textContent = fresh ? String(fresh) : ''; badge.hidden = !fresh;
  // something is running: a moving line under the bell (as in the Azure portal), and the bell's tooltip says what
  const running = ops.filter((o) => o.status === 'running');
  if (progress) {
    progress.hidden = !running.length;
    const what = running.slice(0, 3).map((o) => { const on = o.servers.filter(Boolean); return describe(o).title + (on.length === 1 ? ` (${on[0]})` : on.length ? ` (${on.length} servers)` : ''); }).join('; ') + (running.length > 3 ? `; and ${running.length - 3} more` : '');
    bellBtn.title = running.length ? `${running.length} operation${running.length === 1 ? '' : 's'} in progress: ${what}` : 'Notifications';
  }
  if (!list) return;
  const items = [...firing.map(alertItem), ...shown.map(item)];
  list.replaceChildren(...(items.length ? items : [h('div', { class: 'muted', style: 'padding:24px 18px', text: 'No notifications.' })]));
}

async function readAlerts() {
  try {
    firing = (await v1.alerts({ state: 'fired', limit: 50 })).alerts;
    for (const a of firing) {                // a new alert while the portal is open: say so once
      if (alertsRead && !seenAlerts.has(a.id)) toast(`Alert on ${a.server}: ${a.rule_name}`, a.severity <= 1 ? 'bad' : 'warn', 10000);
      seenAlerts.add(a.id);
    }
    alertsRead = true;
  } catch (e) { /* next round */ }
}

async function poll() {
  clearTimeout(timer);
  try {
    ops = (await v1.operations()).operations;
    await readAlerts();
    for (const o of ops) {                // announce operations of this person that just finished
      const before = known.get(o.id);
      if (before === 'running' && o.status !== 'running' && (!o.user || !store.user || o.user === store.user.username)) {
        const { text } = describe(o);
        toast(text, o.status === 'success' ? 'ok' : 'bad', 8000);
      }
      known.set(o.id, o.status);
    }
    draw();
  } catch (e) { /* next round */ }
  const busy = ops.some((o) => o.status === 'running');
  timer = setTimeout(poll, busy || (panel && !panel.hidden) ? 2000 : 15000);
}

// An operation was just started from a page: show it at once and follow it closely.
export function track(op) {
  if (op && !ops.some((o) => o.id === op.id)) ops.unshift({ ...op, output: undefined });
  if (op) known.set(op.id, 'running');
  draw(); clearTimeout(timer); timer = setTimeout(poll, 1000);
}

function open() {
  panel.hidden = false;
  mem.seen = Date.now() / 1000; save(); draw();
  poll();
}

export function buildBell() {
  badge = h('span', { class: 'bell-badge', hidden: true });
  progress = h('span', { class: 'bell-progress', hidden: true, 'aria-hidden': 'true' }, h('i'), h('i'), h('i'));
  list = h('div', { class: 'notif-list' });
  panel = h('aside', { class: 'notif-panel', hidden: true, 'aria-label': 'Notifications' },
    h('div', { class: 'notif-head' }, h('strong', { text: 'Notifications' }),
      h('button', { class: 'iconbtn', type: 'button', 'aria-label': 'Close notifications', onclick: () => { panel.hidden = true; } }, icon('x'))),
    h('div', { class: 'notif-bar' }, h('a', { href: '#/activity', text: 'More events in the activity log →', onclick: () => { panel.hidden = true; } }),
      h('button', { class: 'linkbtn', type: 'button', text: 'Dismiss all', onclick: () => { ops.filter((o) => o.status !== 'running').forEach((o) => mem.dismissed.push(o.id)); save(); draw(); } })),
    list);
  document.body.appendChild(panel);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') panel.hidden = true; });
  poll();
  bellBtn = h('button', { class: 'bell', type: 'button', title: 'Notifications', 'aria-label': 'Notifications',
    onclick: (e) => { e.stopPropagation(); if (panel.hidden) open(); else panel.hidden = true; } }, icon('bell', 18), badge, progress);
  draw();
  return bellBtn;
}
