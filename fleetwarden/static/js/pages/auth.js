// The screens before the portal opens: first-run setup, sign in (and the two-factor code), forgotten password,
// a reset link, an invitation, a request for access, and the steps the sign-in policy asks for after signing in
// (a new password, two-factor set-up). Links in emails open #/reset/<token> and #/invite/<token>.
import { auth } from '../api.js';
import { h, icon, mount, setTitle, state } from '../ui.js';
import { banner, field, mfaSetup, newPassword, recoveryKeyPanel, say } from './account.js';
import { helpArticle, helpLink } from './help.js';

let root; let status; let onDone;

function frame(title, sub, ...content) {
  setTitle(title);
  const org = status && status.org_name;
  mount(root, h('div', { class: 'authwrap' }, h('div', { class: 'authcard' },
    h('div', { class: 'brandc' }, h('span', { class: 'logo', style: 'width:30px;height:30px;border-radius:8px;background:var(--accent);display:grid;place-items:center;color:#fff' }, icon('db', 18)),
      h('div', {}, h('div', { text: state.productName }), org ? h('div', { class: 'muted', style: 'font-size:12.5px;font-weight:400', text: org }) : null)),
    h('h2', { text: title }), sub ? h('p', { class: 'muted', style: 'margin:0 0 18px', text: sub }) : null, ...content)));
  const first = root.querySelector('input:not([disabled])');
  if (first) first.focus();
}
const go = (hash) => { history.replaceState(null, '', location.pathname + hash); route(); };
const link = (text, hash) => h('a', { href: hash, onclick: (e) => { e.preventDefault(); go(hash); }, text });
const firstRules = (rules = []) => rules.filter((r) => !/last \d+ passwords/i.test(r));   // a first password has no history to repeat
const busy = (btn, on) => { btn.disabled = on; };

/** The screens before the portal opens. done(): signed in (main.js then checks what is still needed). */
export function renderAuth(el, st, done) {
  root = el; status = st; onDone = done;
  window.addEventListener('hashchange', () => { if (!document.querySelector('.shell')) route(); });   // links in help pages
  route();
}

function route() {
  const help = location.hash.match(/^#\/help\/([a-z0-9-]+)$/);
  if (help) return helpScreen(help[1]);
  const m = location.hash.match(/^#\/(reset|invite)\/([\w-]+)/);
  if (m) return m[1] === 'reset' ? resetScreen(m[2]) : inviteScreen(m[2]);
  if (status.bootstrap_needed) return setupScreen();
  if (status.mfa_pending) return codeScreen();
  if (location.hash === '#/forgot') return forgotScreen();
  if (location.hash === '#/recover') return recoverScreen();
  if (location.hash === '#/request-access' && status.signup === 'request') return requestScreen();
  return signInScreen();
}

// ------------------------------------------------------------------ sign in
function signInScreen(note) {
  const err = banner();
  const user = h('input', { id: 'u', autocomplete: 'username', required: true, spellcheck: 'false' });
  const pass = h('input', { id: 'p', type: 'password', autocomplete: 'current-password', required: true });
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Sign in' });
  frame('Sign in', 'Use your portal account.',
    note ? h('div', { class: 'banner ok' }, icon('check'), h('div', { text: note })) : null,
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        const res = await auth.login({ username: user.value.trim(), password: pass.value });
        if (res.mfa) { status.mfa_pending = true; codeScreen(); return; }
        await onDone();
      } catch (x) { say(err, x.message); busy(submit, false); pass.select(); }
    } }, err, field('Username or email', user, null, 'u'),
    h('div', { class: 'field' }, h('label', { for: 'p', style: 'display:flex' }, 'Password', h('span', { style: 'flex:1' }), link('Forgot password?', '#/forgot')), pass), submit),
    h('div', { class: 'auth-foot' }, status.signup === 'request' ? h('span', {}, 'No account? ', link('Request access', '#/request-access'))
      : h('span', { text: 'No account? Ask an administrator for an invitation.' })));
}

function codeScreen() {
  const err = banner();
  const code = h('input', { id: 'c', inputmode: 'numeric', autocomplete: 'one-time-code', class: 'code-in', maxlength: 9, placeholder: '123456' });
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Verify' });
  frame('Two-factor sign-in', 'Enter the six-digit code from your authenticator app.',
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        const res = await auth.loginCode(code.value.trim());
        if (res.recovery_left != null) { try { sessionStorage.setItem('fleetwarden.recoveryLeft', String(res.recovery_left)); } catch (x) { /* only a hint */ } }
        await onDone();
      } catch (x) {
        say(err, x.message); busy(submit, false); code.select();
        if (x.status === 401 && /again/.test(x.message)) { status.mfa_pending = false; setTimeout(() => signInScreen(), 1500); }
        if (x.status === 423) { status.mfa_pending = false; }
      }
    } }, err, field('Code', code, 'Phone not at hand? Enter one of your recovery codes instead (like ABC-123).', 'c'), submit),
    h('div', { class: 'auth-foot' }, h('a', { href: '#', onclick: async (e) => { e.preventDefault(); await auth.logout().catch(() => null); status.mfa_pending = false; signInScreen(); }, text: 'Back to sign in' })));
}

// ------------------------------------------------------------------ first-run setup
function setupScreen() {
  const err = banner();
  const code = status.setup_code_needed ? h('input', { id: 'sc', autocomplete: 'off', spellcheck: 'false', placeholder: 'ABCD-1234-EF56', class: 'mono' }) : null;
  const org = h('input', { id: 'o', placeholder: 'For example: Acme Corp', autocomplete: 'organization' });
  const name = h('input', { id: 'n', autocomplete: 'name' });
  const email = h('input', { id: 'e', type: 'email', autocomplete: 'email' });
  const user = h('input', { id: 'u', autocomplete: 'username', spellcheck: 'false' });
  const pw = newPassword(firstRules(status.password_rules), { label: 'Password' });
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Create the owner account' });
  frame('Set up the portal', 'No accounts exist yet. This first account owns the portal: it manages users, servers and settings.',
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        const res = await auth.setup({ setup_code: code ? code.value.trim() : undefined, org_name: org.value.trim(), full_name: name.value.trim(), email: email.value.trim(),
          username: user.value.trim(), password: pw.value() });
        frame('Save your recovery key', 'One last step: the way back in if you ever forget your password.',
          recoveryKeyPanel(res.recovery_key, res.username, () => onDone(), 'Continue to the portal'));
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, err,
    code ? setupCodeField(code) : null,
    field('Organisation (optional)', org, 'Shown on the sign-in page and in emails.', 'o'),
    h('div', { class: 'auth-2' }, field('Your name', name, null, 'n'), field('Email (optional)', email, 'For password resets.', 'e')),
    field('Username', user, null, 'u'), pw, submit));
}

// the portal is opened from another computer: the code proves the person also runs the installation
const setupCodeField = (code) => h('div', {}, field('Setup code', code, 'Shown in the portal\'s log when it starts, and saved in its data folder.', 'sc'),
  h('div', { class: 'hint' }, helpLink('sign-in-and-recovery', 'Where to find the setup code')));

// a help page before signing in (linked from the screens below)
async function helpScreen(slug) {
  frame('Help', null, h('div', { class: 'muted', text: 'Loading...' }));
  const { title, body } = await helpArticle(slug);
  frame(title, null, body, h('div', { class: 'auth-foot' }, h('a', { href: '#/', onclick: (e) => { e.preventDefault(); if (history.length > 1) history.back(); else go('#/'); }, text: 'Back' })));
  root.querySelector('.authcard').classList.add('wide');
}

// ------------------------------------------------------------------ forgot, reset, invitation, request
function forgotScreen() {
  const err = banner();
  const other = h('details', { class: 'auth-more' }, h('summary', { text: 'No recovery key?' }),
    h('p', { class: 'small', text: 'Ask an administrator of the portal to send you a reset link. If you run the portal yourself, you can set a new password on its computer.' }),
    h('p', { class: 'small' }, helpLink('sign-in-and-recovery', 'All the ways back in')));
  const byKey = h('a', { class: 'btn primary', href: '#/recover', onclick: (e) => { e.preventDefault(); go('#/recover'); }, text: 'Use my recovery key' });
  let byEmail;
  if (status.email_ready) {
    const login = h('input', { id: 'l', autocomplete: 'username', spellcheck: 'false' });
    const submit = h('button', { class: 'btn', type: 'submit', text: 'Email me a link' });
    byEmail = h('form', { class: 'auth-or', onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        await auth.forgot(login.value.trim());
        frame('Check your email', 'If an account with an email address matches, a link is on its way. It works once and expires soon. Nothing arrived? Check the spam folder, use your recovery key, or ask an administrator.',
          h('div', { class: 'auth-foot' }, link('Use my recovery key', '#/recover'), ' · ', link('Back to sign in', '#/')));
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, h('div', { class: 'muted small', text: 'Or get a link by email' }), err, field('Username or email', login, null, 'l'), submit);
  } else {
    byEmail = h('p', { class: 'auth-or muted small', text: 'This portal cannot send email yet, so reset links by email are not available.' });
  }
  frame('Forgot your password?', 'Choose a new one with the recovery key you saved when the account was made.',
    byKey, byEmail, other,
    h('div', { class: 'auth-foot' }, link('Back to sign in', '#/')));
}

function recoverScreen() {
  const err = banner();
  const login = h('input', { id: 'l', autocomplete: 'username', spellcheck: 'false' });
  const key = h('input', { id: 'k', autocomplete: 'off', spellcheck: 'false', class: 'mono', placeholder: 'ABCDE-FGHJK-LMNPQ-RSTUV' });
  const pw = newPassword(status.password_rules || []);
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Save the new password' });
  frame('Use your recovery key', 'The key you saved (copied or downloaded) when the account was made.',
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        const res = await auth.recover(login.value.trim(), key.value.trim(), pw.value());
        history.replaceState(null, '', location.pathname);
        frame('Password saved', `Your recovery key was used up. Here is a new one for "${res.username}": save it the same way.`,
          recoveryKeyPanel(res.recovery_key, res.username, () => signInScreen(`Password saved. Sign in with it${res.mfa ? ' and your two-factor code' : ''}. Every other session of this account was signed out.`), 'Go to sign in'));
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, err, field('Username or email', login, null, 'l'), field('Recovery key', key, 'Letters and digits; the dashes do not matter.', 'k'), pw, submit),
    h('div', { class: 'auth-foot' }, link('Back', '#/forgot')));
}

async function resetScreen(token) {
  let info;
  try { info = await auth.link(token); } catch (x) { badLink(x.message); return; }
  const err = banner();
  const pw = newPassword(info.password_rules);
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Save the new password' });
  frame('Choose a new password', `For the account "${info.username}".`,
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        const res = await auth.reset(token, pw.value());
        history.replaceState(null, '', location.pathname);
        signInScreen(`Password saved. Sign in with it${res.mfa ? ' and your two-factor code' : ''}. Every other session of this account was signed out.`);
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, err, pw, submit));
}

async function inviteScreen(token) {
  let info;
  try { info = await auth.link(token); } catch (x) { badLink(x.message); return; }
  const err = banner();
  const name = h('input', { id: 'n', value: info.full_name || '', autocomplete: 'name' });
  const user = h('input', { id: 'u', value: info.suggested_username || '', autocomplete: 'username', spellcheck: 'false' });
  const pw = newPassword(firstRules(info.password_rules), { label: 'Password' });
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Create my account' });
  frame(`Join ${info.org_name}`, `You were invited as ${info.email}. Choose how you sign in.`,
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        await auth.accept({ token, full_name: name.value.trim(), username: user.value.trim(), password: pw.value() });
        history.replaceState(null, '', location.pathname);
        await onDone();
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, err, field('Your name', name, null, 'n'), field('Username', user, 'What you sign in with (your email works too).', 'u'), pw, submit));
}

function badLink(message) {
  history.replaceState(null, '', location.pathname);
  frame('This link does not work', message, h('div', { class: 'auth-foot' }, link('Go to sign in', '#/')));
}

function requestScreen() {
  const err = banner();
  const name = h('input', { id: 'n', autocomplete: 'name' });
  const email = h('input', { id: 'e', type: 'email', autocomplete: 'email' });
  const reason = h('textarea', { id: 'r', rows: 3, placeholder: 'For example: DBA in the payments team, on call from next week' });
  const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Send the request' });
  frame('Request access', 'An administrator looks at the request. If it is approved, an invitation comes to your email.',
    h('form', { onsubmit: async (e) => {
      e.preventDefault(); busy(submit, true); err.hidden = true;
      try {
        await auth.requestAccess({ full_name: name.value.trim(), email: email.value.trim(), reason: reason.value.trim() });
        frame('Request sent', 'An administrator will look at it. You get an email when it is approved.', h('div', { class: 'auth-foot' }, link('Back to sign in', '#/')));
      } catch (x) { say(err, x.message); busy(submit, false); }
    } }, err, field('Your name', name, null, 'n'), field('Work email', email, null, 'e'), field('Why do you need access?', reason, null, 'r'), submit),
    h('div', { class: 'auth-foot' }, link('Back to sign in', '#/')));
}

// ------------------------------------------------------------------ steps the policy asks for after signing in
export function renderFinish(el, st, done) {
  root = el; status = st;
  const out = h('div', { class: 'auth-foot' }, h('a', { href: '#', onclick: async (e) => { e.preventDefault(); await auth.logout().catch(() => null); location.reload(); }, text: 'Sign out' }));
  if (st.needs.includes('password')) {
    const err = banner();
    const cur = h('input', { id: 'cp', type: 'password', autocomplete: 'current-password' });
    const pw = newPassword(st.password_rules);
    const submit = h('button', { class: 'btn primary', type: 'submit', text: 'Save and continue' });
    frame('Choose a new password', 'Your password was set by an administrator, or it is older than the portal allows. Choose your own.',
      h('form', { onsubmit: async (e) => {
        e.preventDefault(); busy(submit, true); err.hidden = true;
        try { await auth.changePassword(cur.value, pw.value()); await done(); } catch (x) { say(err, x.message); busy(submit, false); }
      } }, err, field('Current password', cur, null, 'cp'), pw, submit), out);
    return;
  }
  const host = h('div');
  frame('Set up two-factor sign-in', 'The portal requires a code from an authenticator app for your account, in addition to the password.', host, out);
  mfaSetup(host, done);
}
