// "Detect": connects with what the form holds (nothing is saved) and fills the Database fields from the server.
import { api } from './api.js';
import { h, icon } from './ui.js';
import { diagnosisBlock } from './layout.js';

const line = (ok, text) => h('div', { class: `check-line ${ok === true ? 'ok' : ok === false ? 'bad' : 'skip'}` },
  icon(ok === true ? 'check' : ok === false ? 'x' : 'chevron', 15), h('span', { text }));

export async function runProbe(form, { onChosen } = {}) {
  const box = form.probeBox;
  box.replaceChildren(h('div', { class: 'banner info kept' }, icon('refresh'), h('div', {}, h('strong', { text: 'Checking the server... ' }),
    'The fields below are filled in from what it finds, and unlock when the check is done. Nothing is saved yet.')));
  form.lockDatabase(true);
  let p;
  try { p = (await api.post('/api/v1/servers/probe', form.read())).probe; } catch (err) {
    form.lockDatabase(false);
    box.replaceChildren(h('div', { class: 'banner bad' }, icon('warn'), h('div', { text: `${err.message} Fill in the fields by hand, or correct the connection and check again.` })), retry(form, onChosen));
    return null;
  }
  form.lockDatabase(false);
  const d = p.detected || {};
  form.setServices(p.services || []);
  const items = [line(p.reach && p.reach.ok, p.reach && p.reach.ok ? 'Reached the server and signed in' : 'Could not reach or sign in to the server')];
  if (p.reach && p.reach.ok) {
    items.push(line(p.privilege ? p.privilege.ok : null, p.privilege ? (p.privilege.ok ? 'Switched to the database account' : 'Could not switch to the database account')
      : 'Database account not checked (no password entered for it)'));
    const running = (d.instances || []).length;
    items.push(line(running ? true : null, running ? `${running} database ${running === 1 ? 'instance' : 'instances'} running` : 'No running database instance found'));
    if (p.signin) items.push(line(p.signin.ok, p.signin.ok ? 'Signed in to the database' : p.signin.ok === null ? p.signin.detail : `Signing in to the database failed: ${p.signin.detail}`));
    if (p.reader) items.push(line(p.reader.ok, p.reader.ok ? 'Signed in as the SQL reader user' : `The SQL reader user could not sign in: ${p.reader.detail}`));
  }
  const parts = [h('div', { class: 'card', style: 'margin-bottom:16px' }, h('div', { class: 'hd' }, 'What the portal found', h('span', { class: 'muted' }, retry(form, onChosen))),
    h('div', { class: 'bd' }, items))];
  if (p.backups) parts.push(backupCard(p.backups));
  if (p.diagnosis) parts.push(diagnosisBlock(p.diagnosis));
  [p.signin, p.reader, p.backups && p.backups.signin].forEach((x) => { if (x && !x.ok && x.diagnosis) parts.push(diagnosisBlock(x.diagnosis)); });
  if (d.ambiguous) {
    parts.push(h('div', { class: 'card', style: 'margin-bottom:16px' }, h('div', { class: 'hd' }, 'Several instances run on this server: choose this entry\'s'),
      h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
        h('thead', {}, h('tr', {}, ['Port', 'Data folder', 'Programs', ''].map((x) => h('th', { text: x })))),
        h('tbody', {}, (d.instances || []).map((inst) => h('tr', {}, h('td', { class: 'mono', text: inst.port || 'unknown' }), h('td', { class: 'mono', text: inst.data_dir || 'unknown' }),
          h('td', { class: 'mono muted', text: inst.bin_dir || '' }),
          h('td', {}, h('button', { class: 'btn', type: 'button', text: 'Use this one', disabled: !inst.port && !inst.data_dir, onclick: () => {
            form.fillFrom({ port: inst.port, data_dir: inst.data_dir }, true);
            runProbe(form, { onChosen });
            if (onChosen) onChosen();
          } }))))))),
      (d.instances || []).some((i) => !i.port || !i.data_dir) ? h('div', { class: 'bd muted', text: 'Some details are unknown: enter the Linux password of the database account on the Connection step to read them.' }) : null));
  } else {
    form.fillFrom(d);
    form.showRun(p.plan ? (p.plan.unit ? `Run by the system service ${p.plan.unit}.` : (d.instances || []).length ? 'Started by hand: the portal will use pg_ctl.' : '') : '');
  }
  box.replaceChildren(...parts);
  return p;
}

function retry(form, onChosen) {
  return h('button', { class: 'linkbtn', type: 'button', text: 'Detect again', onclick: () => runProbe(form, { onChosen }) });
}

// Backups use the server's own pg_dump (always the right version) and stream the file to the portal machine over SSH.
function backupCard(b) {
  const rows = [line(b.tool.ok, `pg_dump on the server: ${b.tool.detail}`)];
  if (b.signin) rows.push(line(b.signin.ok, b.signin.ok ? b.signin.detail : `Signing in for backups failed: ${b.signin.detail}`));
  else rows.push(line(null, 'Sign-in for backups not tested yet: enter the database user and password.'));
  const ready = b.tool.ok && b.signin && b.signin.ok;
  return h('div', { class: 'card', style: 'margin-bottom:16px' }, h('div', { class: 'hd' }, 'Backups'),
    h('div', { class: 'bd' }, rows, h('p', { class: ready ? '' : 'muted', style: `margin:10px 0 0;font-weight:${ready ? 600 : 400}`,
      text: ready ? 'Backups will use the server\'s own pg_dump and be streamed to the machine that runs the portal over SSH. Nothing is installed or stored on the server.'
        : 'Backups are not ready yet (see above).' })));
}
