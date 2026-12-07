// A short guided tour of the portal: each step lights up one part of the screen and says what it is for.
// It starts by itself the first time a person signs in (once per person, kept with the account) and again from the user
// menu (Take the tour). Steps whose part this person cannot see (no permission) are left out.
import { auth } from './api.js';
import { h } from './ui.js';

const STEPS = [
  { sel: '.topbar .brand', title: 'Welcome to FleetWarden', text: 'One place to look after your PostgreSQL, MySQL and MariaDB servers: their health, settings, performance, backups and alerts. This tour takes a minute.' },
  { sel: '.modeswitch', title: 'Server and Fleet', text: 'Server mode works on one server at a time. Fleet mode works on many at once: pick servers, then check, change or compare them together. Alt+F switches.' },
  { sel: '.topbar .search', title: 'Find a server', text: 'Type part of a name, an address or a tag to jump straight to a server.' },
  { sel: '.sidenav a[href="#/servers"]', title: 'Servers', text: 'Your database servers. Add one with its address and login; each then has its health, metrics, parameters, read-only SQL, backups and performance tuning.' },
  { sel: '.sidenav a[href="#/alerts"]', title: 'Alerts', text: 'Rules on any metric (disk, replication lag, connections...), who is told (email, chat, webhook) and quiet periods.' },
  { sel: '.sidenav a[href="#/activity"]', title: 'Activity log', text: 'Everything anyone did in the portal: who, what, on which server, when and from where. Nothing is left out.' },
  { sel: '.sidenav a[href="#/users"]', title: 'Users and roles', text: 'Invite people and give each only what they need: view, read-only SQL, change parameters, start and stop, or administer. Password rules and two-factor sign-in are set here too.' },
  { sel: '.sidenav a[href="#/credentials"]', title: 'Credentials', text: 'Logins saved once (SSH, database), kept encrypted, and reused on any server. Nobody can read a saved password back.' },
  { sel: '.sidenav a[href="#/settings"]', title: 'Fleet settings', text: 'How often servers are checked, how long metrics are kept, and other defaults for every server.' },
  { sel: '.sidenav a[href="#/email"]', title: 'Email', text: 'The mail account the portal sends from: your Gmail, Microsoft 365 or other address and its password. Password reset links, invitations and alert emails need it.' },
  { sel: '.topbar .bell', title: 'Notifications', text: 'Operations that finish and alerts that fire show up here.' },
  { sel: '.topbar .usermenu', title: 'Your account', text: 'Your password, two-factor sign-in and where you are signed in. The light or dark theme, and this tour again, are here too.' },
];

export function startTour(username) {
  const steps = STEPS.filter((s) => { const el = document.querySelector(s.sel); return el && el.getClientRects().length; });
  if (!steps.length) return;
  let i = 0;
  const spot = h('div', { class: 'tour-spot', 'aria-hidden': 'true' });
  const title = h('h3');
  const text = h('p');
  const count = h('span', { class: 'muted small' });
  const back = h('button', { class: 'btn', type: 'button', text: 'Back', onclick: () => show(i - 1) });
  const next = h('button', { class: 'btn primary', type: 'button', onclick: () => (i === steps.length - 1 ? end() : show(i + 1)) });
  const skip = h('button', { class: 'linkbtn', type: 'button', text: 'Skip the tour', onclick: () => end() });
  const pop = h('div', { class: 'tour-pop', role: 'dialog', 'aria-modal': 'true', 'aria-live': 'polite' }, title, text,
    h('div', { class: 'tour-foot' }, count, h('span', { style: 'flex:1' }), skip, back, next));
  const shade = h('div', { class: 'tour-shade', onclick: () => next.focus() });   // only Skip, Esc or Done end it
  document.body.append(shade, spot, pop);

  function place() {
    const el = document.querySelector(steps[i].sel);
    if (!el) return;
    el.scrollIntoView({ block: 'nearest' });
    const r = el.getBoundingClientRect();
    const pad = 6;
    Object.assign(spot.style, { left: `${r.left - pad}px`, top: `${r.top - pad}px`, width: `${r.width + pad * 2}px`, height: `${r.height + pad * 2}px` });
    const pw = pop.offsetWidth; const ph = pop.offsetHeight; const W = innerWidth; const H = innerHeight; const gap = 14;
    let left; let top;
    if (r.right + gap + pw < W && r.left < W / 3) { left = r.right + gap; top = r.top + r.height / 2 - ph / 2; }   // the side menu: to its right
    else { left = r.left + r.width / 2 - pw / 2; top = r.bottom + gap; }                                       // the top bar: below
    if (top + ph > H - 8) top = r.top - gap - ph;
    pop.style.left = `${Math.max(8, Math.min(left, W - pw - 8))}px`;
    pop.style.top = `${Math.max(8, Math.min(top, H - ph - 8))}px`;
  }
  function show(n) {
    i = Math.max(0, Math.min(n, steps.length - 1));
    title.textContent = steps[i].title;
    text.textContent = steps[i].text;
    count.textContent = `${i + 1} of ${steps.length}`;
    back.hidden = i === 0;
    next.textContent = i === steps.length - 1 ? 'Done' : 'Next';
    place();
    next.focus();
  }
  function onKey(e) {
    if (e.key === 'Escape') end();
    else if (e.key === 'ArrowRight') show(i + 1);
    else if (e.key === 'ArrowLeft') show(i - 1);
  }
  function end() {
    auth.tourSeen().catch(() => null);
    [shade, spot, pop].forEach((x) => x.remove());
    removeEventListener('resize', place);
    document.removeEventListener('keydown', onKey);
  }
  addEventListener('resize', place);
  document.addEventListener('keydown', onKey);
  show(0);
}
