// When an operation needs a password the portal does not have yet, the API answers 423 and names the
// account. The password is asked for ONCE, saved encrypted for that server, and the operation is retried.
import { v1 } from './api.js';
import { dialog, h, icon } from './ui.js';

export function askPassword({ needs, server, account }) {
  const root = needs === 'root';
  const who = root ? 'root' : (account || 'database');
  return new Promise((resolve) => {
    const input = h('input', { type: 'password', id: 'cred', autocomplete: 'new-password', 'aria-label': `Password of ${who}` });
    const err = h('div', { class: 'err', hidden: true });
    const save = async (close) => {
      if (!input.value) { err.replaceChildren(icon('warn', 14), 'Enter the password.'); err.hidden = false; return; }
      try { await v1.updateServer(server, { passwords: { [root ? 'root' : 'account']: input.value } }); close(); resolve(true); }
      catch (e) { err.replaceChildren(icon('warn', 14), e.message); err.hidden = false; }
    };
    let closeFn = () => {};
    dialog({
      title: `Linux password of "${who}"`,
      body: h('form', { id: 'credform' },
        h('p', { style: 'margin-top:0', text: `Enter the Linux (operating-system) password of the "${who}" account on ${server}. This is a login of the server, not a database user. It is saved encrypted, so you are asked only once.` }),
        h('div', { class: 'field', style: 'margin:0' }, input, err)),
      actions: (close) => { closeFn = close; return [
        h('button', { class: 'btn', type: 'button', text: 'Cancel', onclick: () => { close(); resolve(false); } }),
        h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: () => save(close) })]; },
    });
    document.getElementById('credform').addEventListener('submit', (e) => { e.preventDefault(); save(closeFn); });
  });
}

/** Runs fn(); if the API needs a password, asks for it once (saving it) and runs fn() again. */
export async function withCredentials(fn) {
  try { return await fn(); } catch (e) {
    if (e.status === 423 && e.data && e.data.needs && e.data.server) {
      if (await askPassword(e.data)) return fn();
    }
    throw e;
  }
}
