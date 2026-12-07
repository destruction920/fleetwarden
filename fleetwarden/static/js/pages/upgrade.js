// Upgrade, like a managed cloud database: an "Upgrade" button on the server's command bar opens a pane on the right.
// It shows the running version and what the server's own package repositories offer, lets the person choose a
// minor update (newest build of the same version) or a major upgrade, and runs a pre-check first: "Validate only"
// changes nothing; "Validate and upgrade" runs the upgrade when the pre-check passes. Progress and the outcome
// are in Notifications.
import { v1 } from '../api.js';
import { h, icon, sidePane, toast } from '../ui.js';
import { kv } from '../layout.js';
import { withCredentials } from '../credentials.js';
import { busyLine } from '../busy.js';
import { track } from '../notifications.js';

const waitFor = (id) => new Promise((resolve) => {
  const tick = async () => {
    try {
      const op = (await v1.operation(id)).operation;
      if (op.status !== 'running') { resolve(op); return; }
    } catch (e) { /* next round */ }
    setTimeout(tick, 2000);
  };
  tick();
});

export function openUpgradePane({ server, store, onDone }) {
  const engine = server.engine.name;
  const pg = server.engine.family === 'postgresql';
  const pane = sidePane({ title: 'Upgrade', subtitle: server.name, body: busyLine('generic', { cls: 'busy pad' }) });
  if (server.conflict) {          // the entry is in conflict: no upgrade is offered until it is resolved (Overview)
    pane.setBody(h('div', { class: 'banner warn' }, icon('warn'), h('div', {},
      h('strong', { text: 'Blocked: this entry is in conflict' }),
      h('div', { style: 'margin-top:6px', text: 'Resolve it on Overview first. Upgrades are available again after a clean check.' }))));
    pane.setFooter([h('button', { class: 'btn', type: 'button', text: 'Close', onclick: pane.close })]);
    return pane;
  }
  let u = null;
  const state = { step: 'choose', kind: null, target: '', older: '', method: 'copy', backup: true, mode: 'upgrade' };
  const results = h('div');

  async function load(refreshing) {
    pane.setBody(busyLine('generic', { cls: 'busy pad' }));
    pane.setFooter([]);
    try { u = (await withCredentials(() => v1.upgrades(server.name))).upgrades; } catch (err) {
      pane.setBody(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: `The versions could not be read: ${err.message}` })));
      pane.setFooter([h('button', { class: 'btn', type: 'button', text: 'Try again', onclick: () => load() }), h('button', { class: 'btn', type: 'button', text: 'Close', onclick: pane.close })]);
      return;
    }
    const all = majorsOf(u);
    if (!state.kind) state.kind = u.minor ? 'minor' : (all.length ? 'major' : 'minor');
    if (!state.target && all.length) state.target = String(all[all.length - 1]);
    if (!state.older && (u.older || []).length) state.older = u.older[0];
    if (refreshing) toast('Package lists refreshed.', 'ok');
    draw();
  }

  // Every newer major version: offered by this server's package sources, or found on the makers' site by "Check for
  // updates" (or offered to another server) but not in this server's sources yet - those need their source set up first.
  const key = (v) => String(v).split('.').map(Number);
  const cmpV = (a, b) => { const x = key(a); const y = key(b); for (let i = 0; i < Math.max(x.length, y.length); i += 1) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) - (y[i] || 0); } return 0; };
  function needsSource(u) {
    const have = new Set((u.majors_available || []).map(String));
    const extra = (u.majors_new || []).map(String);
    return [...new Set(extra)].filter((v) => !have.has(v));
  }
  function majorsOf(u) { return [...new Set([...(u.majors_available || []).map(String), ...needsSource(u)])].sort(cmpV); }

  // Check for updates: the server asks the official download site (stable releases only); then all is read again.
  async function checkUpdates(e) {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = 'Checking...';
    try {
      const r = await withCredentials(() => v1.checkUpdates(server.name));
      u = r.upgrades;
      const c = r.check;
      const news = majorsOf(u);
      if (c.error) toast(c.error, 'bad', 9000);
      else toast(news.length ? `${engine} ${news[news.length - 1]} is available.` : `No newer stable ${engine} version than ${u.running || server.version}.`, 'ok', 7000);
      state.target = news.length ? String(news[news.length - 1]) : state.target;
      if (news.length && !u.minor) state.kind = 'major';
      state.step = 'choose';
      draw();
    } catch (err) { toast(err.message, 'bad', 9000); btn.disabled = false; btn.textContent = 'Check for updates'; }
  }
  function checkedLine(u) {
    const p = u.published;
    const when = p && p.at ? new Date(p.at * 1000).toLocaleString() : null;
    const text = !p ? 'Not checked yet. Asks the official download site from the server (stable releases only); nothing is installed.'
      : p.error ? `Last check (${when}) could not reach the official site: ${p.error}`
        : `Last checked ${when} on ${p.source}: ${(p.versions || []).length ? `newer stable version${p.versions.length === 1 ? '' : 's'} ${p.versions.join(', ')}` : 'no newer stable version'}.`;
    return h('div', { class: 'updcheck' }, h('button', { class: 'btn', type: 'button', text: 'Check for updates', onclick: checkUpdates }), h('span', { class: 'muted', text }));
  }

  // ---------------------------------------------------------------- steps
  // 1 Choose (what to move to) -> 2 Prerequisites (only when the version must be made available first) -> 3 Options
  // (method, backup, validate) -> Validate / Upgrade. One thing per page.
  const needsPrereq = () => state.kind === 'major' && needsSource(u).includes(String(state.target));
  function stepper() {
    const steps = [['choose', 'Choose'], ...(needsPrereq() || state.step === 'prereq' || state.prereqDone === String(state.target) ? [['prereq', 'Prerequisites']] : []), ['options', 'Options']];
    const at = steps.findIndex(([k]) => k === state.step);
    return h('ol', { class: 'stepper', 'aria-label': 'Steps' }, steps.map(([k, label], i) => h('li', { class: i < at ? 'done' : i === at ? 'on' : '' },
      h('span', { class: 'n', text: i < at ? '✓' : String(i + 1) }), label)));
  }
  const fromTo = () => {
    const now = u.running || server.version || '';
    if (state.kind === 'minor') return `${engine} ${now} → ${u.minor ? u.minor.to.split('-')[0] : ''} (newer build)`;
    if (state.kind === 'downgrade') return `${engine} ${now} → ${state.older} (earlier build)`;
    return `${engine} ${now} → ${engine} ${state.target}`;
  };
  function go(step) { state.step = step; results.replaceChildren(); draw(); }

  function draw() {
    if (state.step === 'prereq') return drawPrereq();
    if (state.step === 'options') return drawOptions();
    return drawChoose();
  }

  async function refreshLists(e) {
    e.currentTarget.disabled = true;
    try {
      const { operation } = await withCredentials(() => v1.refreshPackages(server.name));
      track(operation);
      pane.setBody(busyLine('generic', { cls: 'busy pad', text: 'Refreshing the package lists on the server...' }));
      const op = await waitFor(operation.id);
      if (op.status !== 'success') { toast(op.error || 'The package lists could not be refreshed.', 'bad', 9000); draw(); return; }
      load(true);
    } catch (err) { toast(err.message, 'bad', 8000); draw(); }
  }

  const choice = (value, title, sub, enabled, extra) => h('label', { class: `choice${state.kind === value ? ' on' : ''}${enabled ? '' : ' off'}` },
    h('input', { type: 'radio', name: 'upg-kind', value, checked: state.kind === value, disabled: !enabled,
      onchange: () => { state.kind = value; draw(); } }),
    h('div', { class: 'grow' }, h('div', { class: 'ttl', text: title }), h('div', { class: 'sub', text: sub }), state.kind === value ? extra : null));

  // ---- 1. Choose
  function drawChoose() {
    const pkg = u.server_package;
    const minorOk = !!u.minor;
    const majors = majorsOf(u);
    const missing = new Set(needsSource(u));
    const majorOk = majors.length > 0;
    const olderOk = (u.older || []).length > 0;
    const majorExtra = h('div', { style: 'margin-top:10px', onclick: (e) => e.stopPropagation() },
      h('label', { class: 'field-label', text: 'Upgrade to' }),
      h('select', { 'aria-label': 'Version to upgrade to', onchange: (e) => { state.target = e.target.value; draw(); } },
        majors.map((v) => h('option', { value: String(v), text: `${engine} ${v}`, selected: String(v) === state.target }))),
      missing.has(String(state.target)) ? h('div', { class: 'sub', style: 'margin-top:6px', text: `Not in this server's package lists yet: the next step makes it available (you confirm first).` }) : null);
    const downExtra = h('div', { style: 'margin-top:10px', onclick: (e) => e.stopPropagation() },
      h('label', { class: 'field-label', text: 'Build to go back to' }),
      h('select', { 'aria-label': 'Build to go back to', onchange: (e) => { state.older = e.target.value; } },
        (u.older || []).map((v) => h('option', { value: v, text: v, selected: v === state.older }))));
    const sources = h('details', { class: 'pkgdetails' }, h('summary', { text: 'Package lists on the server' }), kv([
      ['Lists downloaded', u.lists_at ? h('span', { class: (Date.now() / 1000 - u.lists_at) > 7 * 86400 ? 'warn-text' : '',
        text: `${new Date(u.lists_at * 1000).toLocaleString()}${(Date.now() / 1000 - u.lists_at) > 7 * 86400 ? ' (more than a week old)' : ''}` }) : 'Unknown'],
      ['Repositories', (u.repos || []).length ? h('span', { class: 'mono', style: 'font-size:12px', text: u.repos.join(', ') }) : 'Unknown'],
      ['Newest offered', h('span', {}, u.candidate || 'Empty or out of date',
        store.can('upgrade.run', server) ? h('button', { class: 'linkbtn upg-link', type: 'button', text: 'Refresh package lists', onclick: refreshLists }) : null)],
    ]));
    const ok = state.kind === 'major' ? majorOk : state.kind === 'downgrade' ? olderOk : minorOk;
    pane.setBody([
      stepper(),
      kv([[engine, u.running || server.version || 'Unknown'], ['Server package', pkg ? `${pkg.name} ${pkg.version}` : 'Not installed from packages'], ['Operating system', u.os || 'Unknown']]),
      sources,
      checkedLine(u),
      ...u.notes.map((n) => h('div', { class: 'banner info' }, icon('info'), h('div', { text: n }))),
      h('section', {}, h('h3', { text: 'What to do' }),
        choice('minor', 'Minor version update', minorOk ? `${u.minor.from} → ${u.minor.to}` : pkg ? 'Up to date with the package lists.' : 'Not available: the database was not installed from packages.', minorOk),
        choice('major', 'Major version upgrade', majorOk ? `Available: ${majors.map((v) => `${engine} ${v}`).join(', ')}` : 'None known. Press Check for updates.', majorOk, majorExtra),
        choice('downgrade', 'Earlier build (downgrade)', olderOk ? `Offered: ${u.older.slice(0, 3).join(', ')}${u.older.length > 3 ? ', ...' : ''}` : 'No earlier build is offered.', olderOk, downExtra)),
    ]);
    pane.setFooter([
      h('button', { class: 'btn primary', type: 'button', text: 'Next', disabled: !ok, onclick: () => go(needsPrereq() ? 'prereq' : 'options') }),
      h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: pane.close })]);
  }

  // ---- 2. Prerequisites: make the version available (only the package sources change)
  async function drawPrereq() {
    const target = state.target;
    const back = h('button', { class: 'btn', type: 'button', text: 'Back', onclick: () => go('choose') });
    const head = [stepper(), h('h3', { style: 'margin:4px 0 0', text: `Make ${engine} ${target} available on ${server.name}` }),
      h('div', { class: 'muted', text: `${fromTo()}. ${server.name}'s package lists do not offer ${target} yet.` })];
    if (!pg) {
      pane.setBody([...head, h('div', { class: 'banner info' }, icon('info'), h('div', { text: `Add the official ${server.engine.id === 'mariadb'
        ? 'MariaDB repository (mariadb.org, Download, repository setup)' : 'MySQL repository (dev.mysql.com, MySQL Yum / APT Repository)'} for ${target} on the server, then press Check for updates again. The portal does this step by itself for PostgreSQL today.` }))]);
      pane.setFooter([back, h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: pane.close })]);
      return;
    }
    pane.setBody([...head, busyLine('generic', { cls: 'busy pad', text: 'Working out what would change (reads only)...' })]);
    pane.setFooter([back]);
    let r;
    try { r = await withCredentials(() => v1.repoPlan(server.name, Number(target))); } catch (e) {
      pane.setBody([...head, h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: e.message }))]); return;
    }
    if (state.step !== 'prereq') return;
    const p = r.plan;
    if (!p.possible) {
      pane.setBody([...head, h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: p.reason }))]);
      pane.setFooter([back, h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: pane.close })]);
      return;
    }
    pane.setBody([...head,
      h('div', { class: 'repo-plan' },
        h('div', { class: 'ttl', text: `What happens on ${server.name}:` }),
        h('ol', {}, p.steps.map((x) => h('li', { text: x }))),
        p.change ? h('pre', { class: 'mono repo-change', text: p.change }) : null,
        h('div', { class: 'sub', text: 'Nothing is installed or upgraded and nothing restarts: the database keeps running. Only the package sources change, and only on this server. It can be undone.' }))]);
    const make = h('button', { class: 'btn primary', type: 'button', text: `Make ${engine} ${p.target} available`, onclick: async () => {
      make.disabled = true; back.disabled = true; make.textContent = 'Working...';
      try {
        const { operation } = await withCredentials(() => v1.repoApply(server.name, p.target));
        track(operation);
        const op = await waitFor(operation.id);
        if (op.status !== 'success') { toast(op.error || 'The change failed.', 'bad', 12000); make.disabled = false; back.disabled = false; make.textContent = `Make ${engine} ${p.target} available`; return; }
        toast(`${engine} ${p.target} is now offered on ${server.name}.`, 'ok', 7000);
        state.step = 'options'; state.prereqDone = String(p.target);
        load();                       // read the versions again: the target is now offered -> Options
      } catch (err) { toast(err.message, 'bad', 9000); make.disabled = false; back.disabled = false; make.textContent = `Make ${engine} ${p.target} available`; }
    } });
    pane.setFooter([make, back, h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: pane.close })]);
  }

  // ---- 3. Options, then Validate / Upgrade
  function drawOptions() {
    if (needsPrereq()) { go('prereq'); return; }
    const major = state.kind === 'major';
    const down = state.kind === 'downgrade';
    const runs = state.mode === 'upgrade';
    const radios = (name, opts, current, set) => h('div', { class: 'radio-row', role: 'radiogroup' }, opts.map(([v, label]) => h('label', {},
      h('input', { type: 'radio', name, value: v, checked: current === v, onchange: () => { set(v); draw(); } }), label)));
    pane.setBody([
      stepper(),
      h('div', { class: 'fromto', text: fromTo() }),
      major && pg ? h('section', {}, h('h3', { text: 'Upgrade method' }),
        radios('upg-method', [['copy', 'Copy'], ['link', 'Link']], state.method, (v) => { state.method = v; }),
        h('div', { class: 'sub', style: 'margin-top:4px', text: state.method === 'copy'
          ? 'Copies the data to the new version. Needs space for a second copy; the old version stays intact, so going back is simple.'
          : 'Links the data files: fast, almost no extra space, but once the new version starts the old one cannot be used again (going back = restore the backup).' })) : null,
      h('section', {}, h('label', { class: 'choice', style: 'cursor:pointer' },
        h('input', { type: 'checkbox', checked: major || state.backup, disabled: major, onchange: (e) => { state.backup = e.target.checked; } }),
        h('div', {}, h('div', { class: 'ttl', text: 'Back up every database first' }),
          h('div', { class: 'sub', text: major ? 'Required for a major upgrade.' : 'Recommended. Listed under Backups.' })))),
      h('div', { class: `banner ${major ? 'warn' : 'info'}` }, icon(major ? 'warn' : 'info'), h('div', { text: major
        ? 'The database is unavailable for the whole upgrade (minutes to hours, by size). Test on a copy first if you can.'
        : down ? 'The database restarts once (about a minute). If anything fails, the build it runs now is put back.'
          : 'The database restarts once (about a minute). If anything fails, the previous build is put back.' })),
      h('section', {}, h('h3', { text: 'Validation' }),
        radios('upg-mode', [['upgrade', 'Validate and upgrade'], ['validate', 'Validate only']], state.mode, (v) => { state.mode = v; }),
        h('div', { class: 'sub muted', style: 'margin-top:4px;font-size:12.5px', text: runs ? 'Upgrades only when every check passes.' : 'Checks everything; changes nothing.' })),
      h('div', { class: 'muted', style: 'font-size:12.5px' }, h('a', { href: pg ? 'https://www.postgresql.org/docs/release/' : server.engine.id === 'mariadb' ? 'https://mariadb.com/kb/en/release-notes/' : 'https://dev.mysql.com/doc/relnotes/mysql/en/',
        target: '_blank', rel: 'noopener', text: `${engine} release notes` })),
      results,
    ]);
    const majorRunsLater = major && runs;
    const goBtn = h('button', { class: 'btn primary', type: 'button', text: runs ? (down ? 'Downgrade' : 'Upgrade') : 'Validate', disabled: majorRunsLater,
      title: majorRunsLater ? 'Running a major upgrade comes next: choose "Validate only" to check it now.' : '', onclick: () => (runs ? upgrade(goBtn) : validate(goBtn)) });
    pane.setFooter([goBtn, h('button', { class: 'btn', type: 'button', text: 'Back', onclick: () => go('choose') }),
      h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: pane.close }),
      majorRunsLater ? h('span', { class: 'muted', style: 'align-self:center;font-size:12.5px', text: 'Major upgrades: validate now, running comes next.' }) : null]);
  }

  function showChecks(p) {
    const row = (c) => {
      const st = c.ok ? 'ok' : c.blocking ? 'bad' : 'warn';
      return h('div', { class: `check-row ${st}` }, h('span', { class: 'ic' }, icon(st === 'ok' ? 'check' : 'warn', 16)),
        h('div', {}, h('strong', { text: c.name }), h('div', { class: 'muted', text: c.detail })));
    };
    results.replaceChildren(h('section', {}, h('h3', { text: p.ok ? 'Validation passed' : 'Validation found problems' }),
      h('div', { class: `banner ${p.ok ? 'ok' : 'bad'}` }, icon(p.ok ? 'check' : 'warn'),
        h('div', { text: p.ok ? 'Everything the upgrade needs is in place.' : 'Fix the items marked in red, then validate again.' })),
      h('div', { class: 'checks', style: 'margin-top:10px' }, p.checks.map(row))));
    results.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  async function validate(btn) {
    btn.disabled = true; btn.textContent = 'Validating...';
    results.replaceChildren(busyLine('generic', { cls: 'busy pad', text: 'Checking what the upgrade needs...' }));
    try {
      const p = (await withCredentials(() => v1.upgradePrecheck(server.name, { kind: state.kind, target: state.kind === 'downgrade' ? state.older : state.target, backup: state.kind === 'major' || state.backup }))).precheck;
      showChecks(p);
    } catch (err) { results.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: err.message }))); }
    btn.disabled = false; btn.textContent = 'Validate';
  }

  async function upgrade(btn) {
    btn.disabled = true; btn.textContent = 'Starting...';
    try {
      const { operation } = await withCredentials(() => v1.startUpgrade(server.name, { kind: state.kind, target: state.kind === 'downgrade' ? state.older : state.target, method: state.method, backup: state.backup }));
      track(operation);
      toast(`${state.kind === 'downgrade' ? 'Downgrade' : 'Upgrade'} of ${server.name} started. Notifications shows its progress; Details shows the live log.`, 'info', 7000);
      pane.close();
      waitFor(operation.id).then(() => onDone && onDone());
    } catch (err) {
      btn.disabled = false; btn.textContent = 'Upgrade';
      results.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: err.message })));
    }
  }

  load();
  return pane;
}

// Overview, next to the version: "Upgrade available" when the last look at the repositories found one.
export async function upgradeHint(server, open, versionEl) {
  // Only what was really found: this server's own package lists, or the official site asked by "Check for updates".
  // Nothing found yet: a "Check for updates" link that asks right here.
  const holder = h('span');
  const show = (u) => {
    holder.replaceChildren();
    if (u && u.running && versionEl) versionEl.textContent = u.running;
    const majors = [...new Set([...((u && u.majors_available) || []), ...((u && u.majors_new) || [])].map(String))]
      .sort((a, b) => Number(a.split('.')[0]) - Number(b.split('.')[0]) || Number(a.split('.')[1] || 0) - Number(b.split('.')[1] || 0));
    if (u && u.minor) holder.append(h('button', { class: 'linkbtn upg-link', type: 'button', onclick: open }, icon('up', 13), ` ${u.minor.to.split('-')[0]} available`));
    if (majors.length) holder.append(h('button', { class: 'linkbtn upg-link', type: 'button', onclick: open }, icon('up', 13), ` ${server.engine.name} ${majors[majors.length - 1]} available`));
    const checked = u && u.published && u.published.at && !u.published.error;
    if (!majors.length && !(u && u.minor) && checked) holder.append(h('span', { class: 'muted upg-link', text: ' Up to date', title: `Checked ${new Date(u.published.at * 1000).toLocaleString()}` }));
    if (!checked || Date.now() / 1000 - u.published.at > 7 * 86400) {
      const link = h('button', { class: 'linkbtn upg-link', type: 'button', text: checked ? 'Check again' : 'Check for updates',
        title: 'Asks the official download site from this server which newer stable versions exist (reads only)', onclick: async () => {
          link.disabled = true; link.textContent = 'Checking...';
          try { show((await withCredentials(() => v1.checkUpdates(server.name))).upgrades); } catch (e) { toast(e.message, 'bad', 8000); link.disabled = false; link.textContent = 'Check for updates'; }
        } });
      holder.append(link);
    }
  };
  try {
    // what the last look found, at once; when nothing is known yet the portal looks in the background and the
    // hint appears when it is done (the page never waits for the package manager)
    let r = await v1.upgradesCached(server.name);
    for (let i = 0; !r.upgrades && r.refreshing && i < 60; i += 1) {
      await new Promise((ok) => setTimeout(ok, 5000));
      if (versionEl && !versionEl.isConnected) return holder;      // the page was left
      r = await v1.upgradesCached(server.name);
    }
    show(r.upgrades);
  } catch (e) { /* only a hint */ }
  return holder;
}
