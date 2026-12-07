// "New login" dialog used next to every credential picker, so nobody has to leave the form to create one.
import { v1 } from './api.js';
import { dialog, h, icon, toast } from './ui.js';

const KIND_TEXT = {
  ssh_password: { title: 'New saved login', user: 'Username', hint: 'The username and password the portal uses to sign in over SSH.' },
  database_login: { title: 'New database user and password', user: 'Database user', hint: 'A database account the portal signs in with (a read-only one is enough).' },
  privilege_password: { title: 'New saved password', user: null, hint: 'A password the portal uses when it switches account.' },
};

// Resolves to the created credential ({name, kind, username}) or null.
export function createCredentialDialog(kind) {
  return new Promise((resolve) => {
    const text = KIND_TEXT[kind] || KIND_TEXT.privilege_password;
    const name = h('input', { id: 'nc-name', autocomplete: 'off', spellcheck: 'false' });
    const user = text.user ? h('input', { id: 'nc-user', autocomplete: 'off', spellcheck: 'false' }) : null;
    const pass = h('input', { id: 'nc-pass', type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
    const err = h('div', { class: 'banner bad', hidden: true });
    const field = (label, control, hint) => h('div', { class: 'field' }, h('label', { text: label }), control, hint ? h('div', { class: 'hint', text: hint }) : null);
    dialog({
      title: text.title,
      body: h('div', {}, err, h('p', { class: 'muted', style: 'margin-top:0', text: `${text.hint} It is stored encrypted and is never shown again.` }),
        field('Name', name, 'How you will pick it in the list.'), user ? field(text.user, user) : null, field('Password', pass)),
      actions: (close) => [
        h('button', { class: 'btn', text: 'Cancel', onclick: () => { close(); resolve(null); } }),
        h('button', { class: 'btn primary', text: 'Save', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; err.hidden = true;
          try {
            const res = await v1.createSecret({ name: name.value.trim(), kind, username: user ? user.value.trim() : '', password: pass.value });
            close(); toast('Saved.', 'ok'); resolve(res.credential);
          } catch (ex) { btn.disabled = false; err.replaceChildren(icon('warn'), h('div', { text: ex.message })); err.hidden = false; }
        } }),
      ],
    });
  });
}
