// Create server: Basics -> Connection -> Review + create.
// Every setting can be changed later from the server's own menu.
import { v1 } from '../api.js';
import { buildServerForm } from '../serverform.js';
import { runProbe } from '../probe.js';
import { h, icon, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';

export async function renderWizard({ navigate, store }) {
  if (!store.can('servers.add')) return h('div', { class: 'page' }, card('', empty('You cannot register servers', 'Ask an administrator to register servers.')));
  const [fleet] = await Promise.all([store.loadFleet(), store.loadCredentials()]);
  const form = buildServerForm({ catalog: store.catalog, fleet, server: null, credentials: store.credentials });
  form.signinBox.replaceChildren(h('button', { class: 'btn', type: 'button', text: 'Test sign-in', title: 'Signs in to the database with this user and password, without saving', onclick: () => { runProbe(form); form.probeBox.scrollIntoView({ block: 'start', behavior: 'smooth' }); } }));
  const order = [['basics', 'Basics'], ['connection', 'Connection'], ['database', 'Database'], ['tags', 'Tags (optional)'], ['review', 'Review + create']];
  let at = 0;

  const review = h('div');
  const tabs = h('div', { class: 'steps', role: 'tablist' });
  const stage = h('div', { class: 'form' });
  const errorBanner = h('div', { class: 'banner bad', hidden: true });
  const primary = h('button', { class: 'btn primary', type: 'button' });
  const back = h('button', { class: 'btn', type: 'button', text: '< Previous', onclick: () => go(at - 1) });
  const next = h('button', { class: 'btn', type: 'button', onclick: () => go(at + 1) });

  const summary = () => {
    const groups = [];
    form.summary().forEach(([group, label, value]) => {
      let g = groups.find((x) => x[0] === group);
      if (!g) { g = [group, []]; groups.push(g); }
      g[1].push([label, value]);
    });
    review.replaceChildren(
      h('div', { class: 'valid' }, icon('check'), h('span', { text: 'Ready to create. Review the details below.' })),
      h('div', { class: 'review' }, groups.map(([group, rows]) => [h('h4', { text: group }),
        rows.map(([k, val]) => h('div', { class: 'row' }, h('dt', { text: k }), h('dd', { style: 'margin:0', text: val || 'Not set' })))])));
  };

  // a step can only be left forwards when what it asks for is filled in
  const canLeave = (i) => {
    if (i === 2 && form.checking) { toast('Wait for the check of the server to finish.', 'info'); return false; }
    return i === 0 ? form.validateBasics() : i === 1 ? form.validateConnection() : i === 2 ? form.validateDatabase() : true;
  };
  let probedFor = null;     // the connection details the last check used: check again when they change

  function go(i) {
    const target = Math.max(0, Math.min(order.length - 1, i));
    for (let step = at; step < target; step++) {
      if (!canLeave(step)) { at = step; draw(); if (step === 0) form.focusName(); return; }
    }
    at = target; draw();
  }

  function draw() {
    const key = order[at][0];
    if (key === 'review') summary();
    stage.replaceChildren(key === 'review' ? review : form.panels[key]);
    if (key === 'database') {
      const v = form.read(); const sig = JSON.stringify([v.engine, v.connection, v.address, v.settings.ssh_port, v.settings.ssh_user, v.settings.ssh_key, v.login, v.passwords]);
      if (sig !== probedFor) { probedFor = sig; runProbe(form); }
    }
    tabs.replaceChildren(...order.map(([k, label], idx) => h('button', { type: 'button', role: 'tab', class: idx === at ? 'on' : '', 'aria-selected': idx === at ? 'true' : 'false', onclick: () => go(idx) }, label)));
    const last = at === order.length - 1;
    primary.textContent = last ? 'Create' : 'Review + create';
    primary.onclick = last ? create : () => go(order.length - 1);
    back.disabled = at === 0;
    next.hidden = last;
    if (!last) next.textContent = `Next : ${order[at + 1][1]} >`;
    errorBanner.hidden = true;
  }

  async function create() {
    form.clearErrors(); errorBanner.hidden = true;
    primary.disabled = true;
    try {
      const res = await v1.createServer(form.read());
      await store.refreshServers();
      toast(`Server "${res.server.name}" was created.`, 'ok');
      navigate(`#/servers/${encodeURIComponent(res.server.name)}`);
    } catch (err) {
      const panel = form.showError(err.field, err.message);
      if (panel) { at = order.findIndex(([k]) => k === panel); draw(); form.showError(err.field, err.message); }
      else { errorBanner.replaceChildren(icon('warn'), h('div', { text: err.message })); errorBanner.hidden = false; }
    } finally { primary.disabled = false; }
  }

  draw();
  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Servers', '#/servers'], ['Create']], title: 'Create a server', ic: 'plus' }),
    tabs, errorBanner, stage,
    h('div', { class: 'wizfoot form' }, primary, back, next, h('a', { class: 'btn', href: '#/servers', text: 'Cancel', style: 'margin-left:auto;text-decoration:none' })));
}
