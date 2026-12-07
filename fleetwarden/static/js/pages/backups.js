// Backups of one server: taken with the server's own pg_dump / pg_dumpall / pg_basebackup, streamed over SSH and
// kept on the machine that runs the portal (the backup folder, one folder per server).
import { api, v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, toast, isLive } from '../ui.js';
import { card, empty } from '../layout.js';
import { withCredentials } from '../credentials.js';
import { pickFolder } from '../filepicker.js';
import { busyLine } from '../busy.js';
import { track } from '../notifications.js';

const human = (n) => {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${i ? v.toFixed(1) : v} ${u[i]}`;
};
const took = (s) => (s == null ? '' : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${(s / 3600).toFixed(1)} h`);
const KIND = { database: 'Database', all: 'All databases + roles', cluster: 'Full cluster (online)' };

export async function drawBackups({ server, body, store, href }) {
  const may = (p) => store.can(p, server);
  body.replaceChildren(busyLine('generic', { cls: 'busy pad' }));
  let data;
  try { data = await v1.backups(server.name); } catch (err) { body.replaceChildren(card('', empty('Backups could not be read', err.message))); return; }
  let open = null;
  const reload = async () => { data = await v1.backups(server.name); draw(); };
  // while a backup or a check of this server runs, the list follows it by itself
  let watching = null;
  const unwatch = () => { clearInterval(watching); watching = null; };
  const watch = () => {
    unwatch();
    watching = setInterval(async () => {
      if (!isLive(body)) { unwatch(); return; }
      try {
        const { operations } = await v1.operations();
        const busy = operations.some((o) => o.status === 'running' && (o.kind === 'backup' || o.kind === 'backup_verify') && o.servers.includes(server.name));
        if (!busy && !(data.backups || []).some((b) => b.status === 'running')) unwatch();
        await reload();
      } catch (e) { unwatch(); }
    }, 2000);
  };

  const chooseFolder = async () => {
    const path = await pickFolder({ title: 'Folder for backups (on the machine that runs the portal)', startAt: data.folder || '' });
    if (!path) return;
    try { await api.put('/api/settings', { settings: { backup_dir: path } }); toast('Backup folder saved.', 'ok'); await reload(); }
    catch (err) { toast(err.message, 'bad', 8000); }
  };

  const folderCard = () => card('Backup folder', h('div', { class: 'bd', style: 'display:flex;gap:12px;align-items:center;flex-wrap:wrap' },
    data.folder ? h('span', { class: 'mono', text: data.folder }) : h('span', { class: 'muted', text: 'Not chosen yet. Backups are kept on the machine that runs the portal, one folder per server.' }),
    store.can('settings.manage') ? h('button', { class: 'btn', type: 'button', onclick: chooseFolder }, icon('file', 14), data.folder ? 'Change...' : 'Choose folder...') : null,
    h('span', { class: 'muted', style: 'flex-basis:100%;font-size:12.5px', text: `Backups use the server's own ${data.family === 'mysql' ? (server.engine.id === 'mariadb' ? 'mariadb-dump' : 'mysqldump') : 'pg_dump'} (always the right version) and are streamed here over SSH. Nothing is installed or kept on the server.` })));

  function takeDialog() {
    const opts = data.options;
    const sel = (id, items, value) => h('select', { id }, items.map((x) => h('option', { value: x.id, text: x.label, selected: x.id === value })));
    const kind = sel('bk-kind', opts.kinds, 'database');
    const dbSel = h('select', { id: 'bk-db' }, h('option', { value: '', text: 'Loading databases...' }));
    const my = opts.family === 'mysql';                 // MySQL / MariaDB: SQL dumps; their own options
    const format = sel('bk-format', opts.formats, my ? 'sql' : 'custom');
    const formatAbout = h('div', { class: 'hint' });
    const comp = sel('bk-comp', opts.compressions, 'gzip');
    const level = h('input', { id: 'bk-level', type: 'number', style: 'max-width:90px' });
    const content = sel('bk-content', opts.contents, 'all');
    const jobs = h('input', { id: 'bk-jobs', type: 'number', min: 1, max: 16, value: 1, style: 'max-width:90px' });
    const text = (id, ph) => h('input', { id, placeholder: ph, spellcheck: 'false', autocomplete: 'off' });
    const incS = text('bk-ns', 'e.g. public, sales'); const excS = text('bk-xns', 'e.g. audit'); const incT = text('bk-t', 'e.g. sales.orders'); const excT = text('bk-xt', 'e.g. public.big_log');
    const box = (id, label) => h('label', { style: 'display:flex;gap:8px;align-items:center;font-weight:400' }, h('input', { id, type: 'checkbox' }), label);
    const noOwner = box('bk-o', 'No owner (-O): objects get the restoring user as owner');
    const noPriv = box('bk-x', 'No privileges (-x): leave out GRANT / REVOKE');
    const clean = box('bk-c', my ? 'Create the database on restore (--databases --add-drop-database)' : 'Clean and create on restore (--clean --if-exists --create)');
    const preview = h('pre', { class: 'mono oplog', style: 'max-height:140px', text: '' });
    // a full cluster backup has its own needs on the server (replication rights, WAL settings, sudo...): check them
    // as soon as it is chosen, and say what is optional (archive mode, binary log)
    const needs = h('div', { class: 'field', hidden: true });
    let needsOk = true; let needsFor = null;
    const checkNeeds = async () => {
      if (needsFor) return;
      needsFor = 'loading';
      needs.hidden = false;
      needs.replaceChildren(h('label', { text: 'What a full cluster backup needs' }), busyLine('generic', { cls: 'busy' }));
      try {
        const r = (await withCredentials(() => v1.backupRequirements(server.name))).requirements;
        needsOk = r.ok; needsFor = 'done';
        needs.replaceChildren(h('label', { text: r.ok ? 'What a full cluster backup needs: all in place' : 'What a full cluster backup needs: fix the items in red' }),
          h('div', { class: 'checks' }, r.checks.map((c) => {
            const st = c.ok ? 'ok' : c.blocking ? 'bad' : 'warn';
            return h('div', { class: `check-row ${st}` }, h('span', { class: 'ic' }, icon(st === 'ok' ? 'check' : 'warn', 16)),
              h('div', {}, h('strong', { text: c.name }), h('div', { class: 'muted', text: c.detail })));
          })));
      } catch (ex) { needsFor = null; needsOk = true; needs.replaceChildren(h('div', { class: 'muted', text: `The requirements could not be checked: ${ex.message}` })); }
      sync();
    };
    const err = h('div', { class: 'banner bad', hidden: true });
    const field = (label, control, hint) => h('div', { class: 'field' }, h('label', { text: label }), control, hint ? h('div', { class: 'hint', text: hint }) : null);
    const rows = {};
    const spec = () => ({ kind: kind.value, database: dbSel.value, format: format.value, compression: comp.value, level: level.value, content: content.value,
      jobs: jobs.value, include_schemas: incS.value, exclude_schemas: excS.value, include_tables: incT.value, exclude_tables: excT.value,
      no_owner: noOwner.querySelector('input').checked, no_privileges: noPriv.querySelector('input').checked, clean_create: clean.querySelector('input').checked });
    let timer = null;
    const sync = () => {
      const k = kind.value; const f = opts.formats.find((x) => x.id === format.value) || {};
      needs.hidden = k !== 'cluster';
      if (k === 'cluster') checkNeeds();
      rows.db.hidden = k !== 'database'; rows.format.hidden = k === 'cluster'; rows.content.hidden = k === 'cluster'; rows.adv.hidden = k === 'cluster';
      rows.jobs.hidden = k === 'cluster' || format.value !== 'directory';
      clean.hidden = !my && format.value !== 'plain';
      [incS, excS].forEach((x) => { x.closest('.field').hidden = my; });
      [noOwner, noPriv].forEach((x) => { x.hidden = my; });
      rows.jobs.hidden = rows.jobs.hidden || my;
      formatAbout.textContent = f.about || '';
      const c = opts.compressions.find((x) => x.id === comp.value);
      level.disabled = !c || !c.levels;
      if (c && c.levels) { level.min = c.levels[0]; level.max = c.levels[1]; if (!level.value || +level.value > c.levels[1]) level.value = c.default_level; }
      clearTimeout(timer);
      timer = setTimeout(async () => {
        try {
          const r = await v1.backupPreview(server.name, spec());
          err.hidden = r.ok; if (!r.ok) { err.replaceChildren(icon('warn'), h('div', { text: r.error })); }
          preview.textContent = r.ok ? r.command : '';
          start.disabled = !r.ok || !data.folder || (data.ready && !data.ready.ok) || (kind.value === 'cluster' && !needsOk);
        } catch (e) { /* the preview is a help only */ }
      }, 250);
    };
    // where it will be saved; the folder can be chosen right here the first time
    const folderLine = h('div', { class: 'field' });
    const drawFolder = () => folderLine.replaceChildren(h('label', { text: 'Save backups to' }),
      h('div', { style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
        data.folder ? h('span', { class: 'mono', text: `${data.folder}${/[\\/]$/.test(data.folder) ? '' : '/'}${server.name}/` })
          : h('span', { class: 'bad', text: 'No folder chosen yet (on the machine that runs the portal).' }),
        store.can('settings.manage') ? h('button', { class: 'btn', type: 'button', onclick: async () => {
          const path = await pickFolder({ title: 'Folder for backups (on the machine that runs the portal)', startAt: data.folder || '' });
          if (!path) return;
          try { await api.put('/api/settings', { settings: { backup_dir: path } }); data.folder = path; drawFolder(); sync(); reload().catch(() => {}); }
          catch (ex) { err.replaceChildren(icon('warn'), h('div', { text: ex.message })); err.hidden = false; }
        } }, icon('file', 14), data.folder ? 'Change...' : 'Choose folder...') : h('span', { class: 'muted', text: 'Ask someone who manages servers to choose it.' })));
    drawFolder();
    // backups sign in with the database user and password: say so before anything starts
    const notReady = data.ready && !data.ready.ok ? h('div', { class: 'banner warn' }, icon('warn'),
      h('div', { style: 'flex:1' }, h('strong', { text: 'Database sign-in needed. ' }), `${data.ready.reason} Set them on the Properties page, Database sign-in.`),
      store.can('servers.edit', server) ? h('a', { class: 'btn', href: href('database'), text: 'Open Properties', style: 'text-decoration:none', onclick: () => closeIt() }) : null) : null;
    const start = h('button', { class: 'btn primary', text: 'Start backup', onclick: async () => {
      start.disabled = true;
      try {
        const { operation } = await withCredentials(() => v1.startBackup(server.name, spec()));
        track(operation); closeIt(); toast('Backup started. Notifications shows its progress.', 'info');
        watch();
      } catch (ex) { start.disabled = false; err.replaceChildren(icon('warn'), h('div', { text: ex.message })); err.hidden = false; }
    } });
    rows.db = field('Database', dbSel);
    rows.format = field('Format (-F)', format, null); rows.format.appendChild(formatAbout);
    rows.content = field('Content', content);
    rows.jobs = field('Parallel jobs (-j)', jobs, 'Tables are dumped this many at a time. Directory format only.');
    rows.adv = h('details', {}, h('summary', { style: 'cursor:pointer;margin-bottom:10px', text: my ? 'Tables and options' : 'Schemas, tables and options' }),
      field('Only these schemas (-n)', incS, 'Comma separated. Patterns like sales_* are allowed.'), field('Leave out schemas (-N)', excS),
      field('Only these tables (-t)', incT), field('Leave out tables (-T)', excT), h('div', { style: 'display:grid;gap:8px' }, noOwner, noPriv, clean));
    let closeIt = () => {};
    dialog({
      wide: true, title: `Take a backup of ${server.name}`,
      body: h('div', {}, notReady, err, folderLine, field('What', kind), rows.db, rows.format,
        h('div', { style: 'display:grid;grid-template-columns:1fr auto;gap:12px' }, field('Compression', comp), field('Level', level)),
        rows.content, rows.jobs, rows.adv,
        h('div', { class: 'field' }, h('label', { text: 'Will run on the server (password passed privately, never on the command line)' }), preview), needs),
      actions: (close) => { closeIt = close; return [h('button', { class: 'btn', text: 'Cancel', onclick: close }), start]; },
    });
    [kind, dbSel, format, comp, level, content, jobs, incS, excS, incT, excT].forEach((x) => x.addEventListener(x.tagName === 'INPUT' ? 'input' : 'change', sync));
    [noOwner, noPriv, clean].forEach((x) => x.addEventListener('change', sync));
    v1.databases(server.name).then((r) => {
      const names = (r.databases || []).map((d) => d.name).filter((n) => n && !/^template[01]$/.test(n));
      dbSel.replaceChildren(...(names.length ? names.map((n) => h('option', { value: n, text: n })) : [h('option', { value: '', text: 'No databases found' })]));
      sync();
    }).catch(() => { dbSel.replaceChildren(h('option', { value: '', text: 'The list could not be read' })); sync(); });
    sync();
  }

  // the backup's own log: every step with its time; also kept as backup.log next to the backup files
  const showLog = async (b) => {
    let r;
    try { r = await v1.backupLog(server.name, b.id); } catch (err) { toast(err.message, 'bad'); return; }
    const lines = r.lines || [];
    const fmt = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const asText = lines.map(([ts, text]) => `${new Date(ts * 1000).toLocaleString()}  ${text}`).join('\n');
    // the tool's own lines (pg_dump: ..., -- Retrieving table structure ..., mariadb-backup [..]) are quieter than the portal's steps
    const kindOf = (text) => (/^FAILED|PROBLEMS FOUND|NOT readable|does not match|incomplete|: error:|ERROR/.test(text) ? 'bad'
      : /warning:|Warning|Not enough|without their passwords/.test(text) ? 'warn'
        : /^Done|intact|Checksum matches/.test(text) ? 'ok'
          : /^(pg_dump|pg_dumpall|pg_basebackup|mysqldump|mariadb-dump|mariadb-backup|xtrabackup)\b|^-- |^\[\d+\]|^\d{6} /.test(text) ? 'tool' : '');
    const rowStyle = 'display:flex;gap:12px;padding:2px 12px;border-left:3px solid transparent';
    dialog({
      wide: true, title: `Backup log: ${b.kind === 'database' ? `database ${(b.spec || {}).database}` : KIND[b.kind] || b.kind}`,
      body: h('div', {},
        h('div', { class: 'muted', style: 'margin-bottom:8px', text: `${new Date(b.started * 1000).toLocaleString()} · ${b.by || ''} · ${({ done: 'Done', failed: 'Failed', running: 'Running' })[b.status] || b.status}${b.seconds != null ? ` · ${took(b.seconds)}` : ''}` }),
        lines.length ? h('div', { class: 'bklog', style: 'font-family:ui-monospace,Consolas,monospace;font-size:12.5px;max-height:55vh;overflow:auto;padding:8px 0;border:1px solid var(--border);border-radius:6px;background:var(--surface-2)' },
          lines.map(([ts, text]) => h('div', { class: `ln ${kindOf(text)}`, style: rowStyle },
            h('span', { class: 'ts', style: 'flex:0 0 78px;color:var(--muted)', text: fmt(ts) }),
            h('span', { class: 'tx', style: 'flex:1;min-width:0;white-space:pre-wrap;overflow-wrap:anywhere', text }))))
          : h('p', { class: 'muted', text: b.error ? `This backup was taken before logs were kept. Its error: ${b.error}` : 'This backup was taken before logs were kept.' }),
        h('div', { class: 'muted', style: 'margin-top:8px;font-size:12px', text: `Also saved as backup.log in ${b.path || 'the backup folder'}` })),
      actions: (close) => [h('button', { class: 'btn', text: 'Copy', onclick: () => copy(asText) }), h('button', { class: 'btn primary', text: 'Close', onclick: close })],
    });
  };
  const remove = async (b) => {
    if (!(await confirmDialog({ title: 'Delete this backup?', message: `${b.id} (${human(b.size)}) is deleted from ${data.folder}. This cannot be undone.`, confirmLabel: 'Delete', danger: true }))) return;
    try { await v1.deleteBackup(server.name, b.id); toast('Backup deleted.', 'ok'); await reload(); } catch (err) { toast(err.message, 'bad'); }
  };
  const copy = async (text) => { try { await navigator.clipboard.writeText(text); toast('Copied.', 'ok'); } catch (e) { toast('Select the text and copy it with Ctrl+C.', 'info'); } };

  function details(b) {
    return h('tr', { class: 'detail' }, h('td', { colspan: 7 },
      b.error ? h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: b.error })) : null,
      h('div', { class: 'muted', style: 'margin-bottom:4px', text: 'Files' }),
      h('table', { class: 'grid', style: 'margin-bottom:10px' }, h('tbody', {}, (b.files || []).map((f) => h('tr', {},
        h('td', { class: 'mono', text: f.name }), h('td', { text: human(f.size) }), h('td', { class: 'mono muted', style: 'font-size:12px', text: `SHA-256 ${f.sha256}` }))))),
      b.verified ? h('div', { style: 'margin-bottom:10px' }, (b.verified.results || []).map((r) => h('div', { class: r.ok ? '' : 'bad' }, `${r.ok ? '✓' : '✗'} ${r.file}: ${r.detail}`))) : null,
      h('div', { class: 'muted', text: 'Command' }), h('pre', { class: 'mono oplog', text: b.command || '' }),
      h('div', { class: 'muted', style: 'margin-top:10px', text: 'To restore by hand (the portal never restores by itself)' }),
      h('pre', { class: 'mono oplog', text: (b.restore || []).join('\n') }),
      h('button', { class: 'linkbtn', type: 'button', text: 'Copy the restore commands', onclick: () => copy((b.restore || []).join('\n')) }),
      h('div', { class: 'muted', style: 'margin-top:8px;font-size:12px', text: `Folder: ${b.path || `${data.folder}/${server.name}/${b.id}`} · tools: ${b.tool_version || ''}` })));
  }

  function draw() {
    const list = data.backups || [];
    const statusChip = (b) => h('span', { class: `chip ${b.status === 'done' ? 'ok' : b.status === 'running' ? 'warn' : 'bad'}`, text: { done: 'Done', running: 'Running', failed: 'Failed' }[b.status] || b.status });
    const table = h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Taken', 'What', 'Format', 'Size', 'Took', 'By', 'Status', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, list.flatMap((b) => {
        const s = b.spec || {};
        const what = b.kind === 'database' ? `Database ${s.database}` : KIND[b.kind] || b.kind;
        const fmt = b.kind === 'cluster' ? `tar${s.compression === 'gzip' ? ' + gzip' : ''}` : `${s.format}${s.compression && s.compression !== 'none' ? ` + ${s.compression}` : ''}`;
        const tr = h('tr', { style: 'cursor:pointer', onclick: (e) => { if (e.target.closest('button')) return; open = open === b.id ? null : b.id; draw(); } },
          h('td', { title: new Date(b.started * 1000).toLocaleString(), text: `${new Date(b.started * 1000).toLocaleString()}` }), h('td', { text: what }), h('td', { text: fmt }),
          h('td', { text: b.status === 'running' ? (b.progress ? `${human(b.progress.bytes)} so far` : '...') : human(b.size) }),
          h('td', { text: b.status === 'running' ? took(Date.now() / 1000 - b.started) : took(b.seconds) }), h('td', { text: b.by || '' }),
          h('td', {}, b.status === 'running' ? h('span', { class: 'chip warn', style: 'display:inline-flex;gap:6px;align-items:center' }, h('span', { class: 'spin' }), 'Running') : statusChip(b),
            b.status === 'failed' && b.error ? h('div', { class: 'bad', style: 'font-size:12px;margin-top:4px;white-space:normal;max-width:280px', text: b.error.split('\n')[0].slice(0, 160) }) : null),
          h('td', { style: 'white-space:nowrap;text-align:right' }, h('button', { class: 'btn', type: 'button', style: 'margin-right:6px', text: 'Log', title: 'Every step of this backup, with its time', onclick: () => showLog(b) }),
            may('backups.delete') && b.status !== 'running' ? h('button', { class: 'btn', type: 'button', text: 'Delete', onclick: () => remove(b) }) : null));
        return open === b.id ? [tr, details(b)] : [tr];
      })));
    // a running backup: what it is writing now, how much, for how long (updated by the watch every 2 s)
    const run = list.find((b) => b.status === 'running');
    const live = run ? h('div', { class: 'banner info', style: 'align-items:center' }, h('span', { class: 'spin' }),
      h('div', { style: 'flex:1' }, h('strong', { text: `Backup running: ${run.kind === 'database' ? `database ${(run.spec || {}).database}` : KIND[run.kind] || run.kind}. ` }),
        run.progress ? `Writing ${run.progress.file}: ${human(run.progress.bytes)} so far, ${took(Date.now() / 1000 - run.started)} since it started.` : 'Starting...'),
      h('span', { class: 'muted', style: 'font-size:12px', text: 'You can leave this page; Notifications says when it is done.' })) : null;
    if (run && !watching) watch();
    body.replaceChildren(folderCard(), ...(live ? [live] : []),
      h('div', { class: 'cmdbar' },
        may('backups.run') ? h('button', { class: 'cmd primary', disabled: !server.enabled, title: server.enabled ? 'Choose what to back up, the format and the folder' : 'Include the server in fleet operations first', onclick: takeDialog }, icon('plus'), 'Take backup') : null,
        h('button', { class: 'cmd', onclick: () => reload() }, icon('refresh'), 'Refresh')),
      card('', list.length ? h('div', { class: 'tablewrap' }, table)
        : empty('No backups yet', `Click "Take backup" to choose: one database, all databases ${data.family === 'mysql' ? 'and users' : 'and roles'}, or the full server online; the format (${(data.options.formats || []).map((f) => f.label.split(' (')[0]).join(', ')}), compression, and the folder to keep them in.`), `${list.length} ${list.length === 1 ? 'backup' : 'backups'}`));
  }
  draw();
  if ((data.backups || []).some((b) => b.status === 'running')) watch();
}
