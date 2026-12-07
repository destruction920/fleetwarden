// Entry point: session, shell (top bar + navigation), router.
import { api, auth, isStale, setNewVersionHandler, setUnauthorizedHandler, v1 } from './api.js';
import { h, icon, mount, state as uiState, toast, setTitle, dialog } from './ui.js';
import { store } from './store.js';
import { renderAuth, renderFinish } from './pages/auth.js';
import { renderAccount } from './pages/account.js';
import { renderHome } from './pages/home.js';
import { renderServers } from './pages/servers.js';
import { renderServer } from './pages/server.js';
import { renderWizard } from './pages/wizard.js';
import { renderActivity } from './pages/activity.js';
import { renderAlerts } from './pages/alerts.js';
import { renderFleetSettings } from './pages/fleet.js';
import { renderEmail } from './pages/email.js';
import { renderHelp } from './pages/help.js';
import { startTour } from './tour.js';
import { renderCredentials } from './pages/credentials.js';
import { renderSqlReader } from './pages/sqlreader.js';
import { renderUsers } from './pages/users.js';
import { buildBell } from './notifications.js';
import { renderFleetActions, renderFleetBoard, renderFleetGroups, renderFleetParameters } from './pages/fleetops.js';
import { buildDock, selection } from './fleetsel.js';
import * as modefx from './modefx.js';
import { EFFECTS, getEffect, setEffect } from './modefx.js';

const app = document.getElementById('app');
let main, navHost, searchBox, shellEl, dockEl, modeSwitch;
let mode = null;                 // 'server' | 'fleet': which menu the shell shows
let turn = null;                 // set when the mode just changed: the next page turns in from that side
let tx = null;                   // the mode switch's animation, waiting for the other mode's page

const ROUTES = [
  [/^#\/home$/, renderHome, 'home'],
  [/^#\/servers$/, renderServers, 'servers'],
  [/^#\/servers\/new$/, renderWizard, 'servers'],
  [/^#\/servers\/([^/]+)(?:\/([a-z-]+))?$/, renderServer, 'servers'],
  [/^#\/activity$/, renderActivity, 'activity'],
  [/^#\/alerts$/, renderAlerts, 'alerts'],
  [/^#\/account$/, renderAccount, 'account'],
  [/^#\/settings$/, renderFleetSettings, 'settings'],
  [/^#\/email$/, renderEmail, 'email'],
  [/^#\/credentials$/, renderCredentials, 'credentials'],
  [/^#\/fleet$/, renderFleetBoard, 'fboard'],
  [/^#\/fleet\/actions$/, renderFleetActions, 'factions'],
  [/^#\/fleet\/parameters$/, renderFleetParameters, 'fparams'],
  [/^#\/fleet\/sql$/, renderSqlReader, 'fsql'],
  [/^#\/fleet\/groups$/, renderFleetGroups, 'fgroups'],
  [/^#\/fleet\/activity$/, renderActivity, 'factivity'],
  [/^#\/fleet\/alerts$/, renderAlerts, 'falerts'],
  [/^#\/users$/, renderUsers, 'users'],
  [/^#\/help(?:\/([a-z0-9-]+))?$/, renderHelp, 'help'],
];

// force: read the whole page again (after a change), also when only its section changes
let forceNext = false;
// Pages kept while the person works elsewhere: a server's page and the fleet pages come back exactly as they were left
// (typed values, previews, results, scroll position) for KEEP_MS after they were left. "Refresh" (force) starts clean.
const KEEP_MS = 15 * 60 * 1000;
const kept = new Map();                     // key -> {el, at, scroll}
const keepKey = (hash) => {
  const s = hash.match(/^#\/servers\/([^/]+)(?:\/[a-z-]+)?$/);
  if (s && s[1] !== 'new') return `server:${decodeURIComponent(s[1])}`;
  return hash.startsWith('#/fleet') ? hash : null;
};
function forget(key) { const k = kept.get(key); if (k) { kept.delete(key); if (k.el.dispose) k.el.dispose(); } }
export function navigate(hash, force = false) { forceNext = force; if (location.hash === hash) route(); else location.hash = hash; }

async function route() {
  if (isStale()) { location.reload(); return; }      // the portal was updated: load the new screens before going on
  if (/^#\/(reset|invite)\//.test(location.hash)) { location.reload(); return; }   // an emailed link opened in a signed-in tab: show its own screen
  document.querySelectorAll('.overlay').forEach((o) => o.remove());   // a dialog belongs to the page it was opened on
  let hash = location.hash || '#/home';
  if (hash === '#/sql') { history.replaceState(null, '', '#/fleet/sql'); hash = '#/fleet/sql'; }     // the SQL reader moved to fleet mode
  setMode(hash.startsWith('#/fleet') ? 'fleet' : 'server', hash);
  const force = forceNext; forceNext = false;
  // another section of the server page that is open: shown in place (sections seen before appear at once)
  const sm = hash.match(/^#\/servers\/([^/]+)(?:\/([a-z-]+))?$/);
  const open = main.firstElementChild && main.firstElementChild.serverPage;
  if (sm && sm[1] !== 'new' && open && !force && open.name === decodeURIComponent(sm[1])) {
    highlight('servers');
    open.show(sm[2] || 'overview');
    main.scrollTop = 0;
    return;
  }
  // the page being left is kept; an old one is let go
  const leaving = main.firstElementChild;
  if (leaving && leaving.dataset && leaving.dataset.keep) {
    if (kept.has(leaving.dataset.keep) && kept.get(leaving.dataset.keep).el !== leaving) forget(leaving.dataset.keep);
    kept.set(leaving.dataset.keep, { el: leaving, at: Date.now(), scroll: main.scrollTop });
  }
  [...kept.entries()].forEach(([k, v]) => { if (Date.now() - v.at > KEEP_MS) forget(k); });
  const key = keepKey(hash);
  if (key && force) forget(key);
  for (const [re, render, navKey] of ROUTES) {
    const m = hash.match(re);
    if (!m) continue;
    highlight(navKey);
    const back = key && kept.get(key);
    if (back) {                                  // as it was left
      kept.delete(key);
      mount(main, back.el);
      main.scrollTop = back.scroll;
      if (back.el.serverPage) { back.el.serverPage.resume(); back.el.serverPage.show((sm && sm[2]) || 'overview'); }
      if (back.el.onShown) back.el.onShown();
      if (tx) { const t = tx; tx = null; modefx.finish(t, main); }
      turn = null;
      return;
    }
    mount(main, h('div', { class: 'page' }, h('div', { class: 'skeleton', style: 'width:40%;height:22px;margin:8px 0 18px' }), h('div', { class: 'skeleton', style: 'height:140px' })));
    try {
      const params = m.slice(1).map((p) => (p ? decodeURIComponent(p) : p));
      const page = await render({ params, navigate, store });
      if (key && page && page.dataset) page.dataset.keep = key;
      mount(main, page);
      main.scrollTop = 0;
      if (tx) { const t = tx; tx = null; modefx.finish(t, main); }
      turn = null;
    } catch (err) {
      mount(main, h('div', { class: 'page' }, h('div', { class: 'banner bad' }, icon('warn'), h('div', {}, h('strong', { text: 'This page could not be loaded. ' }), err.message))));
    }
    return;
  }
  navigate('#/home');
}

function highlight(key) {
  navHost.querySelectorAll('a[data-nav]').forEach((a) => a.classList.toggle('on', a.dataset.nav === key));
}

function navLink(key, href, label, ic) {
  return h('a', { href, 'data-nav': key }, icon(ic, 17), h('span', { text: label }));
}

function currentTheme() {
  return document.documentElement.getAttribute('data-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}
function toggleTheme() {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  try { localStorage.setItem('fleetwarden_theme', next); } catch (e) { /* theme just will not persist */ }
}

function buildSearch() {
  const input = h('input', { type: 'search', placeholder: 'Search servers', 'aria-label': 'Search servers', autocomplete: 'off' });
  const results = h('div', { class: 'search-results', hidden: true });
  const show = () => {
    const q = input.value.trim().toLowerCase();
    if (!q) { results.hidden = true; return; }
    const hits = store.servers.filter((s) => s.name.toLowerCase().includes(q) || s.address.toLowerCase().includes(q)).slice(0, 7);
    mount(results, hits.length
      ? hits.map((s) => h('a', { href: `#/servers/${encodeURIComponent(s.name)}`, onclick: () => { input.value = ''; results.hidden = true; } },
        h('span', { class: `dot ${s.status}` }), h('strong', { text: s.name }), h('span', { class: 'muted', text: s.engine.name })))
      : h('div', { class: 'muted', style: 'padding:12px', text: 'No server matches.' }));
    results.hidden = false;
  };
  input.addEventListener('input', show);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { input.value = ''; results.hidden = true; }
    if (e.key === 'Enter') { const first = results.querySelector('a'); if (first) first.click(); }
  });
  document.addEventListener('click', (e) => { if (!e.target.closest('.search')) results.hidden = true; });
  return h('div', { class: 'search' }, icon('search'), input, results);
}

// One line under the name: what this person may do, in plain words.
function accessText() {
  const a = store.user.access || { fleet: [], anywhere: [] };
  if (a.fleet.includes('users.manage')) return 'Administrator';
  const words = { 'sql.read': 'run read-only SQL', 'params.change': 'change parameters', 'db.control': 'start and stop databases', 'fleet.operate': 'run fleet operations', 'servers.edit': 'manage servers' };
  const can = Object.keys(words).filter((p) => a.anywhere.includes(p)).map((p) => words[p]);
  const where = a.anywhere.some((p) => p !== 'view' && !a.fleet.includes(p)) ? ' (on some servers)' : '';
  return can.length ? `Can view, ${can.join(', ')}${where}` : 'Can view only';
}

// Appearance: this person's own choices, kept in this browser (the animation of the mode switch).
function appearance() {
  let pick = getEffect();
  const list = h('div', { class: 'fx-list', role: 'radiogroup', 'aria-label': 'Mode switch effect' });
  const draw = () => list.replaceChildren(...EFFECTS.map(([k, label, text]) => h('label', { class: `fx-opt${k === pick ? ' on' : ''}` },
    h('input', { type: 'radio', name: 'fx', value: k, checked: k === pick, onchange: () => { pick = k; draw(); } }),
    h('span', {}, h('strong', { text: label }), k === 'zoom' ? h('span', { class: 'chip', style: 'margin-left:8px', text: 'Default' }) : null,
      h('span', { class: 'muted', text: text })))));
  draw();
  dialog({
    title: 'Appearance',
    body: h('div', {}, h('div', { class: 'field-label', style: 'margin-bottom:6px', text: 'When switching between Server and Fleet' }), list,
      matchMedia('(prefers-reduced-motion: reduce)').matches
        ? h('p', { class: 'muted', style: 'margin-bottom:0', text: 'Your system asks for less motion, so no animation is shown.' }) : null),
    actions: (close) => [
      h('button', { class: 'btn', text: 'Try it', onclick: () => { setEffect(pick); close(); switchTo(mode === 'fleet' ? 'server' : 'fleet'); } }),
      h('span', { style: 'flex:1' }),
      h('button', { class: 'btn', text: 'Cancel', onclick: close }),
      h('button', { class: 'btn primary', text: 'Save', onclick: () => { setEffect(pick); close(); toast('Saved for this browser.', 'ok'); } })],
  });
}

function buildUserMenu() {
  const menu = h('div', { class: 'menu', hidden: true });
  const btn = h('button', { class: 'who', 'aria-haspopup': 'true', onclick: (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; } },
    h('span', { class: 'avatar', text: store.user.username.slice(0, 1) }), h('span', { text: store.user.username }));
  mount(menu,
    h('div', { class: 'who-info' }, h('strong', { text: store.user.full_name || store.user.username }),
      store.user.full_name ? h('div', { class: 'muted', text: store.user.username }) : null, h('div', { class: 'muted', text: accessText() })),
    h('button', { onclick: () => { location.hash = '#/account'; } }, icon('user'), 'My account'),
    h('button', { onclick: toggleTheme }, icon('sun'), 'Switch theme'),
    h('button', { onclick: appearance }, icon('settings'), 'Appearance'),
    h('button', { onclick: () => { if (mode !== 'server') switchTo('server'); else if (!/^#\/home/.test(location.hash)) navigate('#/home'); setTimeout(() => startTour(store.user.username), 400); } }, icon('info'), 'Take the tour'),
    h('button', { onclick: async () => { try { await api.post('/logout'); } catch (e) { /* signing out anyway */ } location.reload(); } }, icon('out'), 'Sign out'));
  document.addEventListener('click', () => { menu.hidden = true; });
  return h('div', { class: 'usermenu' }, btn, menu);
}

// Two modes, one switch in the top bar. Server mode: one server at a time (its pages, settings, monitoring).
// Fleet mode: many servers at once - the selection dock at the bottom, and the operations that act on it.
// Each mode remembers where the person was, so switching back returns there. Alt+F switches too.
const ADMIN = () => [
  ['users.manage', 'credentials.manage', 'settings.manage', 'notifications.manage'].some((p) => store.can(p)) ? h('div', { class: 'grp', text: 'Administration' }) : null,
  store.can('users.manage') ? navLink('users', '#/users', 'Users and roles', 'users') : null,
  store.can('credentials.manage') ? navLink('credentials', '#/credentials', 'Credentials', 'key') : null,
  store.can('settings.manage') ? navLink('settings', '#/settings', 'Fleet settings', 'settings') : null,
  store.can('notifications.manage') ? navLink('email', '#/email', 'Email', 'mail') : null];
const HELP = () => h('div', { class: 'nav-help' }, navLink('help', '#/help', 'Help', 'info'));

function navFor(m) {
  if (m === 'fleet') {
    return [
      h('div', { class: 'grp', text: 'Fleet' }),
      navLink('fboard', '#/fleet', 'Board', 'grid'),
      navLink('factions', '#/fleet/actions', 'Actions', 'power'),
      navLink('fparams', '#/fleet/parameters', 'Parameters', 'compare'),
      store.canAnywhere('sql.read') ? navLink('fsql', '#/fleet/sql', 'SQL reader', 'db') : null,
      navLink('fgroups', '#/fleet/groups', 'Groups', 'list'),
      h('div', { class: 'grp', text: 'Monitor' }),
      navLink('falerts', '#/fleet/alerts', 'Alerts', 'bell'),
      navLink('factivity', '#/fleet/activity', 'Activity log', 'list'),
      ...ADMIN(), HELP()];
  }
  return [
    navLink('home', '#/home', 'Home', 'home'),
    h('div', { class: 'grp', text: 'Resources' }),
    navLink('servers', '#/servers', 'Servers', 'server'),
    h('div', { class: 'grp', text: 'Monitor' }),
    navLink('alerts', '#/alerts', 'Alerts', 'bell'),
    navLink('activity', '#/activity', 'Activity log', 'list'),
    ...ADMIN(), HELP()];
}
const LAST = { server: 'fleetwarden.lastServerPage', fleet: 'fleetwarden.lastFleetPage' };
function setMode(m, hash) {
  try { localStorage.setItem(LAST[m], hash); } catch (e) { /* only a convenience */ }
  if (m === mode) return;
  if (mode) turn = m;                       // not on the first page of the visit
  mode = m;
  mount(navHost, ...navFor(m), h('div', { class: 'ver', text: `Version ${store.system ? store.system.version : ''}` }));
  if (turn && getEffect() !== 'none') {     // the menu items settle in one after another
    [...navHost.children].forEach((el, i) => { el.style.setProperty('--i', String(i)); });
    pageTurn(navHost, 'menu');
  }
  shellEl.classList.toggle('fleet-mode', m === 'fleet');
  dockEl.hidden = m !== 'fleet';
  modeSwitch.querySelectorAll('button').forEach((b) => { const on = b.dataset.mode === m; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); });
  modeSwitch.dataset.mode = m;
}
// A short page turn when the mode changes: the page swings in from the side of the mode it comes from (fleet from
// the right, server from the left). Once, about 0.4 s; nothing for people who ask for less motion.
function pageTurn(el, kind) {
  const cls = `turn-${kind}`;
  el.classList.remove('turn-fleet', 'turn-server', 'turn-menu');
  void el.offsetWidth;                      // restart the animation when switching back and forth quickly
  el.classList.add(cls);
  const done = (e) => { if (e.target === el) { el.classList.remove(cls); el.removeEventListener('animationend', done); } };
  el.addEventListener('animationend', done);
  setTimeout(() => el.classList.remove(cls), 1200);
}

function switchTo(m) {
  if (m === mode) return;
  modefx.abandon(tx);
  tx = modefx.begin(main, m, location.hash, modeSwitch.querySelector(`button[data-mode="${m}"]`));
  let to = m === 'fleet' ? '#/fleet' : '#/home';
  try { to = localStorage.getItem(LAST[m]) || to; } catch (e) { /* the start page of the mode */ }
  navigate(to);
}
function buildModeSwitch() {
  const sw = h('div', { class: 'modeswitch', role: 'group', 'aria-label': 'Mode (Alt+F switches)', title: 'Server: one server at a time. Fleet: many servers at once. (Alt+F)' },
    h('span', { class: 'thumb', 'aria-hidden': 'true' }),
    h('button', { type: 'button', 'data-mode': 'server', onclick: () => switchTo('server') }, icon('server', 14), h('span', { text: 'Server' })),
    h('button', { type: 'button', 'data-mode': 'fleet', onclick: () => switchTo('fleet') }, icon('fleet', 14), h('span', { text: 'Fleet' }),
      h('span', { class: 'mode-count', hidden: true })));
  const count = sw.querySelector('.mode-count');
  const showCount = () => { const n = selection.servers(store).length; count.hidden = !n; count.textContent = String(n); };
  selection.onChange(showCount); showCount();
  document.addEventListener('keydown', (e) => { if (e.altKey && (e.key === 'f' || e.key === 'F')) { e.preventDefault(); switchTo(mode === 'fleet' ? 'server' : 'fleet'); } });
  return sw;
}

function buildShell() {
  main = h('main', { class: 'main', id: 'main' });
  navHost = h('nav', { class: 'sidenav', 'aria-label': 'Primary' });
  modeSwitch = buildModeSwitch();
  dockEl = buildDock(store, navigate);
  dockEl.hidden = true;
  const top = h('header', { class: 'topbar' },
    h('a', { class: 'brand', href: '#/home', style: 'color:inherit' }, h('span', { class: 'logo' }, icon('db', 15)), h('span', { class: 'product', text: uiState.productName })),
    modeSwitch, buildSearch(), h('div', { class: 'spacer' }), buildBell(), buildUserMenu());
  shellEl = h('div', { class: 'shell' }, top, navHost, main, dockEl);
  mount(app, shellEl);
}

// signed in: the steps the sign-in policy still asks for (new password, two-factor set-up), then the portal
async function proceed() {
  const st = await auth.status();
  if (!st.logged_in) { location.reload(); return; }
  if (st.needs && st.needs.length) { renderFinish(app, st, proceed); return; }
  if (/^#\/(reset|invite|forgot|request-access)/.test(location.hash)) history.replaceState(null, '', location.pathname + '#/home');
  await start({ username: st.username, full_name: st.full_name, access: st.access });
  if (!st.tour_seen) setTimeout(() => startTour(st.username), 900);   // once per person (kept with the account)
  let left = null;
  try { left = sessionStorage.getItem('fleetwarden.recoveryLeft'); sessionStorage.removeItem('fleetwarden.recoveryLeft'); } catch (e) { /* only a hint */ }
  if (left != null) toast(`You signed in with a recovery code. ${left} left: make new ones under My account if few are left.`, 'info', 12000);
}

async function start(user) {
  store.user = user;
  splash('Preparing your workspace...');
  const [system, catalog] = await Promise.all([api.get('/api/system'), v1.catalog()]);
  store.system = system; store.catalog = catalog;
  uiState.productName = system.product_name;
  setTitle('');
  await store.refreshServers();
  buildShell();
  window.addEventListener('hashchange', route);
  route();
}

setNewVersionHandler(() => toast('The portal was updated. The page reloads the next time you open another page.', 'info', 12000));
setUnauthorizedHandler(() => { toast('Your session has ended. Please sign in again.', 'bad'); setTimeout(() => location.reload(), 900); });

function splash(text) {
  mount(app, h('div', { class: 'authwrap' }, h('div', { style: 'text-align:center;color:var(--muted)' },
    h('div', { class: 'skeleton', style: 'width:180px;height:14px;margin:0 auto 14px' }), h('div', { text }))));
}

(async function boot() {
  splash('Loading...');
  try {
    const status = await auth.status();
    const link = /^#\/(reset|invite)\//.test(location.hash);
    if (status.logged_in && !link) await proceed();
    else renderAuth(app, status, proceed);
  } catch (err) {
    mount(app, h('div', { class: 'authwrap' }, h('div', { class: 'authcard' }, h('h2', { text: 'The portal is not reachable' }), h('p', { class: 'muted', text: err.message }))));
  }
})();
