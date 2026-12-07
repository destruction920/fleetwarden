// Users and roles: who may do what in the portal (least privilege).
// A user holds one or more roles, each on all servers, on chosen servers, or on servers with a tag.
// Nothing here creates database or Linux accounts: the portal still signs in to each server with that server's saved accounts.
import { auth, v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, relTime, remember, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';
import { helpLink } from './help.js';

const SCOPES = [['all', 'All servers'], ['servers', 'Chosen servers'], ['tag', 'Servers with a tag']];

function scopeText(scope) {
  if (scope.type === 'servers') return scope.servers.join(', ');
  if (scope.type === 'tag') return `tag ${scope.key}${scope.value ? ' = ' + scope.value : ''}`;
  return 'all servers';
}

function errBanner() { return h('div', { class: 'banner bad', hidden: true }); }
function showBanner(node, message) { node.replaceChildren(icon('warn'), h('div', { text: message })); node.hidden = false; }
function field(label, control, hint) {
  return h('div', { class: 'field' }, h('label', { text: label }), control, hint ? h('div', { class: 'hint', text: hint }) : null);
}

export async function renderUsers({ store }) {
  if (!store.can('users.manage')) {
    return h('div', { class: 'page' }, card('', empty('You cannot manage users', 'Managing users and roles needs the "Manage users and roles" permission on all servers.')));
  }
  let data = await v1.people();
  const servers = await store.refreshServers();
  const tags = {};
  servers.forEach((s) => Object.entries(s.custom || {}).forEach(([k, v]) => { (tags[k] = tags[k] || new Set()).add(v); }));
  let tab = 'users';
  try { tab = sessionStorage.getItem('fleetwarden.usersTab') || tab; sessionStorage.removeItem('fleetwarden.usersTab'); } catch (e) { /* only a convenience */ }
  let acc = await auth.access().catch(() => ({ invites: [], requests: [], sessions: {}, email_ready: false, signup: 'invite' }));
  const reloadAcc = async () => { acc = await auth.access().catch(() => acc); data = await v1.people(); };
  const body = h('div');
  const roleById = () => Object.fromEntries(data.roles.map((r) => [r.id, r]));
  const permLabel = (id) => (data.permissions.find((p) => p.id === id) || { label: id }).label;

  // ------------------------------------------------------------- one access line
  function grantLine(grant, onRemove) {
    const g = { role: grant.role || 'viewer', scope: { type: 'all', ...(grant.scope || {}) } };
    const role = h('select', { 'aria-label': 'Role' }, data.roles.map((r) => h('option', { value: r.id, text: r.name, selected: r.id === g.role })));
    const scope = h('select', { 'aria-label': 'Applies to' }, SCOPES.map(([v, t]) => h('option', { value: v, text: t, selected: v === g.scope.type })));
    const detail = h('div', { style: 'grid-column:1 / -1' });
    const picked = new Set(g.scope.servers || []);
    const tagKey = h('input', { placeholder: 'Tag name, e.g. env', value: g.scope.key || '', list: 'tag-names', spellcheck: 'false', 'aria-label': 'Tag name' });
    const tagValue = h('input', { placeholder: 'Value (empty: any value)', value: g.scope.value || '', spellcheck: 'false', 'aria-label': 'Tag value' });
    const drawDetail = () => {
      if (scope.value === 'servers') {
        detail.replaceChildren(servers.length ? h('div', { class: 'checklist', style: 'display:flex;flex-wrap:wrap;gap:6px 16px;padding:8px 10px;border:1px solid var(--border);border-radius:6px;max-height:160px;overflow:auto' },
          servers.map((s) => h('label', { style: 'display:flex;gap:6px;align-items:center;font-weight:400' },
            h('input', { type: 'checkbox', checked: picked.has(s.name), onchange: (e) => { if (e.target.checked) picked.add(s.name); else picked.delete(s.name); } }),
            h('span', { text: s.name }), h('span', { class: 'muted', text: s.engine.name })))) : h('div', { class: 'muted', text: 'No servers are registered yet.' }));
      } else if (scope.value === 'tag') {
        detail.replaceChildren(h('div', { style: 'display:grid;grid-template-columns:1fr 1fr;gap:8px' }, tagKey, tagValue),
          h('div', { class: 'hint', style: 'margin-top:5px', text: 'Covers every server with this tag now and later. Tags are set on each server\'s Tags page.' }));
      } else detail.replaceChildren();
    };
    scope.addEventListener('change', drawDetail);
    drawDetail();
    const describe = h('div', { class: 'hint', style: 'grid-column:1 / -1;margin-top:0' });
    const sync = () => {
      const r = roleById()[role.value];
      describe.textContent = r ? `${r.description || ''} Allows: ${r.permissions.map(permLabel).join(', ')}.` : '';
    };
    role.addEventListener('change', sync); sync();
    const root = h('div', { style: 'display:grid;grid-template-columns:1fr 1fr auto;gap:8px;align-items:center;padding:12px;border:1px solid var(--border);border-radius:8px;margin-bottom:10px' },
      role, scope, h('button', { type: 'button', class: 'iconbtn', title: 'Remove this role', 'aria-label': 'Remove this role', onclick: () => onRemove(root) }, icon('x')),
      describe, detail);
    root.read = () => {
      const type = scope.value;
      const out = { role: role.value, scope: { type } };
      if (type === 'servers') out.scope.servers = [...picked];
      if (type === 'tag') Object.assign(out.scope, { key: tagKey.value.trim(), value: tagValue.value.trim() });
      return out;
    };
    return root;
  }

  function accessEditor(grants) {
    const lines = h('div');
    const add = (g) => { const line = grantLine(g, (node) => node.remove()); lines.appendChild(line); };
    (grants.length ? grants : [{ role: 'viewer', scope: { type: 'all' } }]).forEach(add);
    const datalist = h('datalist', { id: 'tag-names' }, Object.keys(tags).map((k) => h('option', { value: k })));
    return {
      root: h('div', {}, datalist, lines,
        h('button', { type: 'button', class: 'btn', onclick: () => add({ role: 'viewer', scope: { type: 'all' } }) }, icon('plus'), 'Add another role'),
        h('div', { class: 'hint', style: 'margin-top:8px', text: 'Roles add up: a user can, for example, view all servers and start or stop only the test servers.' })),
      read: () => [...lines.children].map((n) => n.read()),
    };
  }

  // ------------------------------------------------------------------ dialogs
  function userDialog(user) {
    const isNew = !user;
    const name = h('input', { autocomplete: 'off', spellcheck: 'false', value: user ? user.username : '' });
    const pass = h('input', { type: 'password', autocomplete: 'new-password' });
    const full = h('input', { autocomplete: 'off', value: user ? user.full_name || '' : '' });
    const mail = h('input', { type: 'email', autocomplete: 'off', value: user ? user.email || '' : '' });
    const editor = accessEditor(user ? user.grants : []);
    const err = errBanner();
    dialog({
      wide: true,
      title: isNew ? 'Add user' : `Access of ${user.username}`,
      body: h('div', {}, err,
        isNew ? field('Username', name, 'The name this person signs in with. A portal account only: no database or Linux account is created.') : null,
        h('div', { style: 'display:grid;grid-template-columns:1fr 1fr;gap:0 12px' }, field('Full name', full), field('Email', mail, 'For password resets.')),
        isNew ? field('Temporary password', pass, `Give it to the person. At the first sign-in they choose their own. ${(data.password_rules || []).join('. ')}.`) : null,
        h('div', { class: 'field' }, h('label', { text: 'What this user may do' }), editor.root)),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: isNew ? 'Add user' : 'Save', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true;
          try {
            data = isNew ? await v1.createUser({ username: name.value.trim(), password: pass.value, grants: editor.read(), full_name: full.value.trim(), email: mail.value.trim() })
              : await v1.updateUser(user.username, { grants: editor.read(), full_name: full.value.trim(), email: mail.value.trim() });
            close(); toast(isNew ? 'User added.' : 'Access saved. It applies right away.', 'ok'); draw();
          } catch (ex) { btn.disabled = false; showBanner(err, ex.message); }
        } }),
      ],
    });
  }

  function passwordDialog(user) {
    const pass = h('input', { type: 'password', autocomplete: 'new-password' });
    const err = errBanner();
    dialog({
      title: `New password for ${user.username}`,
      body: h('div', {}, err, field('Temporary password', pass, 'The old password stops working at once and the person is signed out. At the next sign-in they choose their own. Sending a reset link is usually better.')),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Set password', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true;
          try { data = await v1.updateUser(user.username, { password: pass.value }); close(); toast('Temporary password set.', 'ok'); draw(); }
          catch (ex) { btn.disabled = false; showBanner(err, ex.message); }
        } }),
      ],
    });
  }

  function roleDialog(role) {
    const isNew = !role;
    const name = h('input', { autocomplete: 'off', value: role ? role.name : '' });
    const desc = h('input', { autocomplete: 'off', value: role ? role.description : '' });
    const boxes = data.permissions.map((p) => {
      const box = h('input', { type: 'checkbox', value: p.id, checked: p.id === 'view' || (role && role.permissions.includes(p.id)), disabled: p.id === 'view' });
      return { box, group: p.group, row: h('label', { class: 'perm-row' }, box,
        h('div', {}, h('strong', { text: p.label }), p.fleet_only ? h('span', { class: 'chip', text: 'All servers only' }) : null,
          h('div', { class: 'muted', text: p.description }))) };
    });
    const groups = [...new Set(boxes.map((b) => b.group))].map((g) => h('fieldset', { class: 'perm-group' },
      h('legend', { text: g }), boxes.filter((b) => b.group === g).map((b) => b.row)));
    const err = errBanner();
    dialog({
      wide: true,
      title: isNew ? 'Create role' : `Change role ${role.name}`,
      body: h('div', {}, err, field('Name', name), field('Description', desc, 'Optional. Shown when the role is picked.'),
        h('div', { class: 'field' }, h('label', { text: 'Allows' }), groups)),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: isNew ? 'Create role' : 'Save', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true;
          const body_ = { name: name.value.trim(), description: desc.value.trim(), permissions: boxes.filter((b) => b.box.checked).map((b) => b.box.value) };
          try { data = isNew ? await v1.createRole(body_) : await v1.updateRole(role.id, body_); close(); toast(isNew ? 'Role created.' : 'Role saved. It applies right away.', 'ok'); draw(); }
          catch (ex) { btn.disabled = false; showBanner(err, ex.message); }
        } }),
      ],
    });
  }

  // -------------------------------------------------------------------- pages
  // a link to show once (when it could not be emailed): copy it and give it to the person
  function linkDialog(title, out, what) {
    const box = h('input', { value: out.link, readonly: true, class: 'mono', style: 'width:100%' });
    dialog({ title, wide: true, body: h('div', {},
      out.emailed ? h('div', { class: 'banner ok' }, icon('check'), h('div', { text: `Sent by email. You can also copy the link.` }))
        : h('div', { class: 'banner info' }, icon('info'), h('div', { text: out.email_error ? `The email could not be sent (${out.email_error}). Give the person this link yourself.`
          : 'No email server is set, so give the person this link yourself (chat, phone...). Set it up under Email.' })),
      field('Link', box, what)),
    actions: (close) => [h('button', { class: 'btn', text: 'Copy', onclick: async () => { try { await navigator.clipboard.writeText(out.link); toast('Copied.', 'ok', 1500); } catch (e) { box.select(); } } }),
      h('button', { class: 'btn primary', text: 'Done', onclick: close })] });
    setTimeout(() => box.select(), 50);
  }

  function inviteDialog(preset = {}, approveId = null) {
    const mail = h('input', { type: 'email', value: preset.email || '', disabled: !!approveId, autocomplete: 'off' });
    const full = h('input', { value: preset.full_name || '', disabled: !!approveId, autocomplete: 'off' });
    const editor = accessEditor([]);
    const err = errBanner();
    dialog({ wide: true, title: approveId ? `Approve ${preset.full_name}` : 'Invite people',
      body: h('div', {}, err,
        h('p', { class: 'muted', style: 'margin-top:0', text: `The person gets a link (by email when an email server is set) to choose their username and password. It works once, for ${acc.invite_days || 7} days.` }),
        h('div', { style: 'display:grid;grid-template-columns:1fr 1fr;gap:0 12px' }, field('Email', mail), field('Name (optional)', full)),
        h('div', { class: 'field' }, h('label', { text: 'What they may do' }), editor.root)),
      actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: approveId ? 'Approve and invite' : 'Send invitation', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true;
          try {
            const out = approveId ? await auth.approve(approveId, editor.read()) : await auth.invite({ email: mail.value.trim(), full_name: full.value.trim(), grants: editor.read() });
            close(); await reloadAcc(); draw();
            if (out.emailed) toast(`Invitation sent to ${mail.value.trim()}.`, 'ok'); else linkDialog('Invitation link', out, 'Opens a page to create the account.');
          } catch (ex) { btn.disabled = false; showBanner(err, ex.message); }
        } })] });
  }

  function statusOf(u) {
    if (u.disabled) return ['', 'Disabled'];
    if (u.locked_until) return ['bad', 'Locked', `until ${new Date(u.locked_until * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`];
    if (u.must_change_password) return ['warn', 'New password', 'due at next sign-in'];
    return ['ok', 'Active'];
  }

  function moreDialog(u) {
    const me = u.username === store.user.username;
    const act = (label, hint, fn, danger) => h('div', { class: 'li' }, h('div', { class: 'grow', style: 'white-space:normal' }, h('b', { text: label }), h('div', { class: 'muted small', text: hint })),
      h('button', { class: `btn${danger ? ' danger' : ''}`, type: 'button', text: label, onclick: fn }));
    let closeIt = () => {};
    const run = async (fn, ok) => { try { await fn(); closeIt(); await reloadAcc(); draw(); toast(ok, 'ok'); } catch (e) { toast(e.message, 'bad', 8000); } };
    dialog({ wide: true, title: `${u.full_name || u.username}`, body: h('div', { class: 'list' },
      act('Send a reset link', u.email ? `A one-time link to choose a new password, emailed to ${u.email} (or copy it).` : 'A one-time link to choose a new password (no email address on file: copy it).', async () => {
        try { const out = await auth.resetLink(u.username, true); closeIt(); linkDialog('Password reset link', out, `Works once, for ${out.minutes} minutes.`); } catch (e) { toast(e.message, 'bad'); }
      }),
      act('Set a temporary password', 'You choose it; they must change it at the next sign-in.', () => { closeIt(); passwordDialog(u); }),
      u.locked_until ? act('Unlock', 'Ends the lockout after too many failed sign-ins.', () => run(() => auth.unlock(u.username), 'Unlocked.')) : null,
      u.mfa ? act('Reset two-factor sign-in', 'For a lost phone: two-factor is turned off and they are signed out. They set it up again.', () => run(() => auth.mfaReset(u.username), 'Two-factor sign-in reset.'), true) : null,
      u.sessions ? act('Sign out everywhere', `Ends ${u.sessions} active session${u.sessions === 1 ? '' : 's'}.`, () => run(() => auth.signOut(u.username), 'Signed out.')) : null,
      me ? null : u.disabled ? act('Enable', 'They can sign in again.', () => run(() => auth.enable(u.username), 'Enabled.'))
        : act('Disable', 'They are signed out and cannot sign in. The account and its history stay.', () => run(() => auth.disable(u.username), 'Disabled.'), true),
      me ? null : act('Remove', 'Deletes the account. The audit log keeps what they did.', async () => {
        closeIt();
        if (!(await confirmDialog({ title: `Remove ${u.username}?`, message: 'They are signed out and can no longer sign in. Nothing on any server changes.', confirmLabel: 'Remove', danger: true }))) return;
        try { data = await v1.deleteUser(u.username); toast('User removed.', 'ok'); draw(); } catch (ex) { toast(ex.message, 'bad', 8000); }
      }, true)),
    actions: (close) => { closeIt = close; return [h('button', { class: 'btn primary', text: 'Close', onclick: close })]; } });
  }

  function usersTable() {
    const roles = roleById();
    return card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['User', 'Status', 'Two-factor', 'What they may do', 'Last sign-in', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, data.users.map((u) => {
        const [cls, label, note] = statusOf(u);
        return h('tr', { class: u.disabled ? 'muted-row' : '' },
          h('td', {}, h('div', { style: 'font-weight:600' }, u.full_name || u.username, u.username === store.user.username ? h('span', { class: 'muted', style: 'font-weight:400', text: ' (you)' }) : null),
            h('div', { class: 'muted small', text: [u.full_name ? u.username : null, u.email].filter(Boolean).join(' · ') }),
            u.email ? null : h('div', { class: 'small', style: 'color:var(--warn)', text: 'No email address: reset links cannot be emailed. Add one with Edit.' })),
          h('td', {}, h('span', { class: `chip ${cls}`, style: 'white-space:nowrap', text: label }), note ? h('div', { class: 'muted small', text: note }) : null, u.sessions ? h('div', { class: 'muted small', text: `${u.sessions} active session${u.sessions === 1 ? '' : 's'}` }) : null),
          h('td', {}, h('span', { class: `chip ${u.mfa ? 'ok' : ''}`, text: u.mfa ? 'On' : 'Off' })),
          h('td', { style: 'white-space:normal' }, u.grants.map((g) => h('div', { style: 'margin:2px 0' },
            h('span', { class: 'chip', text: (roles[g.role] || { name: g.role }).name }), h('span', { class: 'muted', text: ` on ${scopeText(g.scope)}` })))),
          h('td', { class: 'muted', text: u.last_login_at ? relTime(u.last_login_at) : 'never' }),
          h('td', { style: 'white-space:nowrap;text-align:right' },
            h('button', { class: 'btn', style: 'margin-right:6px', text: 'Change', onclick: () => userDialog(u) }),
            h('button', { class: 'btn', text: 'More', onclick: () => moreDialog(u) })));
      })))), `${data.users.length} ${data.users.length === 1 ? 'user' : 'users'}`);
  }

  function invitesTable() {
    const roles = roleById();
    const items = acc.invites;
    if (!items.length) return card('', empty('No invitations yet', 'Invite people by email: they choose their own username and password.'));
    return card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Email', 'State', 'Role', 'Invited by', 'Expires', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, items.map((i) => h('tr', {},
        h('td', {}, h('div', { text: i.email }), i.full_name ? h('div', { class: 'muted small', text: i.full_name }) : null),
        h('td', {}, h('span', { class: `chip ${i.state === 'open' ? 'warn' : i.state === 'accepted' ? 'ok' : ''}`, text: { open: 'Waiting', accepted: `Accepted (${i.used_by})`, expired: 'Expired', revoked: 'Revoked' }[i.state] })),
        h('td', { class: 'small', text: (i.grants || []).map((g) => `${(roles[g.role] || { name: g.role }).name} on ${scopeText(g.scope)}`).join('; ') }),
        h('td', { text: `${i.created_by} · ${relTime(i.created_at)}` }),
        h('td', { text: i.state === 'open' ? new Date(i.expires * 1000).toLocaleDateString() : '-' }),
        h('td', { style: 'white-space:nowrap;text-align:right' }, i.state === 'open' ? h('button', { class: 'btn', text: 'Revoke', onclick: async () => {
          try { await auth.revokeInvite(i.id); await reloadAcc(); draw(); toast('Invitation revoked.', 'ok'); } catch (e) { toast(e.message, 'bad'); }
        } }) : i.state !== 'accepted' ? h('button', { class: 'btn', text: 'Invite again', onclick: () => inviteDialog(i) }) : null)))))));
  }

  function requestsTable() {
    const items = acc.requests;
    if (!items.length) {
      return card('', empty('No requests', acc.signup === 'request' ? 'People can ask for access from the sign-in page. Their requests appear here.'
        : 'Requests are off. Turn them on under "Sign-in policy" to let people ask for access from the sign-in page.'));
    }
    return card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Who', 'Why', 'Asked', 'State', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, items.map((r) => h('tr', {},
        h('td', {}, h('b', { text: r.full_name }), h('div', { class: 'muted small', text: `${r.email} · from ${r.ip}` })),
        h('td', { style: 'white-space:normal;max-width:380px', text: r.reason || '-' }),
        h('td', { text: relTime(r.created_at) }),
        h('td', {}, h('span', { class: `chip ${r.state === 'open' ? 'warn' : r.state === 'approved' ? 'ok' : ''}`, text: r.state === 'open' ? 'Waiting' : `${r.state === 'approved' ? 'Approved' : 'Rejected'} by ${r.closed_by}` })),
        h('td', { style: 'white-space:nowrap;text-align:right' }, r.state === 'open' ? [
          h('button', { class: 'btn primary', style: 'margin-right:6px', text: 'Approve', onclick: () => inviteDialog(r, r.id) }),
          h('button', { class: 'btn', text: 'Reject', onclick: async () => {
            try { await auth.reject(r.id); await reloadAcc(); draw(); toast('Rejected.', 'ok'); } catch (e) { toast(e.message, 'bad'); }
          } })] : null)))))));
  }

  async function policyCard() {
    const res = await auth.policy();
    const p = res.policy;
    const num = (k, label, hint, unit) => {
      const [lo, hi] = res.limits[k];
      const el = h('input', { type: 'number', min: lo, max: hi, value: p[k], style: 'width:110px', 'aria-label': label });
      el.dataset.k = k;
      return field(label, h('div', { style: 'display:flex;gap:8px;align-items:center' }, el, unit ? h('span', { class: 'muted', text: unit }) : null), hint);
    };
    const sel = (k, label, opts, hint) => {
      const el = h('select', { 'aria-label': label }, opts.map(([v, t]) => h('option', { value: v, text: t, selected: String(p[k]) === String(v) })));
      el.dataset.k = k;
      return field(label, el, hint);
    };
    const org = h('input', { value: p.org_name, 'aria-label': 'Organisation' }); org.dataset.k = 'org_name';
    const url = h('input', { value: p.public_url, placeholder: 'https://dbportal.example.com', 'aria-label': 'Portal address' }); url.dataset.k = 'public_url';
    const common = h('input', { type: 'checkbox', checked: p.block_common }); common.dataset.k = 'block_common';
    const err = errBanner();
    const form = h('div', {}, err,
      h('h3', { class: 'pol-h', text: 'Organisation' }),
      h('div', { class: 'formgrid' }, field('Organisation name', org, 'Shown on the sign-in page and in emails.'),
        field('Portal address', url, 'The address people open (through your proxy / TLS). Used in emailed links. Empty: the address in use.')),
      h('h3', { class: 'pol-h', text: 'Who can get an account' }),
      sel('signup', 'New accounts', [['invite', 'Invitation only (an administrator invites)'], ['request', 'Invitation, and people may request access (an administrator approves)']]),
      h('h3', { class: 'pol-h', text: 'Passwords' }),
      h('div', { class: 'formgrid' }, num('min_length', 'Minimum length', null, 'characters'), sel('require_classes', 'Character kinds', [[1, 'Any'], [2, '2 of 4'], [3, '3 of 4 (lower, upper, digits, symbols)'], [4, 'All 4']]),
        num('history', 'Remember previous', 'A new password may not be one of these.', 'passwords'), num('max_age_days', 'Expire after', '0 = never (current NIST advice). Some audits ask for 90.', 'days')),
      h('label', { class: 'pick' }, common, h('span', { text: 'Refuse common passwords and ones containing the name, username or email' })),
      h('h3', { class: 'pol-h', text: 'Lockout' }),
      h('div', { class: 'formgrid' }, num('lockout_attempts', 'Lock after', 'Wrong passwords or codes in a row.', 'failed attempts'), num('lockout_minutes', 'Locked for', null, 'minutes')),
      h('h3', { class: 'pol-h', text: 'Two-factor sign-in' }),
      sel('mfa', 'Required for', [['off', 'Nobody (each person may turn it on)'], ['admins', 'Administrators (users and servers managers)'], ['everyone', 'Everyone']],
        'People it applies to set it up at their next sign-in before they can do anything else.'),
      h('h3', { class: 'pol-h', text: 'Sessions and links' }),
      h('div', { class: 'formgrid' }, num('idle_minutes', 'Sign out after', 'Without any use.', 'idle minutes'), num('max_session_hours', 'Sign in again after', 'However active.', 'hours'),
        num('invite_days', 'Invitations work for', null, 'days'), num('reset_minutes', 'Reset links work for', null, 'minutes')),
      h('div', { class: `banner ${res.email_ready ? 'ok' : 'info'}` }, icon(res.email_ready ? 'check' : 'info'), h('div', {},
        res.email_ready ? `Emails (invitations, password resets) go through ${res.smtp.host} from ${res.smtp.from_address}. ` : 'No email server is set: invitations and reset links are shown to copy, and "Forgot password" points people to an administrator. ',
        h('a', { href: '#/alerts', onclick: () => remember('fleetwarden.alertsTab', 'contacts'), text: 'Email server settings' }))),
      h('button', { class: 'btn primary', type: 'button', text: 'Save the policy', onclick: async () => {
        const body_ = {};
        form.querySelectorAll('[data-k]').forEach((el) => { body_[el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value; });
        try { await auth.savePolicy(body_); data = await v1.people(); toast('Sign-in policy saved. It applies from the next request.', 'ok'); err.hidden = true; } catch (e) { showBanner(err, e.message); }
      } }));
    return card('', h('div', { class: 'bd' }, form));
  }

  function rolesTable() {
    const holders = (id) => data.users.filter((u) => u.grants.some((g) => g.role === id)).length;
    return card('', h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Role', 'Allows', 'Given to', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, data.roles.map((r) => h('tr', {},
        h('td', { style: 'white-space:normal;min-width:180px' }, h('strong', { text: r.name }), r.builtin ? h('span', { class: 'muted', text: ' built-in' }) : null,
          r.description ? h('div', { class: 'muted', style: 'font-size:12.5px', text: r.description }) : null),
        h('td', { style: 'white-space:normal' }, r.permissions.map((p) => h('span', { class: 'chip', style: 'margin:2px 4px 2px 0', text: permLabel(p) }))),
        h('td', { class: 'muted', text: `${holders(r.id)} ${holders(r.id) === 1 ? 'user' : 'users'}` }),
        h('td', { style: 'white-space:nowrap;text-align:right' }, r.builtin ? null : [
          h('button', { class: 'btn', style: 'margin-right:6px', text: 'Change', onclick: () => roleDialog(r) }),
          h('button', { class: 'btn', text: 'Delete', onclick: async () => {
            if (!(await confirmDialog({ title: `Delete role ${r.name}?`, message: 'The role is removed. It must not be given to anyone.', confirmLabel: 'Delete', danger: true }))) return;
            try { data = await v1.deleteRole(r.id); toast('Role deleted.', 'ok'); draw(); } catch (ex) { toast(ex.message, 'bad', 8000); }
          } })])))))));
  }

  const seg = h('div', { class: 'seg', role: 'tablist' });
  async function draw() {
    const openInv = acc.invites.filter((i) => i.state === 'open').length;
    const openReq = acc.requests.filter((r) => r.state === 'open').length;
    const TABS = [['users', `Users (${data.users.length})`], ['invites', `Invitations${openInv ? ` (${openInv})` : ''}`],
      ['requests', `Requests${openReq ? ` (${openReq})` : ''}`], ['roles', 'Roles'], ['policy', 'Sign-in policy']];
    seg.replaceChildren(...TABS.map(([k, t]) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(tab === k), class: tab === k ? 'on' : '', text: t, onclick: () => { tab = k; draw(); } })));
    const actions = tab === 'roles' ? [h('button', { class: 'cmd primary', onclick: () => roleDialog(null) }, icon('plus'), 'Create role')]
      : tab === 'policy' ? [] : [h('button', { class: 'cmd primary', onclick: () => inviteDialog() }, icon('plus'), 'Invite people'),
        tab === 'users' ? h('button', { class: 'cmd', onclick: () => userDialog(null) }, icon('user'), 'Add with a password') : null];
    const content = tab === 'users' ? usersTable() : tab === 'invites' ? invitesTable() : tab === 'requests' ? requestsTable()
      : tab === 'roles' ? rolesTable() : h('div', { class: 'muted', style: 'padding:12px', text: 'Reading...' });
    body.replaceChildren(h('div', { class: 'cmdbar' }, seg, ...actions.filter(Boolean)), content);
    if (tab === 'policy') {
      try { content.replaceWith(await policyCard()); } catch (e) { content.replaceWith(card('', empty('The policy could not be read', e.message))); }
    }
  }
  draw();
  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Users and roles']], title: 'Users and roles', ic: 'users', subtitle: 'Who may do what in the portal', extra: helpLink('users-and-roles') }),
    h('div', { class: 'banner info' }, icon('info'), h('div', {}, h('strong', { text: 'Portal accounts only. ' }),
      'Nothing here creates database or Linux accounts. The portal still signs in to each server with that server\'s saved accounts; a role only decides what a person may ask the portal to do.')),
    body);
}
