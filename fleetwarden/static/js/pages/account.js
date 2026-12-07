// A person's own account: name and email, password, two-factor sign-in, and where they are signed in.
// The pieces here (password field with its rules, two-factor set-up, recovery codes) are also used by the
// sign-in screens: setup, invitation, password reset, and the steps a policy asks for after signing in.
import { auth } from '../api.js';
import { confirmDialog, dialog, h, icon, relTime, toast } from '../ui.js';
import { card, pageHeader } from '../layout.js';

export const field = (label, control, hintText, id) => h('div', { class: 'field' }, h('label', { text: label, for: id || null }), control,
  hintText ? h('div', { class: 'hint', text: hintText }) : null);
export const banner = () => h('div', { class: 'banner bad', hidden: true, role: 'alert' });
export const say = (node, msg) => { node.replaceChildren(icon('warn'), h('div', { text: msg })); node.hidden = false; };

// a new password, twice, with the policy's rules ticked off while typing (the portal checks them again)
export function newPassword(rules = [], { label = 'New password' } = {}) {
  const pw = h('input', { type: 'password', autocomplete: 'new-password', 'aria-label': label });
  const again = h('input', { type: 'password', autocomplete: 'new-password', 'aria-label': 'The same password again' });
  const show = h('button', { type: 'button', class: 'linkbtn small', text: 'Show', onclick: () => {
    const t = pw.type === 'password' ? 'text' : 'password'; pw.type = t; again.type = t; show.textContent = t === 'text' ? 'Hide' : 'Show';
  } });
  const min = Number((rules[0] || '').match(/\d+/)?.[0] || 12);
  const classes = Number((rules.find((r) => / of: /.test(r)) || '').match(/^(\d)/)?.[1] || 0);
  const list = h('ul', { class: 'pw-rules' });
  const paint = () => {
    const v = pw.value;
    const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(v)).length;
    list.replaceChildren(...rules.map((r, i) => {
      const ok = i === 0 ? v.length >= min : / of: /.test(r) ? kinds >= classes : null;
      return h('li', { class: ok === true ? 'ok' : ok === false && v ? 'no' : '' }, h('span', { class: 'm', text: ok === true ? '✓' : '•' }), r);
    }), h('li', { class: again.value ? (again.value === v ? 'ok' : 'no') : '' }, h('span', { class: 'm', text: again.value && again.value === v ? '✓' : '•' }), 'Both entries match'));
  };
  pw.addEventListener('input', paint); again.addEventListener('input', paint); paint();
  const el = h('div', {}, h('div', { class: 'field' }, h('label', {}, label, ' ', show), pw), field('The same password again', again), list);
  el.value = () => { if (pw.value !== again.value) throw new Error('The two passwords are not the same.'); return pw.value; };
  el.focus = () => pw.focus();
  return el;
}

// recovery codes, shown once
export function recoveryCodes(codes, onDone, doneLabel = 'I have saved them') {
  const text = codes.join('\n');
  return h('div', { class: 'mfa-codes' },
    h('p', { class: 'muted', text: 'Each code signs you in once if your phone is not at hand. Keep them somewhere safe (a password manager). They are not shown again.' }),
    h('div', { class: 'codes mono' }, codes.map((c) => h('span', { text: c }))),
    h('div', { style: 'display:flex;gap:8px;flex-wrap:wrap;margin-top:12px' },
      h('button', { type: 'button', class: 'btn', text: 'Copy', onclick: async () => { try { await navigator.clipboard.writeText(text); toast('Copied.', 'ok', 1500); } catch (e) { toast('Select the codes and press Ctrl+C.', 'info'); } } }),
      h('button', { type: 'button', class: 'btn', text: 'Download', onclick: () => {
        const a = h('a', { href: URL.createObjectURL(new Blob([`Recovery codes\n\n${text}\n`], { type: 'text/plain' })), download: 'recovery-codes.txt' }); a.click();
      } }),
      h('button', { type: 'button', class: 'btn primary', text: doneLabel, onclick: onDone })));
}

// a password recovery key, shown once: sets a new password later without email or an administrator
export function recoveryKeyPanel(key, username, onDone, doneLabel = 'Continue') {
  const text = `FleetWarden - password recovery key\n\nPortal:   ${location.origin}\nAccount:  ${username}\nKey:      ${key}\nMade:     ${new Date().toLocaleString()}\n\n`
    + 'Forgot your password? On the sign-in page choose "Forgot password?", then "Use my recovery key".\nThe key works once; you then get a new one. Keep this file somewhere safe.\n';
  const saved = h('input', { type: 'checkbox' });
  const done = h('button', { type: 'button', class: 'btn primary', text: doneLabel, disabled: true, onclick: onDone });
  saved.addEventListener('change', () => { done.disabled = !saved.checked; });
  return h('div', { class: 'rk' },
    h('p', { class: 'muted', style: 'margin-top:0', text: 'If you forget your password, this key lets you choose a new one: no email and no administrator needed. Keep it in a password manager or print it. It is shown only now.' }),
    h('div', { class: 'rk-key mono', text: key }),
    h('div', { style: 'display:flex;gap:8px;flex-wrap:wrap;margin:12px 0' },
      h('button', { type: 'button', class: 'btn', text: 'Copy', onclick: async () => { try { await navigator.clipboard.writeText(key); toast('Copied.', 'ok', 1500); } catch (e) { toast('Select the key and press Ctrl+C.', 'info'); } } }),
      h('button', { type: 'button', class: 'btn', text: 'Download as a file', onclick: () => {
        const a = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/plain' })), download: 'fleetwarden-recovery-key.txt' }); a.click();
      } })),
    h('label', { class: 'pick' }, saved, h('span', { text: 'I have saved my recovery key' })),
    h('div', { style: 'margin-top:12px' }, done));
}

// two-factor set-up: scan (or type) the key, confirm with a code, keep the recovery codes
export async function mfaSetup(host, onDone) {
  const err = banner();
  let start;
  try { start = await auth.mfaStart(); } catch (e) { say(err, e.message); host.replaceChildren(err); return; }
  const code = h('input', { inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 7, placeholder: '123456', 'aria-label': 'Code from the app', class: 'code-in' });
  const qr = h('div', { class: 'qr' });
  if (start.qr_svg) qr.innerHTML = start.qr_svg;              // drawn by the portal itself
  const go = h('button', { type: 'submit', class: 'btn primary', text: 'Turn on' });
  host.replaceChildren(h('form', { class: 'mfa-setup', onsubmit: async (e) => {
    e.preventDefault(); go.disabled = true; err.hidden = true;
    try {
      const { recovery_codes: codes } = await auth.mfaConfirm(code.value.trim());
      host.replaceChildren(h('div', { class: 'banner ok' }, icon('check'), h('div', { text: 'Two-factor sign-in is on.' })), recoveryCodes(codes, onDone));
    } catch (x) { say(err, x.message); go.disabled = false; code.select(); }
  } },
  err,
  h('ol', { class: 'mfa-steps' },
    h('li', {}, 'Open an authenticator app on your phone (Microsoft Authenticator, Google Authenticator, 1Password, Authy...).'),
    h('li', {}, 'Add an account and scan this code. Or type the key below.'),
    h('li', {}, 'Enter the six-digit code the app shows.')),
  h('div', { class: 'mfa-grid' }, qr, h('div', {},
    h('div', { class: 'muted small', text: 'Key (for typing it in)' }), h('div', { class: 'mono key', text: start.secret }),
    field('Code from the app', code), go))));
  code.focus();
}

// ------------------------------------------------------------------ the page
export async function renderAccount({ store }) {
  const body = h('div');
  const page = h('div', { class: 'page' }, pageHeader({ trail: [['Home', '#/home'], ['My account']], title: 'My account', ic: 'user', subtitle: 'Your name, password, two-factor sign-in and sessions' }), body);
  async function draw() {
    const me = await auth.account();
    // --- profile
    const name = h('input', { value: me.full_name, 'aria-label': 'Full name', autocomplete: 'name' });
    const email = h('input', { type: 'email', value: me.email, 'aria-label': 'Email', autocomplete: 'email' });
    const pErr = banner();
    const profile = card('Profile', h('div', { class: 'bd' }, pErr,
      h('div', { class: 'formgrid' }, field('Username', h('input', { value: me.username, disabled: true })), field('Full name', name),
        field('Email', email, 'Used for password resets and invitations.')),
      h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: async () => {
        try { await auth.saveAccount({ full_name: name.value, email: email.value }); toast('Saved.', 'ok'); pErr.hidden = true; } catch (e) { say(pErr, e.message); }
      } }),
      h('div', { class: 'muted small', style: 'margin-top:10px', text: `Account created ${me.created_at ? new Date(me.created_at * 1000).toLocaleDateString() : '-'} · last sign-in ${me.last_login_at ? relTime(me.last_login_at) : '-'}${me.last_login_ip ? ` from ${me.last_login_ip}` : ''}` })));
    // --- password
    const cur = h('input', { type: 'password', autocomplete: 'current-password', 'aria-label': 'Current password' });
    const np = newPassword(me.password_rules);
    const wErr = banner();
    const password = card('Password', h('div', { class: 'bd' }, wErr,
      h('div', { class: 'muted small', style: 'margin-bottom:10px', text: `Last changed ${me.password_changed_at ? relTime(me.password_changed_at) : 'never'}. Changing it signs you out everywhere else.` }),
      h('div', { style: 'max-width:420px' }, field('Current password', cur), np),
      h('button', { class: 'btn primary', type: 'button', text: 'Change password', onclick: async () => {
        try {
          const res = await auth.changePassword(cur.value, np.value());
          toast(res.other_sessions_ended ? `Password changed. ${res.other_sessions_ended} other session(s) signed out.` : 'Password changed.', 'ok'); draw();
        } catch (e) { say(wErr, e.message); }
      } })));
    // --- two-factor
    const mHost = h('div');
    const m = me.mfa;
    if (m.enabled) {
      mHost.replaceChildren(h('div', { class: 'banner ok' }, icon('check'), h('div', { text: `Two-factor sign-in is on (since ${new Date(m.enabled_at * 1000).toLocaleDateString()}). ${m.recovery_left} recovery code${m.recovery_left === 1 ? '' : 's'} left.` })),
        h('div', { style: 'display:flex;gap:8px;flex-wrap:wrap' },
          h('button', { class: 'btn', type: 'button', text: 'New recovery codes', onclick: () => askPassword('New recovery codes', 'The old codes stop working.', async (pw) => {
            const { recovery_codes: codes } = await auth.mfaCodes(pw);
            let closeIt = () => {};
            dialog({ title: 'Your new recovery codes', body: recoveryCodes(codes, () => closeIt(), 'Done'), actions: (close) => { closeIt = close; return []; } });
            draw();
          }) }),
          m.required ? h('span', { class: 'muted small', text: 'Required by the portal\'s policy: it cannot be turned off.' })
            : h('button', { class: 'btn', type: 'button', text: 'Turn off', onclick: () => askPassword('Turn off two-factor sign-in', 'Signing in then needs only your password.', async (pw) => {
              await auth.mfaOff(pw); toast('Two-factor sign-in is off.', 'ok'); draw();
            }) })));
    } else {
      mHost.replaceChildren(h('p', { class: 'muted', style: 'margin-top:0', text: 'A code from an app on your phone, asked after the password. Someone who learns your password still cannot sign in.' }),
        h('button', { class: 'btn primary', type: 'button', text: 'Set up two-factor sign-in', onclick: () => mfaSetup(mHost, draw) }));
    }
    const mfa = card('Two-factor sign-in', h('div', { class: 'bd' }, mHost));
    // --- recovery key
    const rkHost = h('div', { class: 'bd' },
      me.recovery_key_at
        ? h('div', { class: 'banner ok' }, icon('check'), h('div', { text: `You have a recovery key (made ${relTime(me.recovery_key_at)}). It sets a new password if you forget yours, without email.` }))
        : h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: 'No recovery key yet. Without one, a forgotten password needs email or an administrator.' })),
      h('button', { class: me.recovery_key_at ? 'btn' : 'btn primary', type: 'button', text: me.recovery_key_at ? 'Make a new recovery key' : 'Make a recovery key', onclick: () => askPassword(
        'Recovery key', me.recovery_key_at ? 'A new key replaces the old one: the old one stops working.' : 'Confirm it is you.', async (pw) => {
          const { recovery_key: key } = await auth.newRecoveryKey(pw);
          let closeIt = () => {};
          dialog({ title: 'Your recovery key', body: recoveryKeyPanel(key, me.username, () => { closeIt(); draw(); }, 'Done'), actions: (close) => { closeIt = close; return []; } });
        }) }));
    const recovery = card('Recovery key', rkHost);
    // --- sessions
    const sessions = card('Where you are signed in', h('div', {},
      h('div', { class: 'tablewrap' }, h('table', { class: 'grid' }, h('thead', {}, h('tr', {}, ['Browser', 'Address', 'Signed in', 'Last active', ''].map((t) => h('th', { text: t })))),
        h('tbody', {}, me.sessions.map((s) => h('tr', {},
          h('td', { style: 'white-space:normal;max-width:360px', class: 'small' }, browserName(s.agent), s.current ? h('span', { class: 'chip ok', style: 'margin-left:6px', text: 'this browser' }) : null),
          h('td', { class: 'mono small', text: s.ip }), h('td', { text: relTime(s.created), title: new Date(s.created * 1000).toLocaleString() }), h('td', { text: relTime(s.last_seen) }),
          h('td', {}, s.current ? null : h('button', { class: 'linkbtn', type: 'button', text: 'Sign out', onclick: async () => { await auth.endSessions(s.id); toast('Signed out there.', 'ok'); draw(); } }))))))),
      h('div', { class: 'bd', style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
        h('button', { class: 'btn', type: 'button', text: 'Sign out everywhere else', disabled: me.sessions.length < 2, onclick: async () => {
          const r = await auth.endSessions(); toast(`${r.ended} session(s) signed out.`, 'ok'); draw();
        } }),
        h('span', { class: 'muted small', text: `A session ends after ${me.policy.idle_minutes} minutes without use, and after ${me.policy.max_session_hours} hours at most.` }))));
    body.replaceChildren(profile, password, recovery, mfa, sessions);
  }
  await draw();
  return page;
}

function askPassword(title, message, run) {
  const pw = h('input', { type: 'password', autocomplete: 'current-password', 'aria-label': 'Your password' });
  const err = banner();
  dialog({ title, body: h('div', {}, err, h('p', { class: 'muted', style: 'margin-top:0', text: message }), field('Your password', pw)),
    actions: (close) => [h('button', { class: 'btn', text: 'Cancel', onclick: close }), h('button', { class: 'btn primary', text: 'Continue', onclick: async () => {
      try { await run(pw.value); close(); } catch (e) { say(err, e.message); }
    } })] });
}

export function browserName(ua = '') {
  const b = /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox' : /Safari\//.test(ua) ? 'Safari' : ua ? 'Browser' : 'Unknown';
  const os = /Windows/.test(ua) ? 'Windows' : /Mac OS X/.test(ua) ? 'macOS' : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Linux/.test(ua) ? 'Linux' : '';
  return os ? `${b} on ${os}` : b;
}

export { confirmDialog };
