// Home. A new portal first shows its set-up, in order and in three parts (secure the portal, connect the databases,
// run it with the team), the next step picked out with a Start button; each step ticks itself off when done and the
// whole guide goes away once everything is done. Below it (or alone, later): the fleet at a glance.
import { auth, v1 } from '../api.js';
import { h, icon, relTime, remember, remembered, statusBadge } from '../ui.js';
import { showPending } from '../pending.js';
import { activityLine, card, empty, pageHeader } from '../layout.js';
import { startTour } from '../tour.js';

function setupGuide(store, servers, prog) {
  const toAlerts = () => remember('fleetwarden.alertsTab', 'contacts');
  const toPolicy = () => { try { sessionStorage.setItem('fleetwarden.usersTab', 'policy'); } catch (e) { /* only a convenience */ } };
  const admin = !!prog;
  const parts = [
    admin ? { title: 'Secure the portal', text: 'Before anyone else signs in.', steps: [
      [prog.recovery_key, 'Save a recovery key', 'Your way back in if you forget your password: no email needed.', '#/account'],
      [prog.mfa, 'Turn on two-factor sign-in for yourself', 'A code from an authenticator app on your phone, as well as your password.', '#/account'],
      [prog.policy_saved, 'Review the sign-in policy', 'Password rules, lockout, session length, and who must use two-factor sign-in.', '#/users', toPolicy],
      [prog.email_ready, 'Set up the email server', 'Your mail account (Gmail, Microsoft 365 or other) for invitations, password resets and alerts. Ticks once a test email has gone out.', '#/email']] } : null,
    store.can('servers.add') ? { title: 'Connect your databases', text: 'PostgreSQL, MySQL or MariaDB.', steps: [
      [servers.length > 0, 'Add your first server', 'Its address, engine and login (type it, or reuse a saved one).', servers.length ? '#/servers' : '#/servers/new'],
      [servers.some((s) => s.status === 'ready'), 'Check that the portal reaches it', 'Open the server and press Refresh: it should say Ready.', '#/servers']] } : null,
    admin ? { title: 'Run it with your team', text: 'People and alerts.', steps: [
      [prog.people > 1 || prog.invites > 0, 'Invite your team', 'Each person gets a link and chooses their own password. Give each only the role they need.', '#/users'],
      [prog.contacts > 0, 'Choose who gets alerts', 'An email address, a chat channel or a webhook.', '#/alerts', toAlerts]] } : null,
  ].filter(Boolean);
  const all = parts.flatMap((p) => p.steps);
  const done = all.filter((s) => s[0]).length;
  if (!all.length || done === all.length || remembered('fleetwarden.guideHidden', false)) return null;
  const nextStep = all.find((s) => !s[0]);
  let n = 0;
  const guide = h('section', { class: 'card setup-guide' });
  const hide = h('button', { type: 'button', class: 'linkbtn', text: 'Hide', title: 'Hide this guide in this browser', onclick: () => { remember('fleetwarden.guideHidden', true); guide.remove(); } });
  guide.append(
    h('div', { class: 'sg-head' },
      h('div', {}, h('h2', { text: 'Set up your portal' }), h('div', { class: 'muted', text: `${done} of ${all.length} done. Follow the steps in order; each one ticks itself off.` })),
      h('div', { class: 'sg-tools' }, h('button', { type: 'button', class: 'linkbtn', text: 'Take the tour', onclick: () => startTour(store.user.username) }), h('span', { class: 'muted', text: '·' }), hide)),
    h('div', { class: 'sg-bar' }, h('i', { style: `width:${Math.round(done / all.length * 100)}%` })),
    h('div', { class: 'sg-parts' }, parts.map((p) => h('div', { class: 'sg-part' },
      h('div', { class: 'sg-ptitle' }, h('strong', { text: p.title }), h('span', { class: 'muted', text: p.text })),
      p.steps.map(([ok, t, d, href, before]) => {
        n += 1;
        const isNext = nextStep && t === nextStep[1];
        return h('a', { class: `sg-step${ok ? ' done' : ''}${isNext ? ' next' : ''}`, href, onclick: before || null },
          h('span', { class: 'n' }, ok ? icon('check', 13) : String(n)),
          h('div', { class: 'grow' }, h('strong', { text: t }), h('div', { class: 'muted', text: d })),
          isNext ? h('span', { class: 'btn primary small', text: 'Start' }) : null);
      })))));
  return guide;
}

export async function renderHome({ store }) {
  await Promise.all([store.refreshServers(), store.loadCredentials().catch(() => null)]);
  const servers = store.servers;
  const on = servers.filter((s) => s.enabled);
  const count = (st) => on.filter((s) => s.status === st).length;
  const pending = servers.filter((s) => s.pending).length;
  const prog = store.can('users.manage') ? await auth.setupProgress().catch(() => null) : null;
  // each number opens what it counts: the Servers list filtered to those servers, or the pending changes themselves
  const kpi = (label, value, sub, kind, open, title) => h('button', { type: 'button', class: `kpi kpi-link ${kind || ''}`, title, onclick: open },
    h('div', { class: 'l', text: label }), h('div', { class: 'v', text: String(value) }), h('div', { class: 's', text: sub }));
  const listOf = (filter) => () => { try { sessionStorage.setItem('fleetwarden.serversFilter', filter); } catch (e) { /* only a convenience */ } location.hash = '#/servers'; };

  const engines = {};
  servers.forEach((s) => { engines[s.engine.name] = (engines[s.engine.name] || 0) + 1; });
  const top = Math.max(1, ...Object.values(engines));

  const activity = h('div', { class: 'list' }, h('div', { class: 'muted', style: 'padding:14px 16px', text: 'Loading...' }));
  v1.activity({ limit: 6 }).then(({ entries }) => activity.replaceChildren(...(entries.length
    ? entries.map((e) => h('div', { class: 'li' }, h('span', { class: `dot ${e.status === 'success' ? 'ready' : 'unreachable'}` }), h('span', { class: 'grow', text: activityLine(e) }), h('span', { class: 'muted', text: relTime(e.ts) })))
    : [h('div', { class: 'empty', text: 'Nothing has happened yet.' })]))).catch(() => activity.replaceChildren(h('div', { class: 'empty', text: 'Activity is unavailable.' })));

  const guide = setupGuide(store, servers, prog);
  const first = (store.user.full_name || store.user.username.split('@')[0]).split(' ')[0];
  const recent = card('Recent activity', activity, h('a', { href: '#/activity', text: 'See all' }));

  if (!servers.length) {   // a new portal: no empty charts and zero counters, just what to do
    return h('div', { class: 'page' },
      pageHeader({ trail: [['Home']], title: guide ? `Welcome, ${first}` : 'Home', ic: 'home', subtitle: guide ? "Let's get your portal ready" : 'Your database fleet at a glance' }),
      guide,
      h('div', { class: 'cols' },
        card('Servers', empty('No servers yet', 'Add a PostgreSQL, MySQL or MariaDB server: its address and a login are enough.',
          store.can('servers.add') ? h('a', { class: 'btn primary', href: '#/servers/new' }, icon('plus'), 'Add a server') : null)),
        recent));
  }

  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home']], title: 'Home', ic: 'home', subtitle: 'Your database fleet at a glance' }),
    guide,
    h('div', { class: 'kpis' },
      kpi('Servers', servers.length, `${on.length} in fleet operations`, '', listOf(''), 'Show all servers'),
      kpi('Ready', count('ready'), 'reachable at the last check', 'ok', listOf('ready'), 'Show the servers that are ready'),
      kpi('Need attention', count('unreachable') + count('db_down'), 'server not reachable or database down', count('unreachable') + count('db_down') ? 'bad' : '', listOf('attention'), 'Show the servers that need attention'),
      kpi('Pending changes', pending, 'edited, not yet applied', pending ? 'warn' : '', () => showPending(servers), 'Show what is waiting to be applied')),
    h('div', { class: 'cols' },
      h('div', {},
        card('Servers', h('div', { class: 'list' }, servers.slice(0, 8).map((s) => h('div', { class: 'li' }, statusBadge(s.status),
          h('a', { class: 'link grow', href: `#/servers/${encodeURIComponent(s.name)}`, text: s.name }), h('span', { class: 'chip', text: s.engine.name }), h('span', { class: 'muted', text: s.version ? `v${s.version}` : '' })))),
        servers.length > 8 ? h('a', { href: '#/servers', text: `All ${servers.length}` }) : null),
        recent),
      h('div', {},
        card('Servers by engine', h('div', { class: 'bars' }, Object.entries(engines).map(([name, c]) => h('div', { class: 'bar' }, h('span', { text: name }),
          h('div', { class: 't' }, h('div', { class: 'f', style: `width:${Math.round(c / top * 100)}%` })), h('span', { class: 'muted', text: String(c) }))))))));
}
