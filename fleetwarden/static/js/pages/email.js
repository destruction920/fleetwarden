// Email: the mail account the portal sends from (password reset links, invitations, alert emails). The person picks
// their provider, types the address and its password (an app password for Gmail and Microsoft 365) and sends themselves
// a test; the server details fill in for the known providers and stay editable under "Server details".
import { v1 } from '../api.js';
import { h, icon, relTime, toast } from '../ui.js';
import { card, pageHeader } from '../layout.js';
import { helpLink } from './help.js';

const PROVIDERS = {
  gmail: { label: 'Gmail or Google Workspace', host: 'smtp.gmail.com', port: 587, security: 'starttls',
    password: 'An app password, not your normal Google password: Google account > Security > 2-Step Verification on > App passwords. Copy the 16 letters here.' },
  m365: { label: 'Microsoft 365 / Outlook', host: 'smtp.office365.com', port: 587, security: 'starttls',
    password: 'The mailbox password, or an app password when the account uses two-step sign-in. Your Microsoft 365 administrator may have to allow "Authenticated SMTP" for this mailbox.' },
  other: { label: 'Other mail server', host: '', port: 587, security: 'starttls',
    password: 'The password of this mail account. Leave the address and password empty only for a relay that does not ask for them.' },
};

const providerOf = (smtp) => (smtp.host === PROVIDERS.gmail.host ? 'gmail' : smtp.host === PROVIDERS.m365.host ? 'm365' : smtp.host ? 'other' : null);

function statusBanner(smtp) {
  if (!smtp.host) return h('div', { class: 'banner info' }, icon('info'), h('div', { text: 'Not set up yet: the portal cannot email password reset links, invitations or alerts.' }));
  if (!smtp.last) return h('div', { class: 'banner warn' }, icon('warn'), h('div', { text: `Set (${smtp.host}), but no email has gone out yet: send yourself a test below.` }));
  if (smtp.last.ok) return h('div', { class: 'banner ok' }, icon('check'), h('div', { text: `Working: the last email went out ${relTime(smtp.last.at)}.` }));
  return h('div', { class: 'banner bad' }, icon('warn'), h('div', {}, h('b', { text: `The last email could not be sent (${relTime(smtp.last.at)}): ` }), `${smtp.last.error}.`));
}

export async function renderEmail({ store }) {
  const page = h('div', { class: 'page' });
  const data = await v1.alertContacts();
  let smtp = data.smtp;
  const fromConfig = smtp.source === 'config';                 // set in service.conf: shown, not changed here
  const may = data.may_manage && !fromConfig;

  const status = h('div');
  const err = h('div', { class: 'banner bad', hidden: true });
  let provider = providerOf(smtp);

  const address = h('input', { type: 'email', value: smtp.username || '', autocomplete: 'off', placeholder: 'name@yourcompany.com', 'aria-label': 'Email address', disabled: !may });
  const password = h('input', { type: 'password', autocomplete: 'new-password', placeholder: smtp.password_set ? 'Saved - leave empty to keep it' : '', 'aria-label': 'Password', disabled: !may });
  const passHint = h('div', { class: 'hint' });
  const host = h('input', { type: 'text', value: smtp.host || '', placeholder: 'smtp.yourcompany.com', 'aria-label': 'Mail server', disabled: !may });
  const port = h('input', { type: 'number', value: smtp.port || 587, min: 1, max: 65535, 'aria-label': 'Port', style: 'width:110px', disabled: !may });
  const security = h('select', { 'aria-label': 'Security', disabled: !may }, [['starttls', 'STARTTLS (usually port 587)'], ['ssl', 'SSL/TLS (usually port 465)'], ['none', 'None (port 25, trusted network only)']]
    .map(([v, t]) => h('option', { value: v, text: t, selected: v === (smtp.security || 'starttls') })));
  const from = h('input', { type: 'email', value: smtp.from_address && smtp.from_address !== smtp.username ? smtp.from_address : '', autocomplete: 'off', placeholder: 'The email address above', 'aria-label': 'Send as', disabled: !may });
  const details = h('details', { class: 'email-details' }, h('summary', { text: 'Server details' }),
    h('div', { class: 'field' }, h('label', { text: 'Mail server and port' }), h('div', { style: 'display:flex;gap:6px' }, host, port)),
    h('div', { class: 'field' }, h('label', { text: 'Security' }), security),
    h('div', { class: 'field' }, h('label', { text: 'Send as (optional)' }), from, h('div', { class: 'hint', text: 'Another address the emails show as sender, when this account may send as it. Empty: the email address above.' })));

  const pickers = h('div', { class: 'seg', role: 'group', 'aria-label': 'Email provider' });
  function choose(p, fill) {
    provider = p;
    pickers.querySelectorAll('button').forEach((b) => { b.classList.toggle('on', b.dataset.p === p); b.setAttribute('aria-pressed', String(b.dataset.p === p)); });
    const conf = PROVIDERS[p];
    if (fill) { host.value = conf.host; port.value = conf.port; security.value = conf.security; }
    passHint.textContent = conf.password;
    details.open = p === 'other';
    form.hidden = false;
  }
  Object.entries(PROVIDERS).forEach(([k, conf]) => pickers.append(h('button', { type: 'button', 'data-p': k, text: conf.label, disabled: !may, onclick: () => choose(k, k !== 'other' || providerOf({ host: host.value }) !== 'other') })));

  const body = () => ({ host: host.value.trim(), port: Number(port.value), security: security.value, username: address.value.trim(),
    password: password.value, from_address: from.value.trim() || address.value.trim() });
  async function save() {
    err.hidden = true;
    const out = await v1.saveAlertSmtp(body());
    smtp = out.smtp;
    password.value = '';
    password.placeholder = smtp.password_set ? 'Saved - leave empty to keep it' : '';
    return out;
  }
  const fail = (e) => { err.replaceChildren(icon('warn'), h('div', { text: e.message })); err.hidden = false; };
  const refresh = async () => { smtp = (await v1.alertContacts()).smtp; status.replaceChildren(statusBanner(smtp)); };

  const testBtn = h('button', { class: 'btn primary', type: 'button', text: fromConfig ? 'Send me a test' : 'Save and send me a test', onclick: async () => {
    testBtn.disabled = true;
    try {
      if (!fromConfig) await save();
      const r = await v1.testAlertSmtp();
      toast(`Test email sent to ${r.to}. Check that it arrived (and the spam folder).`, 'ok', 9000);
    } catch (e) { fail(e); }
    await refresh();
    testBtn.disabled = false;
  } });
  const saveBtn = h('button', { class: 'btn', type: 'button', text: 'Save', onclick: async () => {
    try { await save(); toast('Saved.', 'ok'); } catch (e) { fail(e); }
    await refresh();
  } });
  const clearBtn = smtp.host ? h('button', { class: 'linkbtn', type: 'button', text: 'Stop sending email', onclick: async () => {
    try { await v1.saveAlertSmtp({ host: '', port: 587, security: 'starttls', username: '', from_address: '', clear_password: true }); toast('Email is off.', 'ok'); location.reload(); } catch (e) { fail(e); }
  } }) : null;

  const form = h('div', { hidden: !provider },
    h('div', { class: 'field' }, h('label', { text: 'Email address' }), address, h('div', { class: 'hint', text: 'The mail account the portal signs in to and sends from.' })),
    h('div', { class: 'field' }, h('label', { text: 'Password' }), password, passHint),
    details,
    may ? h('div', { class: 'email-actions' }, testBtn, saveBtn, h('span', { style: 'flex:1' }), clearBtn)
      : fromConfig && data.may_manage ? h('div', { class: 'email-actions' }, testBtn) : null);

  status.replaceChildren(statusBanner(smtp));
  page.append(
    pageHeader({ trail: [['Home', '#/home'], ['Email']], title: 'Email', ic: 'mail', subtitle: 'The mail account the portal sends from', extra: helpLink('email') }),
    status,
    card('Send email from', h('div', { class: 'email-form' }, err,
      h('p', { class: 'muted', style: 'margin-top:0', text: 'Password reset links, invitations and alert emails go out through this account. The password is stored encrypted and never shown again.' }),
      h('div', { class: 'field' }, h('label', { text: 'Your email provider' }), pickers),
      fromConfig ? h('div', { class: 'banner info' }, icon('info'), h('div', {},
        'These settings come from the portal\'s configuration and can only be changed there. ', helpLink('configuration'))) : null,
      form,
      may || fromConfig ? null : h('p', { class: 'muted', text: 'Changing it needs the "Manage notifications" permission.' }))));
  if (provider) choose(provider, false);
  if (fromConfig) { form.hidden = false; details.open = true; }
  return page;
}
