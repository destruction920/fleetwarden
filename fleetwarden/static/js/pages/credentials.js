// Credentials: encrypted logins and passwords that servers use. Secrets are write-only.
import { v1 } from '../api.js';
import { confirmDialog, dialog, h, icon, relTime, toast } from '../ui.js';
import { card, empty, pageHeader } from '../layout.js';

function passwordField(id, label, hint) {
  const input = h('input', { id, type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
  const show = h('button', { type: 'button', class: 'btn', style: 'flex:0 0 auto', text: 'Show', onclick: () => {
    input.type = input.type === 'password' ? 'text' : 'password'; show.textContent = input.type === 'password' ? 'Show' : 'Hide';
  } });
  const err = h('div', { class: 'err', hidden: true });
  return {
    input, err,
    root: h('div', { class: 'field' }, h('label', { for: id, text: label }), h('div', { style: 'display:flex;gap:8px' }, input, show),
      hint ? h('div', { class: 'hint', text: hint }) : null, err),
  };
}

function showErr(node, field, message) {
  node.replaceChildren(icon('warn', 14), message); node.hidden = !message;
  if (field) field.classList.toggle('bad', !!message);
}

export async function renderCredentials({ store }) {
  const data = await store.loadCredentials();
  const kinds = data.kinds;
  const kindLabel = (v) => (kinds.find((k) => k.value === v) || { label: v }).label;
  const body = h('div');

  const openCreate = () => {
    const name = h('input', { id: 'c-name', placeholder: 'prod-ssh-login', autocomplete: 'off', spellcheck: 'false' });
    const nameErr = h('div', { class: 'err', hidden: true });
    const kind = h('select', { id: 'c-kind' }, kinds.map((k) => h('option', { value: k.value, text: k.label })));
    const kindHint = h('div', { class: 'hint' });
    const user = h('input', { id: 'c-user', autocomplete: 'off', spellcheck: 'false', placeholder: 'dbadmin' });
    const userErr = h('div', { class: 'err', hidden: true });
    const userField = h('div', { class: 'field' }, h('label', { for: 'c-user', text: 'Username' }), user, userErr);
    const pw = passwordField('c-pass', 'Password', 'Stored encrypted. It cannot be read back later, only replaced.');
    const topErr = h('div', { class: 'banner bad', hidden: true });
    const sync = () => {
      const k = kinds.find((x) => x.value === kind.value);
      kindHint.textContent = k.description; userField.hidden = !k.needs_username;
    };
    kind.addEventListener('change', sync); sync();
    dialog({
      title: 'Create credential',
      body: h('div', {}, topErr,
        h('div', { class: 'field' }, h('label', { for: 'c-name', text: 'Name' }), name, h('div', { class: 'hint', text: 'How you will pick it in server settings.' }), nameErr),
        h('div', { class: 'field' }, h('label', { for: 'c-kind', text: 'Type' }), kind, kindHint), userField, pw.root),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Create', onclick: async (e) => {
          const btn = e.currentTarget;   // currentTarget is null after an await
          [nameErr, userErr, pw.err].forEach((n) => { n.hidden = true; }); topErr.hidden = true;
          btn.disabled = true;
          try {
            await v1.createSecret({ name: name.value.trim(), kind: kind.value, username: user.value.trim(), password: pw.input.value });
            close(); toast('Credential saved.', 'ok'); navigateSelf();
          } catch (err) {
            btn.disabled = false;
            const target = { name: nameErr, username: userErr, password: pw.err }[err.field];
            if (target) showErr(target, null, err.message); else { topErr.replaceChildren(icon('warn'), h('div', { text: err.message })); topErr.hidden = false; }
          }
        } }),
      ],
    });
  };

  const openReplace = (c) => {
    const pw = passwordField('r-pass', 'New password', 'Replaces the stored one. Servers that use this credential pick it up on their next operation.');
    const user = c.username ? h('input', { id: 'r-user', value: c.username, autocomplete: 'off' }) : null;
    dialog({
      title: `Replace secret: ${c.name}`,
      body: h('div', {}, user ? h('div', { class: 'field' }, h('label', { for: 'r-user', text: 'Username' }), user) : null, pw.root),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: close }),
        h('button', { class: 'btn primary', text: 'Replace', onclick: async () => {
          pw.err.hidden = true;
          try { await v1.updateSecret(c.id, { password: pw.input.value || undefined, username: user ? user.value.trim() : undefined }); close(); toast('Credential updated.', 'ok'); navigateSelf(); }
          catch (err) { showErr(pw.err, pw.input, err.message); }
        } }),
      ],
    });
  };

  const remove = async (c) => {
    if (!(await confirmDialog({ title: `Delete ${c.name}?`, message: 'The stored secret is destroyed. Servers cannot use this credential any more.', confirmLabel: 'Delete', danger: true }))) return;
    try { await v1.deleteSecret(c.id); toast('Credential deleted.', 'ok'); navigateSelf(); } catch (err) { toast(err.message, 'bad', 8000); }
  };

  const draw = () => {
    body.replaceChildren(card('', data.credentials.length ? h('div', { class: 'tablewrap' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Name', 'Type', 'Username', 'Used by', 'Secret changed', ''].map((t) => h('th', { text: t })))),
      h('tbody', {}, data.credentials.map((c) => h('tr', {},
        h('td', { style: 'font-weight:600', text: c.name }), h('td', { text: kindLabel(c.kind) }), h('td', { class: 'mono', text: c.username || '-' }),
        h('td', {}, c.used_by.length ? c.used_by.map((u) => h('span', { class: 'chip', style: 'margin-right:4px', text: u })) : h('span', { class: 'muted', text: 'Not used' })),
        h('td', { class: 'muted', text: relTime(c.secret_updated_at) }),
        h('td', { style: 'white-space:nowrap;text-align:right' }, store.can('credentials.manage') ? [
          h('button', { class: 'btn', style: 'margin-right:6px', text: 'Replace secret', onclick: () => openReplace(c) }),
          h('button', { class: 'btn', text: 'Delete', onclick: () => remove(c) })] : null)))))
    ) : empty('No credentials yet', 'Store an SSH login, a service-account password or a database login, then pick it in a server\'s settings.',
      store.can('credentials.manage') ? h('button', { class: 'btn primary', onclick: openCreate }, icon('plus'), 'Create credential') : null)));
  };

  const enc = data.encryption;
  const navigateSelf = () => { location.hash = '#/credentials'; window.dispatchEvent(new HashChangeEvent('hashchange')); };
  draw();
  return h('div', { class: 'page' },
    pageHeader({ trail: [['Home', '#/home'], ['Credentials']], title: 'Credentials', ic: 'settings', subtitle: 'Encrypted logins and passwords for your servers' }),
    h('div', { class: 'banner info' }, icon('info'), h('div', {}, h('strong', { text: 'Stored encrypted. ' }),
      `${enc.algorithm}, with a master key kept ${enc.key_source === 'environment' ? 'in the portal\'s configuration' : 'in a separate key file'} (key ${enc.key_id}). `,
      'Passwords are write-only: once saved they are never shown again, in the portal or in its API.')),
    store.can('credentials.manage') ? h('div', { class: 'cmdbar' },
      h('button', { class: 'cmd primary', onclick: openCreate }, icon('plus'), 'Create credential'),
      h('button', { class: 'cmd', onclick: navigateSelf }, icon('refresh'), 'Refresh'),
      h('button', { class: 'cmd', title: enc.key_source === 'environment' ? 'The key comes from the environment; rotate it in your secrets manager.' : 'Re-encrypt everything under a new master key',
        disabled: enc.key_source === 'environment' || !store.can('credentials.manage'), onclick: async () => {
          if (!(await confirmDialog({ title: 'Rotate the master key?', message: 'Every stored secret is re-encrypted under a new key. Back up the new key file afterwards.', confirmLabel: 'Rotate' }))) return;
          try { await v1.rotateSecretsKey(); toast('Master key rotated.', 'ok'); navigateSelf(); } catch (err) { toast(err.message, 'bad'); }
        } }, icon('refresh'), 'Rotate master key')) : null,
    body);
}
