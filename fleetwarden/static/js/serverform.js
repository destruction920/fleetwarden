// Server form shared by the create wizard and the server's settings pages.
//
// Layout follows the Azure "create a resource" pattern: sections with a title and one line of
// context, then rows with the label on the left and the control on the right. Explanations live
// in an info tooltip beside the label, so the page stays short.
//
// Labels, help text, options and validation all come from the catalogue the API serves; this file
// only decides where things go. Panels: basics, connection, database, tags.
import { h, icon } from './ui.js';
import { pickFile } from './filepicker.js';
import { createCredentialDialog } from './credentialdialog.js';
import { tagLine } from './tagedit.js';

const SSH = ['ssh', 'ssh_password'];
const NEW_LOGIN = '__new__';

function infoTip(text) {
  return text ? h('span', { class: 'tip', tabindex: '0', role: 'img', 'aria-label': text, 'data-tip': text }, icon('info', 14)) : null;
}

// One form row. `control` is the element that carries the value; `shown` is what is drawn (control plus buttons).
function row({ key, label, help, required, control, shown, note }) {
  const err = h('div', { class: 'err', hidden: true });
  const inh = h('div', { class: 'inh', hidden: true });
  const labelText = h('span', { text: label });
  const noteEl = h('div', { class: 'note', text: note || '', hidden: !note });
  let reqMark = null;
  const root = h('div', { class: 'frow', 'data-field': key },
    h('label', { class: 'flabel', for: control.id || null }, labelText, (reqMark = h('span', { class: 'req', text: ' *', hidden: !required })), infoTip(help)),
    h('div', { class: 'fctl' }, shown || control, noteEl, inh, err));
  const api = {
    root, control,
    setError(msg) {
      err.hidden = !msg; err.replaceChildren(...(msg ? [icon('warn', 14), msg] : []));
      control.classList.toggle('bad', !!msg);
      if (msg) control.setAttribute('aria-invalid', 'true'); else control.removeAttribute('aria-invalid');
    },
    setInherited(text) { inh.hidden = !text; inh.textContent = text || ''; },
    setNote(text) { noteEl.hidden = !text; noteEl.textContent = text || ''; },
    setRequired(on) { reqMark.hidden = !on; },
    setText({ label: l, placeholder }) {
      if (l) labelText.textContent = l;
      if (placeholder != null) control.placeholder = placeholder;
    },
  };
  ['input', 'change'].forEach((ev) => control.addEventListener(ev, () => { if (!err.hidden) api.setError(''); }));
  return api;
}

function textInput(id, value, extra = {}) {
  return h('input', { id, type: 'text', value: value || '', autocomplete: 'off', spellcheck: 'false', ...extra });
}

// Inline radio buttons that behave like one control with a `.value`.
function radios(id, options, value) {
  const box = h('div', { class: 'radios', id, role: 'radiogroup' });
  let current = value;
  Object.defineProperty(box, 'value', {
    get: () => current,
    set: (v) => { current = v; box.querySelectorAll('input').forEach((i) => { i.checked = i.value === v; }); },
  });
  options.forEach((o) => box.appendChild(h('label', {},
    h('input', { type: 'radio', name: id, value: o.value, checked: o.value === value, onchange: () => { current = o.value; box.dispatchEvent(new Event('change', { bubbles: true })); } }),
    h('span', { text: o.label }))));
  return box;
}

function credentialOptions(spec, value, credentials) {
  return credentials.filter((c) => c.kind === spec.kind)
    .map((c) => h('option', { value: c.name, text: c.username ? `${c.name} (${c.username})` : c.name, selected: c.name === value }));
}

export function credentialSelect(spec, value, credentials) {
  return h('select', { id: `f-${spec.key}` }, h('option', { value: '', text: 'None' }), credentialOptions(spec, value, credentials));
}

function withButton(control, button) { return h('div', { class: 'inputrow' }, control, button); }

function browseButton(label, control) {
  return h('button', {
    type: 'button', class: 'btn', title: 'Choose a file on the machine that runs the portal',
    onclick: async () => {
      const path = await pickFile({ title: `Select ${label.toLowerCase()}`, startAt: control.value });
      if (path) { control.value = path; control.dispatchEvent(new Event('input', { bubbles: true })); }
    },
  }, 'Browse');
}

function newCredentialButton(spec, select) {
  return h('button', {
    type: 'button', class: 'btn', title: 'Save a new one without leaving this page',
    onclick: async () => {
      const made = await createCredentialDialog(spec.kind);
      if (!made) return;
      select.appendChild(h('option', { value: made.name, text: made.username ? `${made.name} (${made.username})` : made.name }));
      select.value = made.name; select.dispatchEvent(new Event('change', { bubbles: true }));
    },
  }, 'Create new');
}

export function buildServerForm({ catalog, fleet, server, credentials = [] }) {
  const s = server || { name: '', engine: { id: '' }, version: '', address: '', connection: 'ssh', settings: {}, custom: {} };
  const fleetSettings = (fleet && fleet.settings) || {};
  const methods = catalog.connection.methods;
  const specOf = (key) => catalog.settings.find((x) => x.key === key);
  const fields = {};
  let method = s.connection || 'ssh';

  const section = (title, desc, ...children) => h('section', { class: 'fsec' },
    h('h3', { text: title }), desc ? h('p', { text: desc }) : null, children);

  // a row built from a catalogue entry
  function settingRow(key, opts = {}) {
    const spec = specOf(key);
    if (!spec) {        // a setting this portal version does not offer: an empty, hidden row keeps the page working
      const f = row({ key, label: key, control: textInput(`f-${key}`, '') });
      f.root.hidden = true; f.missing = true;
      return f;
    }
    const value = s.settings[key];
    let control; let shown;
    if (spec.type === 'credential') {
      control = credentialSelect(spec, value, credentials);
      shown = withButton(control, newCredentialButton(spec, control));
    } else if (spec.type === 'select' && spec.default) {
      control = radios(`f-${key}`, spec.options, value || fleetSettings[key] || spec.default);
    } else if (spec.type === 'select') {
      control = h('select', { id: `f-${key}` }, h('option', { value: '', text: 'Not set' }),
        spec.options.map((o) => h('option', { value: o.value, text: o.label, selected: o.value === value })));
    } else {
      control = textInput(`f-${key}`, value, { type: spec.type === 'number' ? 'number' : 'text', placeholder: spec.placeholder || '', min: spec.min, max: spec.max });
      if (spec.local_file) shown = withButton(control, browseButton(spec.label, control));
    }
    const f = row({ key, label: opts.label || spec.label, help: spec.description, control, shown, note: opts.note });
    const inherited = fleetSettings[key];
    if (inherited && !value && !(spec.type === 'select' && spec.default)) {
      f.setInherited(`Fleet default: ${inherited}`);
      control.addEventListener('input', () => f.setInherited(control.value ? '' : `Fleet default: ${inherited}`));
    }
    fields[key] = f;
    return f;
  }

  // ------------------------------------------------------------------ basics
  const name = row({ key: 'name', label: 'Server name', required: true, help: 'A short unique name for this server in the portal. Letters, digits, dots, dashes and underscores.',
    control: textInput('f-name', s.name, { maxlength: 63 }) });
  const engineSel = h('select', { id: 'f-engine' },
    h('option', { value: '', text: 'Select an engine', disabled: true, selected: !s.engine.id }),
    catalog.engines.map((e) => h('option', { value: e.id, text: e.name, selected: e.id === s.engine.id })));
  const engine = row({ key: 'engine', label: 'Database engine', required: true, help: 'The database product that runs on this server.', control: engineSel });
  const version = row({ key: 'version', label: 'Version', help: 'The major version of the database. Optional.', control: textInput('f-version', s.version) });
  Object.assign(fields, { name, engine, version });

  // -------------------------------------------------------------- connection
  const typeSel = h('select', { id: 'f-connection' }, methods.filter((m) => m.value !== 'ssh_password')
    .map((m) => h('option', { value: m.value, text: m.label, selected: m.value === (SSH.includes(method) ? 'ssh' : method) })));
  const type = row({ key: 'connection', label: 'Connection type', required: true, control: typeSel, note: ' ' });
  const address = row({ key: 'address', label: 'Host name or IP address', control: textInput('f-address', s.address) });
  fields.address = address;
  const port = settingRow('ssh_port');
  const namespace = settingRow('namespace');

  // sign-in
  const auth = row({ key: 'auth', label: 'Authentication type',
    control: radios('f-auth', [{ value: 'ssh', label: 'SSH key' }, { value: 'ssh_password', label: 'Password' }], SSH.includes(method) ? method : 'ssh') });
  const user = settingRow('ssh_user');
  const key = settingRow('ssh_key', { note: 'OpenSSH or PuTTY (.ppk) key. Leave empty to use your default key or SSH agent.' });
  const hasPass = !!s.settings.ssh_key_passphrase;
  const keyPassInput = h('input', { id: 'f-key-pass', type: 'password', autocomplete: 'new-password', spellcheck: 'false', placeholder: hasPass ? 'Saved (type to replace)' : '' });
  const keyPass = row({ key: 'key_passphrase', label: 'Key passphrase', control: keyPassInput,
    help: 'Only if the key file is protected with a passphrase. It is stored encrypted and never shown again.',
    note: hasPass ? 'A passphrase is saved. Leave empty to keep it.' : 'Leave empty if the key has no passphrase.' });
  fields.key_passphrase = keyPass;

  const loginSpec = specOf('ssh_credential');
  const saved = credentials.filter((c) => c.kind === loginSpec.kind);
  const loginSel = h('select', { id: 'f-ssh_credential' },
    h('option', { value: NEW_LOGIN, text: 'Enter a username and password', selected: !s.settings.ssh_credential }),
    credentialOptions(loginSpec, s.settings.ssh_credential, credentials));
  const login = row({ key: 'ssh_credential', label: 'Login', help: 'Type a username and password for this server, or reuse a login that is already saved.', control: loginSel });
  login.root.hidden = saved.length === 0;      // nothing saved yet: just ask for the username and password
  const loginUser = row({ key: 'login_username', label: 'Username', required: true, help: 'The account the portal signs in with on the server.', control: textInput('f-login-user', '') });
  const passInput = h('input', { id: 'f-login-pass', type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
  const loginPass = row({ key: 'login_password', label: 'Password', required: true, control: passInput,
    help: 'Stored encrypted on the machine that runs the portal. It is never shown again.' });
  Object.assign(fields, { ssh_credential: login, login_username: loginUser, login_password: loginPass });

  // permissions
  const priv = settingRow('privilege_method');
  // the password the chosen method needs is typed here once and saved for this server
  const usualAccount = () => (catalog.engines.find((e) => e.id === engineSel.value) || {}).os_user || '';
  const acct = settingRow('service_account', { note: 'A Linux login on the server, not a database user.' });
  const accountName = () => acct.control.value.trim() || fleetSettings.service_account || usualAccount() || 'database';
  const savedAcct = !!s.settings.service_credential; const savedRoot = !!s.settings.privilege_credential;
  const pw = (id, saved) => h('input', { id, type: 'password', autocomplete: 'new-password', spellcheck: 'false', placeholder: saved ? 'Saved (type to replace)' : '' });
  const acctInput = pw('f-acct-pass', savedAcct); const rootInput = pw('f-root-pass', savedRoot);
  const acctPass = row({ key: 'account_password', label: 'Password', control: acctInput,
    help: 'The Linux (operating-system) password: what you would type for su or sudo in a terminal on the server. It is not a database password. Stored encrypted for this server and never shown again.' });
  const rootPass = row({ key: 'root_password', label: 'Linux password of "root" (optional)', control: rootInput,
    help: 'Lets the portal use the system service (systemctl) to start and stop the database. Without it, PostgreSQL is started and stopped with pg_ctl as the database account.',
    note: 'Optional. Without it, start and stop use pg_ctl.' });
  Object.assign(fields, { account_password: acctPass, root_password: rootPass });
  const privNotes = { sudo: 'Uses the sudo rights of the user the portal signs in as.', su: 'Switches to the database account with that account\'s password.' };

  // jump server
  const jumpBox = h('input', { type: 'checkbox', id: 'f-usejump', checked: !!(s.settings.ssh_jump || s.settings.ssh_jump_key) });
  const useJump = row({ key: 'usejump', label: 'Jump server', help: 'A jump server (also called a bastion) is a machine you must sign in to first to reach servers on a private network.',
    control: jumpBox, shown: h('label', { class: 'check' }, jumpBox, h('span', { text: 'Connect through a jump server' })) });
  const jump = settingRow('ssh_jump', { label: 'Jump server address' });
  jump.control.placeholder = 'user@host';
  const jumpKey = settingRow('ssh_jump_key', { label: 'Jump server key file', note: 'Leave empty to use your default key or SSH agent.' });

  const signInSection = section('Sign-in', 'The account the portal uses on the server.', auth.root, user.root, key.root, keyPass.root, login.root, loginUser.root, loginPass.root);
  const permSection = section('Permissions', 'How the portal gets the rights of the Linux account that runs the database. These are logins of the server, not database users.', priv.root, acct.root, acctPass.root, rootPass.root);
  const networkSection = section('Network', null, useJump.root, jump.root, jumpKey.root);

  function apply() {
    const isSsh = SSH.includes(method);
    const m = methods.find((x) => x.value === method);
    type.setNote(isSsh ? 'A Linux server that the portal reaches over SSH.' : m.description);
    address.root.hidden = !m.address;
    if (m.address) address.setText({ label: m.address.label, placeholder: '' });
    port.root.hidden = !isSsh;
    namespace.root.hidden = method !== 'kubernetes';
    signInSection.hidden = !isSsh;
    networkSection.hidden = !isSsh;
    const keyAuth = method === 'ssh';
    user.root.hidden = !keyAuth; key.root.hidden = !keyAuth; keyPass.root.hidden = !keyAuth || !key.control.value.trim();
    const typed = !keyAuth && loginSel.value === NEW_LOGIN;
    login.root.hidden = keyAuth || saved.length === 0;
    loginUser.root.hidden = !typed; loginPass.root.hidden = !typed;
    jump.root.hidden = !jumpBox.checked; jumpKey.root.hidden = !jumpBox.checked;
    priv.setNote(privNotes[priv.control.value] || '');
    const su = priv.control.value === 'su';
    acctPass.root.hidden = !isSsh; rootPass.root.hidden = !isSsh || !su;
    acct.control.placeholder = usualAccount();
    acctPass.setText({ label: su ? `Linux password of "${accountName()}"` : 'sudo password' });
    acctPass.setRequired(su && !savedAcct);          // su cannot work without it, so it is asked for here, once
    acctPass.setNote(savedAcct ? 'A password is saved. Leave empty to keep it.'
      : su ? `The password of the Linux account "${accountName()}" on the server (what "su - ${accountName()}" asks for).`
        : (method === 'ssh_password' ? 'Leave empty: the sign-in password is used.' : 'The Linux password of the user the portal signs in as. Only if sudo asks for one; leave empty otherwise.'));
  }
  typeSel.addEventListener('change', () => { method = typeSel.value === 'ssh' ? auth.control.value : typeSel.value; apply(); });
  auth.control.addEventListener('change', () => { method = auth.control.value; apply(); });
  loginSel.addEventListener('change', apply);
  jumpBox.addEventListener('change', apply);
  key.control.addEventListener('input', apply);
  priv.control.addEventListener('change', apply);
  acct.control.addEventListener('input', apply);
  engineSel.addEventListener('change', apply);

  // ------------------------------------------------- configuration file and tags
  // what the portal found on the server is shown in the empty fields, so it is clear nothing has to be typed
  const found = (server && server.detected) || {};
  const configRow = settingRow('config_file');
  if (found.config_file && !configRow.control.value) configRow.control.placeholder = `Detected: ${found.config_file}`;
  configRow.setNote('Filled in from the server. Correct it only if it is wrong.');
  const detectRows = [configRow.root];
  const tagRows = h('div');
  const addTag = (k = '', v = '') => tagRows.appendChild(tagLine({ name: k, value: v, onRemove: (line) => line.remove() }));
  if (!server) addTag();

  // ------------------------------------------------------------ database
  // Port and data folder say WHICH database instance this entry is; the rest says how to run it.
  // The portal fills them from the server (Detect), and they can be corrected by hand.
  const isPg = () => ((catalog.engines.find((e) => e.id === engineSel.value) || {}).family || 'postgresql') === 'postgresql';
  const dbPort = settingRow('port'); const dataDir = settingRow('data_dir'); const client = settingRow('client_path');
  const serviceSel = h('select', { id: 'f-service_name' });
  const setServices = (list, keep = serviceSel.value || s.settings.service_name || '') => {
    const opts = [h('option', { value: '', text: 'Automatic (the portal finds it)' })];
    (list || []).forEach((x) => opts.push(h('option', { value: x.name,
      text: `${x.name}${x.active ? ' (running)' : ''}${x.data_dir ? ' - ' + x.data_dir : ''}${x.port ? ', port ' + x.port : ''}` })));
    if (keep && !(list || []).some((x) => x.name === keep)) opts.push(h('option', { value: keep, text: `${keep} (set by hand)` }));
    serviceSel.replaceChildren(...opts);
    serviceSel.value = keep;
  };
  setServices([]);
  const serviceRow = row({ key: 'service_name', label: 'Service name', control: serviceSel,
    help: 'The system service (systemd unit) that runs this database, for example postgresql-16. Only needed when the server has several; if the database was started by hand there is none.',
    note: 'Leave on Automatic unless the portal picks the wrong one. The list shows the database services found on the server.' });
  fields.service_name = serviceRow;
  const control = settingRow('control_method');
  dbPort.control.placeholder = ''; dataDir.control.placeholder = '';
  dbPort.setRequired(true);
  const markData = () => dataDir.setRequired(isPg());
  engineSel.addEventListener('change', markData); markData();
  const runInfo = h('div', { class: 'note', text: '' });
  const probeBox = h('div', { class: 'probe' });
  const fillFrom = (det, force = false) => {
    const put = (f, v) => { if (v && (force || !f.control.value)) { f.control.value = v; f.control.dispatchEvent(new Event('input', { bubbles: true })); } };
    put(dbPort, det.port); put(dataDir, det.data_dir); put(client, det.client_path);
    if (configRow) put(configRow, det.config_file);
    if (det.version && !version.control.value) version.control.value = det.version;
  };
  if (server) {             // an existing server: show what was found where nothing is set
    [['port', dbPort], ['data_dir', dataDir], ['client_path', client]].forEach(([k, f]) => {
      if (found[k] && !f.control.value) f.control.placeholder = `Detected: ${found[k]}`;
    });
  }
  // How the portal signs in to the database: always one way, a database user and its password, over TCP on the
  // server itself (127.0.0.1, or the Database address). Both are typed here and saved encrypted for this server.
  const defDb = settingRow('default_database');
  const dbHost = settingRow('db_host');
  const credByName = (n) => credentials.find((c) => c.name === n);
  const savedDb = s.settings.db_credential ? credByName(s.settings.db_credential) : null;
  const savedReader = s.settings.reader_credential ? credByName(s.settings.reader_credential) : null;
  const text = (id, value) => h('input', { id, value: value || '', spellcheck: 'false', autocomplete: 'off' });
  const dbUserIn = text('f-db-user', savedDb && savedDb.username);
  const dbPassIn = pw('f-db-pass', !!savedDb);
  const rdUserIn = text('f-reader-user', savedReader && savedReader.username);
  const rdPassIn = pw('f-reader-pass', !!savedReader);
  const dbUser = row({ key: 'db_user', label: 'Database user', control: dbUserIn, required: true,
    help: 'A database account with administrator rights, for example postgres (PostgreSQL) or a MySQL/MariaDB user with full rights. The portal signs in with it to check the database, read its state, change parameters and create the read-only user.' });
  const dbPass = row({ key: 'db_password', label: 'Password', control: dbPassIn, required: !savedDb,
    note: savedDb ? 'A password is saved. Leave empty to keep it.' : 'Stored encrypted for this server and never shown again.' });
  const rdUser = row({ key: 'reader_user', label: 'SQL reader user', control: rdUserIn,
    help: 'A read-only database user the SQL reader signs in with, so its queries never run with full rights. Leave empty to use the database user above (still in read-only sessions). On a saved server, Properties can create this user for you.',
    note: 'Optional.' });
  const rdPass = row({ key: 'reader_password', label: 'SQL reader password', control: rdPassIn,
    note: savedReader ? 'A password is saved. Leave empty to keep it.' : '' });
  Object.assign(fields, { db_user: dbUser, db_password: dbPass, reader_user: rdUser, reader_password: rdPass });
  const readerBox = h('div', { style: 'margin:-6px 0 16px' });
  const signinBox = h('div', { style: 'margin:-6px 0 16px' });
  const syncReader = () => { rdPass.root.hidden = !rdUserIn.value.trim(); };
  rdUserIn.addEventListener('input', syncReader); syncReader();
  defDb.setNote('The database the portal connects to first. Leave empty for the standard one.');
  dbHost.setNote('Optional. Leave empty to connect to 127.0.0.1 (localhost) on the server.');
  const dbRows = [dbPort.root, dataDir.root, client.root, ...detectRows, serviceRow.root, control.root, runInfo];
  const signRows = [dbUser.root, dbPass.root, signinBox, rdUser.root, rdPass.root, readerBox, dbHost.root, defDb.root];

  apply();
  const panels = {
    basics: section('Server details', 'Name this server and choose the database it runs.', name.root, engine.root, version.root),
    connection: h('div', {},
      section('Connection', 'How the portal reaches this server.', type.root, address.root, port.root, namespace.root),
      signInSection, permSection, networkSection),
    database: h('div', {}, probeBox,
      section('Database', 'Which database instance this entry is, and how the portal starts and stops it. Filled in from the server; correct anything that is wrong.', dbRows),
      section('Database sign-in', 'How the portal signs in to the database to read its state and run read-only queries.', signRows)),
    tags: section('Tags', 'Optional name and value pairs that describe this server, for example environment = production.', tagRows,
      h('button', { type: 'button', class: 'btn', text: 'Add tag', onclick: () => addTag() })),
  };
  const PANEL = { name: 'basics', engine: 'basics', version: 'basics' };
  const CONNECTION = ['connection', 'address', 'ssh_port', 'namespace', 'ssh_user', 'ssh_key', 'key_passphrase', 'ssh_key_passphrase', 'ssh_credential', 'login_username', 'login_password', 'privilege_method', 'service_account', 'account_password', 'root_password', 'ssh_jump', 'ssh_jump_key'];
  const panelOfField = (k) => PANEL[k] || (CONNECTION.includes(k) ? 'connection' : 'database');
  const visible = (f) => !f.root.hidden && !f.root.closest('[hidden]');

  return {
    panels, readerBox, signinBox,
    read() {
      const settings = {};
      for (const spec of catalog.settings.filter((x) => x.scope.includes('server'))) {
        const f = fields[spec.key];
        if (f && f.missing) continue;
        if (!f || ['ssh_credential', 'ssh_key_passphrase', 'service_credential', 'privilege_credential'].includes(spec.key)) continue;
        if (spec.methods && !spec.methods.includes(method)) continue;
        if ((spec.key === 'ssh_jump' || spec.key === 'ssh_jump_key') && !jumpBox.checked) continue;
        const val = String(f.control.value || '').trim();
        if (val) settings[spec.key] = val;
      }
      const out = {
        name: name.control.value.trim(), engine: engineSel.value, version: version.control.value.trim(),
        connection: method, address: methods.find((x) => x.value === method).address ? address.control.value.trim() : '', settings,
      };
      if (method === 'ssh' && settings.ssh_key) {
        if (keyPassInput.value) out.key_passphrase = keyPassInput.value;
        else if (hasPass) settings.ssh_key_passphrase = s.settings.ssh_key_passphrase;
      }
      delete settings.admin_user;               // the user comes from the database login
      // the database logins typed in the form (a saved one is kept when nothing about it changed)
      const logins = {};
      const du = dbUserIn.value.trim(); const dp = dbPassIn.value;
      if (dp) logins.admin = { username: du, password: dp };
      else if (savedDb && savedDb.username === du) settings.db_credential = savedDb.name;
      else if (du) logins.admin = { username: du };
      const ru = rdUserIn.value.trim(); const rp = rdPassIn.value;
      if (ru && rp) logins.reader = { username: ru, password: rp };
      else if (ru && savedReader && savedReader.username === ru) settings.reader_credential = savedReader.name;
      else if (ru) logins.reader = { username: ru };
      if (Object.keys(logins).length) out.db_logins = logins;
      if (SSH.includes(method)) {
        const typed = {};
        if (acctInput.value) typed.account = acctInput.value; else if (savedAcct) settings.service_credential = s.settings.service_credential;
        if (settings.privilege_method === 'su') {
          if (rootInput.value) typed.root = rootInput.value; else if (savedRoot) settings.privilege_credential = s.settings.privilege_credential;
        }
        if (Object.keys(typed).length) out.passwords = typed;
      }
      if (method === 'ssh_password') {
        if (loginSel.value === NEW_LOGIN) out.login = { username: loginUser.control.value.trim(), password: passInput.value };
        else settings.ssh_credential = loginSel.value;
      }
      if (!server) {          // a new server: tags typed in the form (an existing server keeps its own on the Tags page)
        out.custom = {};
        tagRows.querySelectorAll('.kvedit').forEach((line) => {
          const [k, v] = line.querySelectorAll('input');
          if (k.value.trim()) out.custom[k.value.trim()] = v.value.trim();
        });
      }
      return out;
    },
    // what the review step lists: [section, label, value]
    summary() {
      const v = this.read();
      const m = methods.find((x) => x.value === v.connection);
      const eng = catalog.engines.find((e) => e.id === v.engine);
      const rows = [['Basics', 'Server name', v.name], ['Basics', 'Database engine', eng ? eng.name : ''], ['Basics', 'Version', v.version],
        ['Connection', 'Connection type', SSH.includes(v.connection) ? 'SSH' : m.label]];
      if (m.address) rows.push(['Connection', m.address.label, v.address || `${v.name} (same as the server name)`]);
      if (SSH.includes(v.connection)) {
        rows.push(['Connection', 'Port', v.settings.ssh_port || '22'], ['Sign-in', 'Authentication type', v.connection === 'ssh' ? 'SSH key' : 'Password']);
        if (v.connection === 'ssh') rows.push(['Sign-in', 'Username', v.settings.ssh_user], ['Sign-in', 'Private key file', v.settings.ssh_key || 'Default key or SSH agent'],
          ...(v.key_passphrase || v.settings.ssh_key_passphrase ? [['Sign-in', 'Key passphrase', 'Entered']] : []));
        else rows.push(['Sign-in', 'Username', v.login ? v.login.username : v.settings.ssh_credential], ['Sign-in', 'Password', v.login ? (v.login.password ? 'Entered' : '') : 'Saved login']);
        if (v.settings.ssh_jump) rows.push(['Network', 'Jump server', v.settings.ssh_jump]);
      }
      if (v.settings.namespace) rows.push(['Connection', 'Namespace', v.settings.namespace]);
      rows.push(['Permissions', 'Run database tasks using', v.settings.privilege_method || '']);
      rows.push(['Database', 'Database port', v.settings.port || ''], ['Database', 'Data folder', v.settings.data_dir || ''],
        ['Database', 'Client program', v.settings.client_path || 'Found automatically'],
        ['Database', 'Service name', v.settings.service_name || 'Automatic'],
        ['Database', 'Start and stop with', ({ auto: 'Automatic', pg_ctl: 'pg_ctl', systemctl: 'System service' })[v.settings.control_method || 'auto']]);
      const extra = { config_file: 'Configuration file', default_database: 'Default database', db_host: 'Database address' };
      Object.entries(extra).forEach(([k, label]) => { if (v.settings[k]) rows.push(['Database', label, v.settings[k]]); });
      const du = dbUserIn.value.trim(); const ru = rdUserIn.value.trim();
      rows.push(['Database sign-in', 'Database user', du], ['Database sign-in', 'Password', dbPassIn.value ? 'Entered' : (savedDb ? 'Saved' : '')]);
      if (ru) rows.push(['Database sign-in', 'SQL reader user', ru]);
      Object.entries(v.custom || {}).forEach(([k, val]) => rows.push(['Tags', k, val]));
      if (v.passwords && v.passwords.account) rows.push(['Permissions', v.settings.privilege_method === 'su' ? `Linux password of "${accountName()}"` : 'sudo password', 'Entered']);
      return rows;
    },
    clearErrors() { Object.values(fields).forEach((f) => f.setError('')); },
    showError(fieldKey, message) {
      const f = fields[fieldKey];
      if (!f) return null;
      f.setError(message);
      if (visible(f)) f.control.focus();
      return panelOfField(fieldKey);
    },
    validateBasics() {
      const okName = !!name.control.value.trim(); const okEngine = !!engineSel.value;
      name.setError(okName ? '' : 'Enter a name for the server.'); engine.setError(okEngine ? '' : 'Select the database engine.');
      return okName && okEngine;
    },
    // required fields of the connection step that the browser can check before asking the server
    validateConnection() {
      let ok = true;
      const need = (f, msg) => { if (visible(f) && !String(f.control.value || '').trim()) { f.setError(msg); ok = false; } };
      need(loginUser, 'Enter the username.'); need(loginPass, 'Enter the password.');
      if (jumpBox.checked) need(jump, 'Enter the jump server as user@host, or clear the checkbox.');
      if (priv.control.value === 'su' && !savedAcct) need(acctPass, `Enter the Linux password of "${accountName()}", or choose sudo.`);
      return ok;
    },
    // port and data folder identify the instance: PostgreSQL cannot be managed safely without them
    validateDatabase() {
      let ok = true;
      // a value the portal detected on the server (shown as "Detected: ...") counts as filled in
      const need = (f, msg) => { if (!String(f.control.value || '').trim() && !/^Detected: /.test(f.control.placeholder || '')) { f.setError(msg); ok = false; } };
      need(dbPort, 'Enter the port of this database instance, or run Detect.');
      need(dbUser, 'Enter the database user the portal signs in with.');
      const sameDb = savedDb && savedDb.username === dbUserIn.value.trim();
      if (!dbPassIn.value && !(savedDb && (sameDb || String(savedDb.name).startsWith(`${s.name} database login`)))) { dbPass.setError('Enter the password of this database user.'); ok = false; }
      const ru = rdUserIn.value.trim();
      if (ru && !rdPassIn.value && !(savedReader && (savedReader.username === ru || String(savedReader.name).startsWith(`${s.name} SQL reader login`)))) { rdPass.setError('Enter the password of the SQL reader user.'); ok = false; }
      if (isPg()) need(dataDir, 'Enter the data folder of this instance (PGDATA), or run Detect.');
      return ok;
    },
    probeBox, fillFrom, setServices,
    showRun(text) { runInfo.textContent = text || ''; },
    // while the server is being checked the Database fields cannot be edited (the check fills them in)
    checking: false,
    lockDatabase(on) {
      this.checking = on;
      [dbPort.root, dataDir.root, client.root, serviceRow.root, control.root].forEach((r) => {
        r.classList.toggle('locked', on);
        r.querySelectorAll('input, select, button').forEach((el) => { el.disabled = on; });
      });
    },
    focusName() { (name.control.value.trim() ? engineSel : name.control).focus(); },
  };
}
