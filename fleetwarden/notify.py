"""
Where alerts go, as Grafana does it:

  * contact points  - a named destination: an email list, a Slack / Microsoft Teams / Google Chat / Discord channel,
                      Telegram, PagerDuty or any webhook. Addresses that carry a token (webhook URLs, keys, the SMTP
                      password) are sealed with the credential store's master key and never sent back to a browser.
  * notification policies - which contact points get which alerts: a default policy for everything, and specific
                      policies matched in order (by severity, server, server group, engine or rule). A policy can stop
                      the search or let it continue to the next one.
  * silences        - "do not notify" for some servers / rules until a time; alerts still fire and are recorded.
  * grouping        - alerts that change within the group wait of a policy are sent to a contact point in one message,
                      and an alert that keeps firing is repeated every "repeat interval" until it is acknowledged.

Files in runtime/: alert_contacts.json, alert_policies.json, alert_silences.json, alert_smtp.json.
"""
import json
import logging
import os
import smtplib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from email.message import EmailMessage

from . import config, credstore

logger = logging.getLogger(__name__)
_lock = threading.RLock()

SEV_NAMES = {0: 'Critical', 1: 'Error', 2: 'Warning', 3: 'Informational', 4: 'Verbose'}

# field: (label, kind, required, hint). kind 'secret' is sealed and write-only.
TYPES = {
    'email': {'label': 'Email', 'fields': [('addresses', 'Email addresses', 'text', True, 'One or more, separated by commas or new lines.')]},
    'slack': {'label': 'Slack', 'fields': [('url', 'Incoming webhook URL', 'secret', True, 'Slack: Apps > Incoming Webhooks > Add to a channel.')]},
    'teams': {'label': 'Microsoft Teams', 'fields': [('url', 'Workflow webhook URL', 'secret', True, 'Teams: channel > Workflows > "Post to a channel when a webhook request is received".')]},
    'google_chat': {'label': 'Google Chat', 'fields': [('url', 'Space webhook URL', 'secret', True, 'Google Chat: space > Apps and integrations > Webhooks.')]},
    'discord': {'label': 'Discord', 'fields': [('url', 'Channel webhook URL', 'secret', True, 'Discord: channel settings > Integrations > Webhooks.')]},
    'telegram': {'label': 'Telegram', 'fields': [('bot_token', 'Bot token', 'secret', True, 'From @BotFather.'),
                                                 ('chat_id', 'Chat ID', 'text', True, 'The chat, group or channel the bot posts to.')]},
    'pagerduty': {'label': 'PagerDuty', 'fields': [('routing_key', 'Integration key', 'secret', True, 'Events API v2 integration key of a PagerDuty service.')]},
    'webhook': {'label': 'Webhook', 'fields': [('url', 'URL', 'secret', True, 'Receives a JSON POST with the alerts.'),
                                               ('authorization', 'Authorization header', 'secret', False, 'Optional, for example "Bearer <token>".')]},
}
TIMINGS = {'group_wait': (0, 600), 'repeat_hours': (0, 168)}      # seconds; hours (0 = never repeat)
DEFAULT_POLICY = {'contacts': [], 'group_wait': 30, 'repeat_hours': 4}


class NotifyError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _path(name):
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), name)


def _read(name, default):
    try:
        with open(_path(name), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = _path(name) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, _path(name))


def _store():
    return credstore.get_store()


# ------------------------------------------------------------------ contact points
def contacts():
    return _read('alert_contacts.json', [])


def public_contact(c):
    """What a browser sees: secrets only as "set"."""
    return {'id': c['id'], 'name': c['name'], 'type': c['type'], 'type_label': TYPES.get(c['type'], {}).get('label', c['type']),
            'settings': dict(c.get('settings') or {}), 'secrets_set': sorted((c.get('sealed') or {}).keys()),
            'send_resolved': c.get('send_resolved', True), 'created_by': c.get('created_by'), 'created_at': c.get('created_at'),
            'last_sent_at': c.get('last_sent_at'), 'last_error': c.get('last_error')}


def _url_ok(v):
    return v.startswith('https://') or v.startswith('http://')


def check_contact(body, existing=None):
    """-> (name, type, settings, secrets_to_seal {field: text}, send_resolved). Missing secrets keep the stored ones."""
    b = body or {}
    name = str(b.get('name') or '').strip()
    if not name or len(name) > 60:
        raise NotifyError('Give the contact point a name (up to 60 characters).', 'name')
    kind = str(b.get('type') or (existing or {}).get('type') or '')
    if kind not in TYPES:
        raise NotifyError('Choose how to notify: ' + ', '.join(t['label'] for t in TYPES.values()) + '.', 'type')
    if existing and existing['type'] != kind:
        existing = None                        # a changed type keeps nothing of the old one
    given = b.get('settings') if isinstance(b.get('settings'), dict) else {}
    settings, secret = {}, {}
    for key, label, fkind, required, _ in TYPES[kind]['fields']:
        value = str(given.get(key) or '').strip()
        if fkind == 'secret':
            have = existing and key in (existing.get('sealed') or {})
            if not value and required and not have:
                raise NotifyError(f'Enter the {label.lower()}.', key)
            if value:
                if key == 'url' and not _url_ok(value):
                    raise NotifyError('The URL starts with https:// (or http://).', key)
                if len(value) > 2000:
                    raise NotifyError(f'The {label.lower()} is too long.', key)
                secret[key] = value
        else:
            if required and not value:
                raise NotifyError(f'Enter the {label.lower()}.', key)
            settings[key] = value[:2000]
    if kind == 'email':
        addrs = [a.strip() for a in settings['addresses'].replace(';', ',').replace('\n', ',').split(',') if a.strip()]
        bad = [a for a in addrs if '@' not in a or ' ' in a]
        if bad or not addrs:
            raise NotifyError(f'Not an email address: {", ".join(bad) or "-"}.', 'addresses')
        settings['addresses'] = ', '.join(addrs)
    return name, kind, settings, secret, b.get('send_resolved', True) is not False


def save_contact(body, user, contact_id=None):
    with _lock:
        items = contacts()
        old = next((c for c in items if c['id'] == contact_id), None) if contact_id else None
        if contact_id and not old:
            raise LookupError('This contact point does not exist (any more).')
        name, kind, settings, secret, resolved = check_contact(body, old)
        if any(c['name'].lower() == name.lower() and c['id'] != contact_id for c in items):
            raise NotifyError(f'A contact point named "{name}" already exists.', 'name')
        sealed = dict(old.get('sealed') or {}) if old and old['type'] == kind else {}
        for k, v in secret.items():
            sealed[k] = _store().seal(v)
        keep = {f[0] for f in TYPES[kind]['fields'] if f[2] == 'secret'}
        sealed = {k: v for k, v in sealed.items() if k in keep}
        c = {**(old or {}), 'id': contact_id or uuid.uuid4().hex[:12], 'name': name, 'type': kind, 'settings': settings, 'sealed': sealed,
             'send_resolved': resolved}
        if not old:
            c.update(created_by=user, created_at=time.time())
        else:
            c.update(changed_by=user, changed_at=time.time())
        items = [c if x['id'] == c['id'] else x for x in items] if old else items + [c]
        _write('alert_contacts.json', items)
    return c


def delete_contact(contact_id):
    with _lock:
        items = contacts()
        c = next((x for x in items if x['id'] == contact_id), None)
        if not c:
            raise LookupError('This contact point does not exist (any more).')
        pol = policies()
        used = [r['name'] for r in pol['routes'] if contact_id in r.get('contacts', [])] + (['the default policy'] if contact_id in pol['default']['contacts'] else [])
        if used:
            raise NotifyError(f'"{c["name"]}" is used by {", ".join(used)}. Take it out of those policies first.')
        _write('alert_contacts.json', [x for x in items if x['id'] != contact_id])
    return c


def contact_with_secrets(c):
    return {**c, 'secrets': {k: _store().unseal(v) for k, v in (c.get('sealed') or {}).items()}}


@credstore.on_rotate
def _reseal(unseal_old, seal_new):
    with _lock:
        items = contacts()
        if any(c.get('sealed') for c in items):
            _write('alert_contacts.json', [{**c, 'sealed': {k: seal_new(unseal_old(v)) for k, v in (c.get('sealed') or {}).items()}} for c in items])
        smtp = _read('alert_smtp.json', {})
        if smtp.get('sealed_password'):
            smtp['sealed_password'] = seal_new(unseal_old(smtp['sealed_password']))
            _write('alert_smtp.json', smtp)


def _mark(contact_id, error):
    with _lock:
        items = contacts()
        for c in items:
            if c['id'] == contact_id:
                c['last_sent_at'] = time.time()
                c['last_error'] = (str(error)[:300] if error else None)
        _write('alert_contacts.json', items)


# ------------------------------------------------------------------ email server
SMTP_SECURITY = ('starttls', 'ssl', 'none')


def email_ready():
    return bool(smtp_settings()['host'])


def send_email(to, subject, text):
    """One plain-text email through the portal's email server (alerts, invitations, password resets)."""
    smtp = smtp_settings(public=False)
    if not smtp['host']:
        raise NotifyError('No email server is set. Set one under Alerts > Contact points > Email server.')
    msg = EmailMessage()
    msg['Subject'], msg['From'], msg['To'] = subject, smtp['from_address'], to
    msg.set_content(text)
    try:
        if smtp['security'] == 'ssl':
            server = smtplib.SMTP_SSL(smtp['host'], smtp['port'], timeout=15, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(smtp['host'], smtp['port'], timeout=15)
        with server:
            if smtp['security'] == 'starttls':
                server.starttls(context=ssl.create_default_context())
            if smtp['username']:
                server.login(smtp['username'], smtp.get('password') or '')
            server.send_message(msg)
        _write('email_last.json', {'ok': True, 'at': time.time(), 'subject': subject})
    except smtplib.SMTPAuthenticationError as exc:
        _failed(subject, f'the mail server refused the user name or password ({_reply(exc)})')
        raise NotifyError(f'the mail server refused the user name or password ({_reply(exc)}). Gmail and Microsoft 365 '
                          'need an app password here, not the normal password of the mailbox.') from None
    except smtplib.SMTPResponseException as exc:
        _failed(subject, f'the mail server answered {exc.smtp_code} {_reply(exc)}')
        if exc.smtp_code == 530 and not smtp['username']:
            raise NotifyError('the mail server wants the portal to sign in first: fill in User name (usually the full email '
                              'address) and Password, then try again.') from None
        raise NotifyError(f'the email could not be sent: the mail server answered {exc.smtp_code} {_reply(exc)}') from None
    except (smtplib.SMTPException, OSError) as exc:
        why = _network_reason(exc, smtp)
        _failed(subject, why)
        raise NotifyError(f'the email could not be sent: {why}') from None


def _network_reason(exc, smtp):
    """The usual ways reaching a mail server fails, in plain words; anything else as it is."""
    where = f'{smtp["host"]}:{smtp["port"]}'
    if isinstance(exc, ConnectionRefusedError):
        return f'nothing answers at {where}. Check the server name and the port'
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f'no answer from {where} within 15 seconds. A firewall may block it, or the port is wrong'
    if isinstance(exc, socket.gaierror):
        return f'the server name "{smtp["host"]}" is not known. Check how it is spelled'
    if isinstance(exc, ssl.SSLError) or isinstance(exc, smtplib.SMTPServerDisconnected):
        return (f'the secure connection to {where} failed ({exc}). Check that Security matches the port: '
                'STARTTLS for 587, SSL/TLS for 465')
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return f'{where} does not offer STARTTLS. Try SSL/TLS (port 465), or None on a trusted network'
    return str(exc)


def _failed(subject, error):
    try:
        _write('email_last.json', {'ok': False, 'at': time.time(), 'subject': subject, 'error': error[:300]})
    except OSError:
        pass


def _reply(exc):
    """The mail server's answer in one short line, without its help links and request ids."""
    text = exc.smtp_error.decode('utf-8', 'replace') if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
    words = [w for w in text.split() if not (w[:1].isdigit() and w.count('.') == 2)]     # drop codes like 5.7.8
    first = ' '.join(words).split('. ')[0].rstrip('.')                                   # the first sentence only
    return first[:200]


# Like Grafana's [smtp] section: the email settings can come from the configuration (service.conf, or the environment
# of a container) instead of the Email page. Then the page shows them and cannot change them.
SMTP_ENV = {'host': 'FLEETWARDEN_SMTP_HOST', 'port': 'FLEETWARDEN_SMTP_PORT', 'security': 'FLEETWARDEN_SMTP_SECURITY',
            'username': 'FLEETWARDEN_SMTP_USER', 'password': 'FLEETWARDEN_SMTP_PASSWORD', 'from_address': 'FLEETWARDEN_SMTP_FROM'}


def smtp_from_config():
    return bool(os.environ.get(SMTP_ENV['host'], '').strip())


def _smtp_config():
    env = {k: os.environ.get(v, '').strip() for k, v in SMTP_ENV.items()}
    try:
        port = int(env['port'] or 587)
    except ValueError:
        port = 587
    security = env['security'].lower() if env['security'].lower() in SMTP_SECURITY else 'starttls'
    return {'host': env['host'], 'port': port, 'security': security, 'username': env['username'],
            'from_address': env['from_address'] or env['username'], 'password': env['password']}


def smtp_settings(public=True):
    if smtp_from_config():
        c = _smtp_config()
        out = {k: c[k] for k in ('host', 'port', 'security', 'username', 'from_address')}
        out.update(password_set=bool(c['password']), source='config', last=_read('email_last.json', {}) or None)
        if not public and c['password']:
            out['password'] = c['password']
        return out
    s = _read('alert_smtp.json', {})
    out = {'host': s.get('host', ''), 'port': s.get('port', 587), 'security': s.get('security', 'starttls'), 'username': s.get('username', ''),
           'from_address': s.get('from_address', ''), 'password_set': bool(s.get('sealed_password')), 'source': 'portal',
           'last': _read('email_last.json', {}) or None}
    if not public and s.get('sealed_password'):
        out['password'] = _store().unseal(s['sealed_password'])
    return out


def save_smtp(body, user):
    if smtp_from_config():
        raise NotifyError('The email settings come from the configuration file (service.conf, FLEETWARDEN_SMTP_...): change them '
                          'there, then restart the service.')
    b = body or {}
    host = str(b.get('host') or '').strip()
    if host and (len(host) > 255 or ' ' in host or '/' in host):
        raise NotifyError('Enter the mail server name or address, for example smtp.example.com.', 'host')
    try:
        port = int(b.get('port') or 587)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise NotifyError('The port is a number from 1 to 65535.', 'port')
    security = b.get('security') or 'starttls'
    if security not in SMTP_SECURITY:
        raise NotifyError('Security is STARTTLS, SSL/TLS or none.', 'security')
    sender = str(b.get('from_address') or '').strip()
    if host and '@' not in sender:
        raise NotifyError('Enter the address emails are sent from.', 'from_address')
    with _lock:
        old = _read('alert_smtp.json', {})
        s = {'host': host, 'port': port, 'security': security, 'username': str(b.get('username') or '').strip()[:255], 'from_address': sender[:255],
             'changed_by': user, 'changed_at': time.time()}
        if b.get('password'):
            s['sealed_password'] = _store().seal(str(b['password']))
        elif b.get('clear_password'):
            pass
        elif old.get('sealed_password'):
            s['sealed_password'] = old['sealed_password']
        _write('alert_smtp.json', s)
    return smtp_settings()


# ------------------------------------------------------------------ notification policies
def policies():
    p = _read('alert_policies.json', {})
    default = {**DEFAULT_POLICY, **(p.get('default') or {})}
    return {'default': default, 'routes': [r for r in p.get('routes') or [] if isinstance(r, dict)]}


def _ints(values, lo, hi):
    out = []
    for v in values if isinstance(values, list) else []:
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if lo <= v <= hi and v not in out:
            out.append(v)
    return out


def _strs(values):
    return sorted({str(v).strip()[:120] for v in (values if isinstance(values, list) else []) if str(v).strip()})[:500]


def _timing(body, key, default):
    lo, hi = TIMINGS[key]
    try:
        v = float(body.get(key, default))
    except (TypeError, ValueError):
        raise NotifyError(f'{key.replace("_", " ")} is a number.', key) from None
    if not lo <= v <= hi:
        raise NotifyError(f'{key.replace("_", " ").capitalize()} is between {lo} and {hi}.', key)
    return v


def save_policies(body, user):
    b = body or {}
    known = {c['id'] for c in contacts()}
    d = b.get('default') if isinstance(b.get('default'), dict) else {}

    def contacts_of(x, where):
        ids = _strs(x.get('contacts'))
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise NotifyError(f'{where}: a contact point no longer exists. Choose again.', 'contacts')
        return ids
    default = {'contacts': contacts_of(d, 'Default policy'), 'group_wait': _timing(d, 'group_wait', 30), 'repeat_hours': _timing(d, 'repeat_hours', 4)}
    routes = []
    for i, r in enumerate(b.get('routes') if isinstance(b.get('routes'), list) else []):
        if not isinstance(r, dict):
            continue
        name = str(r.get('name') or '').strip()[:60] or f'Policy {i + 1}'
        m = r.get('match') if isinstance(r.get('match'), dict) else {}
        match = {'severities': _ints(m.get('severities'), 0, 4), 'servers': _strs(m.get('servers')), 'groups': _strs(m.get('groups')),
                 'engines': _strs(m.get('engines')), 'rules': _strs(m.get('rules'))}
        ids = contacts_of(r, name)
        if not ids and not r.get('mute'):
            raise NotifyError(f'{name}: choose at least one contact point (or make it a policy that sends nothing).', 'contacts')
        routes.append({'id': str(r.get('id') or uuid.uuid4().hex[:10])[:20], 'name': name, 'match': match, 'contacts': ids,
                       'mute': bool(r.get('mute')), 'continue': bool(r.get('continue')),
                       'group_wait': _timing(r, 'group_wait', default['group_wait']), 'repeat_hours': _timing(r, 'repeat_hours', default['repeat_hours'])})
    if len(routes) > 100:
        raise NotifyError('At most 100 specific policies.')
    with _lock:
        _write('alert_policies.json', {'default': default, 'routes': routes, 'changed_by': user, 'changed_at': time.time()})
    return policies()


def _matches(match, alert, info):
    """info: {'groups': [group ids of the server], 'engine': engine id}. Every filled-in condition must hold."""
    if match.get('severities') and alert['severity'] not in match['severities']:
        return False
    if match.get('servers') and alert['server'] not in match['servers']:
        return False
    if match.get('groups') and not set(match['groups']) & set(info.get('groups') or []):
        return False
    if match.get('engines') and info.get('engine') not in match['engines']:
        return False
    if match.get('rules') and alert.get('rule_id') not in match['rules']:
        return False
    return True


def route(alert, rule, info):
    """-> [(contact_id, policy)] for one alert. A rule may name one contact point itself (that wins)."""
    pol = policies()
    if rule and rule.get('contact'):
        return [(rule['contact'], {**pol['default'], 'name': 'the rule'})]
    out = []
    for r in pol['routes']:
        if _matches(r['match'], alert, info):
            if not r.get('mute'):
                out += [(c, r) for c in r['contacts']]
            if not r.get('continue'):
                return out
    if not out and not any(_matches(r['match'], alert, info) for r in pol['routes']):
        out = [(c, {**pol['default'], 'name': 'Default policy'}) for c in pol['default']['contacts']]
    return out


# ------------------------------------------------------------------ silences
def silences(include_expired=False):
    now = time.time()
    items = _read('alert_silences.json', [])
    for s in items:
        s['state'] = 'active' if s['starts'] <= now < s['ends'] else 'pending' if s['starts'] > now else 'expired'
    if not include_expired:
        items = [s for s in items if s['state'] != 'expired' or now - s['ends'] < 7 * 86400]
    return sorted(items, key=lambda s: (s['state'] != 'active', -s['ends']))


def add_silence(body, user, known_servers, known_rules):
    b = body or {}
    servers = _strs(b.get('servers'))
    rules = _strs(b.get('rules'))
    if [s for s in servers if s not in known_servers]:
        raise NotifyError('Unknown server in the silence.', 'servers')
    if [r for r in rules if r not in known_rules]:
        raise NotifyError('Unknown alert rule in the silence.', 'rules')
    try:
        starts = float(b.get('starts') or time.time())
        ends = float(b.get('ends') or 0)
    except (TypeError, ValueError):
        raise NotifyError('Choose when the silence ends.', 'ends') from None
    if ends <= max(starts, time.time()):
        raise NotifyError('The silence must end in the future, after it starts.', 'ends')
    if ends - starts > 366 * 86400:
        raise NotifyError('A silence lasts at most a year.', 'ends')
    comment = str(b.get('comment') or '').strip()[:300]
    if not comment:
        raise NotifyError('Say why (for example "planned maintenance").', 'comment')
    s = {'id': uuid.uuid4().hex[:12], 'servers': servers, 'rules': rules, 'starts': starts, 'ends': ends, 'comment': comment,
         'created_by': user, 'created_at': time.time()}
    with _lock:
        _write('alert_silences.json', [x for x in _read('alert_silences.json', []) if time.time() - x['ends'] < 30 * 86400] + [s])
    return s


def end_silence(silence_id, user):
    with _lock:
        items = _read('alert_silences.json', [])
        s = next((x for x in items if x['id'] == silence_id), None)
        if not s:
            raise LookupError('This silence does not exist (any more).')
        s['ends'] = min(s['ends'], time.time())
        s['ended_by'] = user
        _write('alert_silences.json', items)
    return s


def silenced_by(alert, now=None):
    now = now or time.time()
    for s in _read('alert_silences.json', []):
        if s['starts'] <= now < s['ends'] and (not s['servers'] or alert['server'] in s['servers']) and (not s['rules'] or alert.get('rule_id') in s['rules']):
            return s
    return None


# ------------------------------------------------------------------ messages
def _value(a, key='value'):
    v = a.get(key)
    return '-' if v is None else f'{v:g}'


def title_of(batch):
    firing = [a for st, a in batch if st == 'fired']
    resolved = [a for st, a in batch if st == 'resolved']
    test = [a for st, a in batch if st == 'test']
    if test:
        return 'Test notification from FleetWarden'
    parts = []
    if firing:
        one = firing[0]
        parts.append(f'[FIRING:{len(firing)}] ' + (f'{one["rule_name"]} on {one["server"]}' if len(firing) == 1 else f'{len(firing)} alerts'))
    if resolved:
        one = resolved[0]
        parts.append(f'[RESOLVED:{len(resolved)}] ' + (f'{one["rule_name"]} on {one["server"]}' if len(resolved) == 1 else f'{len(resolved)} alerts'))
    return ' '.join(parts)


def lines_of(batch, link=''):
    out = []
    for st, a in batch:
        sev = SEV_NAMES.get(a.get('severity'), '')
        if st == 'test':
            out.append('This contact point works. Alerts of the portal will arrive here.')
        elif st == 'fired':
            out.append(f'{"REPEAT " if a.get("repeat") else ""}FIRING [{sev}] {a["server"]}: {a["rule_name"]} - {a.get("condition", "")}; value {_value(a)}')
        else:
            out.append(f'RESOLVED [{sev}] {a["server"]}: {a["rule_name"]} - now {_value(a, "resolved_value")}')
    if link:
        out.append(link)
    return out


def _post(url, payload, headers=None, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                 headers={'Content-Type': 'application/json', 'User-Agent': 'DB-Fleet-Portal', **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:          # nosec B310 - http(s) only, checked when the contact is saved
            if resp.status >= 300:
                raise NotifyError(f'the receiver answered {resp.status}')
    except urllib.error.HTTPError as exc:
        body = ''
        try:
            body = exc.read(300).decode('utf-8', 'replace')
        except OSError:
            pass
        raise NotifyError(f'the receiver answered {exc.code} {exc.reason}{": " + body if body else ""}') from None
    except urllib.error.URLError as exc:
        raise NotifyError(f'could not reach it: {exc.reason}') from None
    except (OSError, ValueError) as exc:
        raise NotifyError(f'could not reach it: {exc}') from None


def deliver(contact, batch, link=''):
    """Sends one message (a batch of (state, alert)) to one contact point. Raises NotifyError when it fails."""
    c = contact_with_secrets(contact)
    sec, st = c['secrets'], c.get('settings') or {}
    title, lines = title_of(batch), lines_of(batch, link)
    text = title + '\n' + '\n'.join(lines)
    kind = c['type']
    if kind == 'slack':
        _post(sec['url'], {'text': f'*{title}*\n' + '\n'.join(lines)})
    elif kind == 'google_chat':
        _post(sec['url'], {'text': f'*{title}*\n' + '\n'.join(lines)})
    elif kind == 'discord':
        _post(sec['url'], {'content': f'**{title}**\n' + '\n'.join(lines)[:1900]})
    elif kind == 'teams':
        card = {'$schema': 'http://adaptivecards.io/schemas/adaptive-card.json', 'type': 'AdaptiveCard', 'version': '1.4',
                'body': [{'type': 'TextBlock', 'text': title, 'weight': 'Bolder', 'size': 'Medium', 'wrap': True}]
                + [{'type': 'TextBlock', 'text': ln, 'wrap': True, 'spacing': 'Small'} for ln in lines]}
        _post(sec['url'], {'type': 'message', 'text': text, 'attachments': [{'contentType': 'application/vnd.microsoft.card.adaptive', 'content': card}]})
    elif kind == 'telegram':
        _post(f'https://api.telegram.org/bot{sec["bot_token"]}/sendMessage', {'chat_id': st.get('chat_id'), 'text': text[:4000]})
    elif kind == 'pagerduty':
        for state, a in batch:
            sev = {0: 'critical', 1: 'error', 2: 'warning'}.get(a.get('severity'), 'info')
            event = {'routing_key': sec['routing_key'], 'event_action': 'resolve' if state == 'resolved' else 'trigger',
                     'dedup_key': f'fleetwarden-{a.get("id", "test")}',
                     'payload': {'summary': f'{a["rule_name"]} on {a["server"]}: {a.get("condition", "")}'[:1000], 'source': a['server'],
                                 'severity': sev, 'component': a.get('metric') or 'test', 'custom_details': {'value': a.get('value')}}}
            _post('https://events.pagerduty.com/v2/enqueue', event)
    elif kind == 'webhook':
        _post(sec['url'], {'title': title, 'text': text, 'status': 'resolved' if all(s == 'resolved' for s, _ in batch) else 'firing',
                           'alerts': [{**{k: a.get(k) for k in ('id', 'rule_id', 'rule_name', 'server', 'metric', 'severity', 'condition', 'value',
                                                               'resolved_value', 'fired_at', 'resolved_at')}, 'state': s} for s, a in batch]},
              {'Authorization': sec['authorization']} if sec.get('authorization') else None)
    elif kind == 'email':
        smtp = smtp_settings(public=False)
        if not smtp['host']:
            raise NotifyError('No email server is set. Set one under Contact points > Email server.')
        send_email(st['addresses'], title, '\n'.join(lines) + '\n\n-- FleetWarden\n')
    else:
        raise NotifyError(f'Unknown kind of contact point: {kind}.')


def test_contact(contact):
    deliver(contact, [('test', {'id': 'test', 'rule_name': 'Test', 'server': 'portal', 'severity': 3, 'condition': 'a test', 'value': 0})])


# ------------------------------------------------------------------ dispatch: grouping and repeats
_queue = {}            # contact id -> {'due': ts, 'batch': [(state, alert)], 'link': str}
_wake = threading.Event()
_thread = None
_on_sent = None        # callback(alert_ids, contact_id, error) - the alerts module records what was sent


def set_sent_callback(fn):
    global _on_sent
    _on_sent = fn


def enqueue(state, alert, rule, info, link=''):
    """An alert fired / resolved / is repeated: queue it for every contact point its policies name. -> contact ids."""
    targets = route(alert, rule, info)
    known = {c['id']: c for c in contacts()}
    sent_to = []
    now = time.time()
    with _lock:
        for cid, pol in targets:
            c = known.get(cid)
            if not c or cid in sent_to or (state == 'resolved' and not c.get('send_resolved', True)):
                continue
            q = _queue.setdefault(cid, {'due': now + float(pol.get('group_wait', 30) or 0), 'batch': [], 'link': link})
            q['batch'] = [x for x in q['batch'] if x[1]['id'] != alert['id']] + [(state, alert)]
            sent_to.append(cid)
    if sent_to:
        _start()
        _wake.set()
    return sent_to


def flush(force=False):
    """Sends every batch that is due (all when force). Returns [(contact_id, n, error)]."""
    now = time.time()
    with _lock:
        due = {cid: q for cid, q in _queue.items() if force or q['due'] <= now}
        for cid in due:
            _queue.pop(cid, None)
    known = {c['id']: c for c in contacts()}
    out = []
    for cid, q in due.items():
        c = known.get(cid)
        if not c:
            continue
        error = None
        try:
            deliver(c, q['batch'], q.get('link', ''))
        except NotifyError as exc:
            error = exc.message
        except Exception as exc:  # noqa: BLE001 - a broken sender must not stop the others
            error = f'{type(exc).__name__}: {exc}'
        if error:
            logger.warning('Alert notification to "%s" failed: %s', c['name'], error)
        _mark(cid, error)
        if _on_sent:
            try:
                _on_sent([a['id'] for _, a in q['batch']], cid, error)
            except Exception:  # noqa: BLE001
                logger.exception('Recording a sent notification failed')
        out.append((cid, len(q['batch']), error))
    return out


def _loop():
    while True:
        _wake.wait(timeout=5)
        _wake.clear()
        try:
            with _lock:
                nxt = min((q['due'] for q in _queue.values()), default=None)
            if nxt is not None and nxt > time.time():
                time.sleep(min(5, max(0.2, nxt - time.time())))
            flush()
        except Exception:  # noqa: BLE001 - the dispatcher keeps running
            logger.exception('Alert dispatcher')


def _start():
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, name='alert-dispatch', daemon=True)
            _thread.start()
