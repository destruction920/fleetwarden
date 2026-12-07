import { v1 } from '../api.js';
import { h, icon, relTime, statusBadge, toast } from '../ui.js';
import { track } from '../notifications.js';
import { card, cmd, divider, empty, pageHeader } from '../layout.js';

export async function renderServers({ navigate, store }) {
  await store.refreshServers();
  const filters = { q: '', engine: '', status: '' };
  try {                                                  // opened from a Home tile: that tile's filter
    const asked = sessionStorage.getItem('fleetwarden.serversFilter');
    if (asked !== null) { filters.status = asked; sessionStorage.removeItem('fleetwarden.serversFilter'); }
  } catch (e) { /* only a convenience */ }
  const ofStatus = (s) => !filters.status || (filters.status === 'attention' ? ['unreachable', 'db_down'].includes(s.status)
    : filters.status === 'pending' ? !!s.pending : s.status === filters.status);
  const body = h('div');
  const count = h('span', { class: 'muted' });

  const rowFor = (s) => {
    const url = `#/servers/${encodeURIComponent(s.name)}`;
    const pendingChip = s.pending
      ? h('span', { class: 'chip warn', style: 'margin-left:8px', text: s.pending.pending === 'restart' ? 'Restart pending' : 'Reload pending' })
      : null;
    return h('tr', { class: 'click', tabindex: 0, onclick: () => navigate(url), onkeydown: (e) => { if (e.key === 'Enter') navigate(url); } },
      h('td', {}, h('a', { class: 'link', href: url, onclick: (e) => e.stopPropagation(), text: s.name }), pendingChip),
      h('td', {}, statusBadge(s.status)),
      h('td', { text: s.engine.name }),
      h('td', { text: s.version || '-' }),
      h('td', {}, updatesCell(s)),
      h('td', { class: 'mono', text: s.address || '-' }),
      h('td', { class: 'muted', text: s.status === 'disabled' ? '-' : relTime(s.checked_at) }));
  };

  // what the last look found: a newer major version and / or a newer build; "Not checked" until Check for updates ran
  function updatesCell(s) {
    const u = s.updates;
    if (s.status === 'disabled') return h('span', { class: 'muted', text: '-' });
    const parts = [];
    if (u && u.major) parts.push(h('span', { class: 'upd', text: `↑ ${s.engine.name} ${u.major}` }));
    if (u && u.minor) parts.push(h('span', { class: 'upd minor', text: `↑ ${u.minor}` }));
    if (parts.length) return h('span', { class: 'updcell', title: u.checked_at ? `Checked ${relTime(u.checked_at)}` : 'From the server\'s package lists' }, parts);
    if (u && u.checked_at && !u.error) return h('span', { class: 'muted', text: 'Up to date', title: `Checked ${relTime(u.checked_at)}` });
    return h('span', { class: 'muted', text: 'Not checked' });
  }

  async function checkUpdates() {
    try {
      const { operation } = await v1.checkAllUpdates();
      track(operation);
      toast(`Checking ${operation.servers.length} server${operation.servers.length === 1 ? '' : 's'} for updates. Notifications shows the progress.`, 'info', 6000);
      const wait = async () => {
        const op = (await v1.operation(operation.id)).operation;
        if (op.status === 'running') { setTimeout(wait, 2000); return; }
        await store.refreshServers(); if (body.isConnected) draw();
      };
      setTimeout(wait, 2000);
    } catch (err) { toast(err.message, 'bad', 8000); }
  }

  const tableFor = (rows) => h('div', { class: 'tablewrap' },
    h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Name', 'Status', 'Engine', 'Version', 'Updates', 'Address', 'Last checked'].map((t) => h('th', { text: t })))),
      h('tbody', {}, rows.map(rowFor))));

  const draw = () => {
    const rows = store.servers.filter((s) =>
      (!filters.q || `${s.name} ${s.address}`.toLowerCase().includes(filters.q)) &&
      (!filters.engine || s.engine.id === filters.engine) && ofStatus(s));
    count.textContent = `${rows.length} of ${store.servers.length} servers`;
    if (store.servers.length === 0) {
      const create = store.can('servers.add') ? h('a', { class: 'btn primary', href: '#/servers/new' }, icon('plus'), 'Create server') : null;
      body.replaceChildren(card('', empty('No servers yet', 'Register a database server to start managing it.', create)));
    } else {
      body.replaceChildren(card('', rows.length === 0 ? empty('No matching servers', 'Change or clear the filters.') : tableFor(rows)));
    }
  };

  // One "Refresh": every included server is checked again in the background (reachable, database answering) and the
  // list follows the results as they come in.
  let refreshing = false;
  const refreshBtn = cmd('Refresh', 'refresh', () => refresh(), { title: 'Check every included server again and show the latest state' });
  refreshBtn.classList.add('refresh-cmd');
  const refresh = async () => {
    if (refreshing) return;
    refreshing = true; refreshBtn.disabled = true; refreshBtn.classList.add('busy');
    try {
      const targets = store.servers.filter((s) => s.enabled);
      await Promise.allSettled(targets.map((s) => v1.healthCheck(s.name, true)));
      await store.refreshServers(); draw();
      for (let i = 0; i < 90 && store.servers.some((s) => s.checking) && refreshBtn.isConnected; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        await store.refreshServers(); draw();
      }
      toast('Up to date.', 'ok', 1800);
    } catch (err) { toast(err.message, 'bad'); }
    finally { refreshing = false; refreshBtn.disabled = false; refreshBtn.classList.remove('busy'); }
  };

  const search = h('input', { type: 'search', placeholder: 'Filter by name or address', 'aria-label': 'Filter servers', oninput: (e) => { filters.q = e.target.value.trim().toLowerCase(); draw(); } });
  const engineSel = h('select', { 'aria-label': 'Filter by engine', onchange: (e) => { filters.engine = e.target.value; draw(); } },
    h('option', { value: '', text: 'All engines' }), store.catalog.engines.map((e) => h('option', { value: e.id, text: e.name })));
  const statusSel = h('select', { 'aria-label': 'Filter by status', onchange: (e) => { filters.status = e.target.value; draw(); } },
    h('option', { value: '', text: 'All statuses' }), [['attention', 'Need attention'], ['pending', 'Pending changes'], ['ready', 'Ready'], ['stopped', 'Stopped'], ['db_down', 'Database down'], ['unreachable', 'Not reachable'], ['unknown', 'Not checked'], ['disabled', 'Disabled']].map(([v, l]) => h('option', { value: v, text: l, selected: v === filters.status })));

  draw();
  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Servers']], title: 'Servers', ic: 'server', subtitle: 'Database servers registered with the portal' }),
    h('div', { class: 'cmdbar' },
      store.can('servers.add') ? h('a', { class: 'cmd primary', href: '#/servers/new', style: 'text-decoration:none' }, icon('plus'), 'Create server') : null,
      store.can('servers.add') ? divider() : null,
      refreshBtn,
      divider(), cmd('Check for updates', 'up', checkUpdates, { title: 'Asks the official download site from every included server which newer stable versions exist (reads only; nothing is installed)' })),
    h('div', { class: 'filters' }, search, engineSel, statusSel, count), body);
}
