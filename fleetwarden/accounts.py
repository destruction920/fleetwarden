"""
Account security, as organisations audit it (SOC 2 / ISO 27001 style controls):

- the sign-in policy: password rules, lockout, session limits, two-factor requirement, sign-up mode, the
  organisation's name and the address people reach the portal at (for links in emails)
- the one-time setup code: until the first account exists, whoever is not on the portal's own machine must
  give the code the portal printed when it started (so nobody on the network claims a new installation first)
- one-time links (invitation, password reset): random tokens, stored only as SHA-256, single use, expiring
- requests for access (when the policy allows them), approved by a user administrator
- two-factor sign-in: TOTP (RFC 6238, any authenticator app), secrets encrypted with the master key, ten
  one-time recovery codes stored as hashes
- server-side sessions: each sign-in is a record (time, address, browser) that ends after the idle time, the
  maximum length, a password change, "sign out everywhere", or when the account is disabled
- throttling of failed sign-ins per address, on top of the per-account lockout

Files under <runtime>: auth_policy.json, auth_tokens.json, access_requests.json, sessions.db, setup_code.txt.
"""
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import sqlite3
import struct
import threading
import time
import uuid
from urllib.parse import quote

from werkzeug.security import check_password_hash, generate_password_hash

from . import config, credstore, rbac, users

logger = logging.getLogger(__name__)
_lock = threading.Lock()

DEFAULT_POLICY = {
    'org_name': '',
    'public_url': '',              # e.g. https://dbportal.example.com - used in emailed links; empty: the address in use
    'min_length': 12,
    'require_classes': 3,          # of: lower case, upper case, digits, symbols
    'block_common': True,
    'history': 5,                  # a new password may not be one of the last N
    'max_age_days': 0,             # 0: passwords do not expire (NIST 800-63B); some audits ask for 90
    'lockout_attempts': 5,
    'lockout_minutes': 15,
    'idle_minutes': 30,
    'max_session_hours': 12,
    'mfa': 'off',                  # off | admins | everyone
    'signup': 'invite',            # invite (admins invite) | request (people may also ask; an admin approves)
    'invite_days': 7,
    'reset_minutes': 60,
}
LIMITS = {'min_length': (8, 128), 'require_classes': (1, 4), 'history': (0, 10), 'max_age_days': (0, 730), 'lockout_attempts': (3, 50),
          'lockout_minutes': (1, 1440), 'idle_minutes': (5, 1440), 'max_session_hours': (1, 720), 'invite_days': (1, 30), 'reset_minutes': (10, 1440)}

# the most used passwords (and the obvious ones for this product); a fuller list is not needed with a 12-character minimum
COMMON = set('''
password password1 password12 password123 password1234 passw0rd p@ssw0rd p@ssword 123456 1234567 12345678 123456789 1234567890
12345678910 qwerty qwerty123 qwertyuiop qwerty12345 1q2w3e4r 1q2w3e4r5t 1qaz2wsx 1qaz2wsx3edc zaq12wsx abc123 abcd1234 abcdef123
111111 000000 123123 654321 666666 777777 888888 987654321 iloveyou letmein welcome welcome1 welcome123 admin admin123 admin1234
administrator root toor changeme changeme123 default secret secret123 master monkey dragon football baseball sunshine princess
shadow superman batman trustno1 starwars whatever freedom hello123 login123 test test123 test1234 guest guest123 summer2024
winter2024 spring2024 autumn2024 summer2025 winter2025 summer2026 winter2026 company123 database database123 postgres postgres123
mysql mysql123 mariadb oracle oracle123 dbadmin dbadmin123 fleetwarden fleetwarden123 portal portal123 letmein123 qazwsxedc asdfghjkl
zxcvbnm asdf1234 password!  password1! welcome1! correcthorsebatterystaple
'''.split())


# ------------------------------------------------------------------ files
def _path(name):
    d = config.runtime_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def _read(name, default):
    try:
        with open(_path(name), 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(name, data):
    p = _path(name)
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(p + '.tmp', p)


# ------------------------------------------------------------------ policy
def policy():
    return {**DEFAULT_POLICY, **_read('auth_policy.json', {})}


def save_policy(body):
    cur = policy()
    b = body or {}
    for k, (lo, hi) in LIMITS.items():
        if k in b:
            try:
                v = int(b[k])
            except (TypeError, ValueError):
                raise ValueError(f'{k.replace("_", " ")} is a whole number.') from None
            if not lo <= v <= hi:
                raise ValueError(f'{k.replace("_", " ").capitalize()} is between {lo} and {hi}.')
            cur[k] = v
    if 'block_common' in b:
        cur['block_common'] = bool(b['block_common'])
    if 'mfa' in b:
        if b['mfa'] not in ('off', 'admins', 'everyone'):
            raise ValueError('Two-factor sign-in is off, admins or everyone.')
        cur['mfa'] = b['mfa']
    if 'signup' in b:
        if b['signup'] not in ('invite', 'request'):
            raise ValueError('New accounts come by invitation, or by invitation and requests.')
        cur['signup'] = b['signup']
    if 'org_name' in b:
        cur['org_name'] = str(b['org_name'] or '').strip()[:80]
    if 'public_url' in b:
        url = str(b['public_url'] or '').strip().rstrip('/')
        if url and not (url.startswith('https://') or url.startswith('http://')):
            raise ValueError('The portal address starts with https:// (or http://).')
        cur['public_url'] = url[:200]
    with _lock:
        _write('auth_policy.json', {k: cur[k] for k in DEFAULT_POLICY})
    return cur


def password_rules(p=None):
    p = p or policy()
    out = [f'At least {p["min_length"]} characters']
    if p['require_classes'] > 1:
        out.append(f'{p["require_classes"]} of: lower case, upper case, digits, symbols')
    if p['block_common']:
        out.append('Not a common password, and not your name or email')
    if p['history']:
        out.append(f'Not one of your last {p["history"]} passwords')
    return out


def check_password(password, username='', email='', full_name='', p=None):
    """The problems with a new password ([] = fine)."""
    p = p or policy()
    pw = password or ''
    problems = []
    if len(pw) < p['min_length']:
        problems.append(f'Use at least {p["min_length"]} characters.')
    if len(pw) > 128:
        problems.append('Use at most 128 characters.')
    classes = sum([any(c.islower() for c in pw), any(c.isupper() for c in pw), any(c.isdigit() for c in pw), any(not c.isalnum() for c in pw)])
    if classes < p['require_classes']:
        problems.append(f'Mix at least {p["require_classes"]} of: lower case, upper case, digits, symbols.')
    if p['block_common']:
        low = pw.lower()
        if low in COMMON or low.rstrip('!0123456789') in COMMON or len(set(low)) <= 3:
            problems.append('This password is too common or too simple.')
        for part in [username, (email or '').split('@')[0], *(full_name or '').split()]:
            if part and len(part) >= 3 and part.lower() in low:
                problems.append('Do not use your name, username or email in the password.')
                break
    return problems


def password_expired(entry, p=None):
    p = p or policy()
    days = p['max_age_days']
    return bool(days and entry and (entry.get('password_changed_at') or entry.get('created_at') or 0) < time.time() - days * 86400)


# ------------------------------------------------------------------ setup code (first run)
def setup_code():
    """The code that unlocks the first-run setup from another machine (made when needed, kept until setup is done)."""
    if users.any_users_exist():
        return None
    with _lock:
        try:
            with open(_path('setup_code.txt'), 'r', encoding='utf-8') as f:
                code = f.read().strip()
            if code:
                return code
        except OSError:
            pass
        code = '-'.join(secrets.token_hex(2).upper() for _ in range(3))
        with open(_path('setup_code.txt'), 'w', encoding='utf-8') as f:
            f.write(code + '\n')
        try:
            os.chmod(_path('setup_code.txt'), 0o600)
        except OSError:
            pass
    return code


def setup_code_ok(given):
    code = setup_code()
    return bool(code) and hmac.compare_digest(code.replace('-', '').upper(), (given or '').replace('-', '').replace(' ', '').upper())


def setup_done():
    try:
        os.remove(_path('setup_code.txt'))
    except OSError:
        pass


# ------------------------------------------------------------------ one-time links
def _h(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _tokens():
    now = time.time()
    return [t for t in _read('auth_tokens.json', []) if t['expires'] > now - 7 * 86400]   # expired ones shown a week, then dropped


def make_token(kind, minutes, **fields):
    """-> (token, record). kind: invite | reset. The token itself is never stored."""
    token = secrets.token_urlsafe(32)
    rec = {'id': uuid.uuid4().hex[:12], 'hash': _h(token), 'kind': kind, 'created_at': time.time(), 'expires': time.time() + minutes * 60, **fields}
    with _lock:
        items = _tokens()
        if kind == 'reset':                     # a new reset link replaces the older ones of that account
            items = [t for t in items if not (t['kind'] == 'reset' and t.get('username') == fields.get('username'))]
        if kind == 'invite' and fields.get('email'):
            items = [t for t in items if not (t['kind'] == 'invite' and (t.get('email') or '').lower() == fields['email'].lower() and not t.get('used_at'))]
        _write('auth_tokens.json', items + [rec])
    return token, rec


def token_record(token, kind=None):
    """The valid (unused, not expired) record for a token, or None."""
    if not token:
        return None
    hh = _h(token)
    for t in _tokens():
        if hmac.compare_digest(t['hash'], hh) and (kind is None or t['kind'] == kind) and not t.get('used_at') and t['expires'] > time.time():
            return t
    return None


def use_token(rec_id, by=None):
    with _lock:
        items = _tokens()
        for t in items:
            if t['id'] == rec_id:
                t['used_at'] = time.time()
                t['used_by'] = by
        _write('auth_tokens.json', items)


def invites():
    out = []
    for t in _tokens():
        if t['kind'] != 'invite':
            continue
        state = 'accepted' if t.get('used_at') else 'revoked' if t.get('revoked') else 'expired' if t['expires'] < time.time() else 'open'
        out.append({k: t.get(k) for k in ('id', 'email', 'full_name', 'grants', 'created_by', 'created_at', 'expires', 'used_at', 'used_by')} | {'state': state})
    return sorted(out, key=lambda x: -x['created_at'])


def revoke_invite(invite_id):
    with _lock:
        items = _tokens()
        hit = [t for t in items if t['id'] == invite_id and t['kind'] == 'invite']
        if not hit:
            raise ValueError('No such invitation.')
        for t in hit:
            t['expires'] = time.time()
            t['revoked'] = True
        _write('auth_tokens.json', items)


# ------------------------------------------------------------------ access requests
def requests_list():
    return sorted(_read('access_requests.json', []), key=lambda r: -r['created_at'])


def add_request(email, full_name, reason, ip):
    email = (email or '').strip()
    if '@' not in email or len(email) > 200:
        raise ValueError('Enter your email address.')
    full_name = (full_name or '').strip()[:100]
    if not full_name:
        raise ValueError('Enter your name.')
    with _lock:
        items = _read('access_requests.json', [])
        if sum(1 for r in items if r['state'] == 'open') >= 200:
            raise ValueError('Too many requests are waiting. Ask an administrator directly.')
        if any(r['email'].lower() == email.lower() and r['state'] == 'open' for r in items):
            return                               # asked already: the same answer, nothing new
        items.append({'id': uuid.uuid4().hex[:12], 'email': email, 'full_name': full_name, 'reason': (reason or '').strip()[:500],
                      'ip': ip, 'created_at': time.time(), 'state': 'open'})
        _write('access_requests.json', items)


def close_request(req_id, state, by):
    with _lock:
        items = _read('access_requests.json', [])
        r = next((x for x in items if x['id'] == req_id), None)
        if not r or r['state'] != 'open':
            raise ValueError('No such open request.')
        r.update(state=state, closed_by=by, closed_at=time.time())
        _write('access_requests.json', items)
        return dict(r)


# ------------------------------------------------------------------ lockout and throttling
_fails = {}          # address -> [times of failed sign-ins]


def throttled(ip):
    now = time.time()
    with _lock:
        recent = [t for t in _fails.get(ip, []) if t > now - 600]
        _fails[ip] = recent
    return len(recent) >= 30


def note_failure(ip, username):
    """A failed sign-in: counts for the address and (if the account exists) towards locking it. -> locked_until or None."""
    with _lock:
        _fails.setdefault(ip, []).append(time.time())
    if not username or not users.get(username):
        return None
    p = policy()
    out = {}

    def bump(e):
        e['failed_logins'] = int(e.get('failed_logins') or 0) + 1
        if e['failed_logins'] >= p['lockout_attempts']:
            e['locked_until'] = time.time() + p['lockout_minutes'] * 60
            e['failed_logins'] = 0
            out['until'] = e['locked_until']
    users.update(username, bump)
    return out.get('until')


def locked_until(entry):
    t = (entry or {}).get('locked_until') or 0
    return t if t > time.time() else None


def note_success(username, ip):
    def ok(e):
        e['failed_logins'] = 0
        e.pop('locked_until', None)
        e['last_login_at'] = time.time()
        e['last_login_ip'] = ip
    users.update(username, ok)


def unlock(username):
    def un(e):
        e['failed_logins'] = 0
        e.pop('locked_until', None)
    users.update(username, un)


# ------------------------------------------------------------------ two-factor (TOTP, RFC 6238)
def _totp(secret_b32, at=None, step=30, digits=6):
    key = base64.b32decode(secret_b32 + '=' * (-len(secret_b32) % 8))
    counter = int((at or time.time()) // step)
    mac = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return str((struct.unpack('>I', mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def totp_ok(secret_b32, code, at=None):
    code = (code or '').replace(' ', '')
    if not code.isdigit() or len(code) != 6:
        return None
    now = at or time.time()
    for drift in (0, -1, 1):                   # a clock up to 30 s off still works
        if hmac.compare_digest(_totp(secret_b32, now + drift * 30), code):
            return int((now + drift * 30) // 30)
    return None


def mfa_begin(username):
    """A new secret for enrolment (kept sealed until it is confirmed with a code). -> {secret, uri, qr_svg}"""
    secret = base64.b32encode(secrets.token_bytes(20)).decode('ascii').rstrip('=')
    sealed = credstore.get_store().seal(secret)
    users.update(username, lambda e: e.__setitem__('mfa_pending', sealed))
    issuer = (policy()['org_name'] or 'FleetWarden')
    uri = f'otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30'
    return {'secret': ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)), 'uri': uri, 'qr_svg': _qr(uri)}


def _qr(text):
    try:
        import segno
    except ImportError:          # the key can still be typed in by hand
        return None
    buf = io.BytesIO()
    segno.make(text, error='m').save(buf, kind='svg', scale=5, border=2, dark='#111', light='#fff', xmldecl=False, svgns=True)
    return buf.getvalue().decode('utf-8')


def _codes():
    return ['-'.join(secrets.token_hex(3)[i:i + 3] for i in (0, 3)).upper() for _ in range(10)]


def mfa_confirm(username, code):
    """Turns two-factor on when the code matches the pending secret. -> the recovery codes (shown once)."""
    e = users.get(username) or {}
    if not e.get('mfa_pending'):
        raise ValueError('Start again: no two-factor set-up is in progress.')
    secret = credstore.get_store().unseal(e['mfa_pending'])
    step = totp_ok(secret, code)
    if step is None:
        raise ValueError('That code does not match. Check the time on your phone and enter the newest code.')
    codes = _codes()

    def on(x):
        x['mfa'] = {'enabled': True, 'secret': x.pop('mfa_pending'), 'enabled_at': time.time(), 'last_step': step,
                    'recovery': [generate_password_hash(c) for c in codes]}
    users.update(username, on)
    return codes


def mfa_check(username, code):
    """A six-digit code from the app, or a recovery code (used up). -> 'totp' | 'recovery' | None"""
    e = users.get(username) or {}
    m = e.get('mfa') or {}
    if not m.get('enabled'):
        return None
    code = (code or '').strip().upper()
    if code.replace(' ', '').isdigit():
        step = totp_ok(credstore.get_store().unseal(m['secret']), code)
        if step is None or step <= int(m.get('last_step') or 0):          # each code works once
            return None
        users.update(username, lambda x: x['mfa'].__setitem__('last_step', step))
        return 'totp'
    norm = code.replace(' ', '')
    for i, hsh in enumerate(m.get('recovery') or []):
        if check_password_hash(hsh, norm if '-' in norm else f'{norm[:3]}-{norm[3:]}'):
            users.update(username, lambda x, i=i: x['mfa']['recovery'].pop(i))
            return 'recovery'
    return None


def mfa_new_codes(username):
    codes = _codes()
    users.update(username, lambda x: x['mfa'].__setitem__('recovery', [generate_password_hash(c) for c in codes]))
    return codes


def mfa_off(username):
    def off(x):
        x.pop('mfa', None)
        x.pop('mfa_pending', None)
    users.update(username, off)


def mfa_required_for(username, p=None):
    p = p or policy()
    if p['mfa'] == 'everyone':
        return True
    if p['mfa'] == 'admins':
        g = users.grants(username) or []
        acc = rbac.Access(g)
        return acc.can_any(rbac.STRONG)
    return False


def recovery_left(entry):
    return len(((entry or {}).get('mfa') or {}).get('recovery') or [])


# ------------------------------------------------------------------ sessions
_ready = set()
_touch = {}


def _db():
    path = _path('sessions.db')
    db = sqlite3.connect(path, timeout=15)
    if path not in _ready:
        with _lock:
            db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, username TEXT, created REAL, last_seen REAL, ip TEXT, agent TEXT, method TEXT)')
            db.commit()
            _ready.add(path)
    db.row_factory = sqlite3.Row
    return db


def session_start(username, ip, agent, method='password'):
    """-> the session token for the browser's cookie (stored here only as a hash)."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    db = _db()
    try:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)', (_h(token), username, now, now, ip, (agent or '')[:300], method))
        db.commit()
    finally:
        db.close()
    return token


def session_check(token, username):
    """True while the session exists and is within the idle and maximum times (the idle clock is moved on)."""
    if not token:
        return False
    hh = _h(token)
    p = policy()
    now = time.time()
    db = _db()
    try:
        row = db.execute('SELECT * FROM sessions WHERE id = ?', (hh,)).fetchone()
        if not row or row['username'] != username:
            return False
        if row['last_seen'] < now - p['idle_minutes'] * 60 or row['created'] < now - p['max_session_hours'] * 3600:
            db.execute('DELETE FROM sessions WHERE id = ?', (hh,))
            db.commit()
            return False
        if now - _touch.get(hh, 0) > 20:                    # not a write on every request
            _touch[hh] = now
            db.execute('UPDATE sessions SET last_seen = ? WHERE id = ?', (now, hh))
            db.commit()
        return True
    finally:
        db.close()


def session_end(token):
    if token:
        db = _db()
        try:
            db.execute('DELETE FROM sessions WHERE id = ?', (_h(token),))
            db.commit()
        finally:
            db.close()


def sessions_of(username, current_token=None):
    p = policy()
    now = time.time()
    cur = _h(current_token) if current_token else None
    db = _db()
    try:
        rows = [dict(r) for r in db.execute('SELECT * FROM sessions WHERE username = ? ORDER BY last_seen DESC', (username,))]
    finally:
        db.close()
    live = [r for r in rows if r['last_seen'] >= now - p['idle_minutes'] * 60 and r['created'] >= now - p['max_session_hours'] * 3600]
    return [{'id': r['id'][:16], 'created': r['created'], 'last_seen': r['last_seen'], 'ip': r['ip'], 'agent': r['agent'], 'method': r['method'],
             'current': r['id'] == cur} for r in live]


def sessions_end(username, keep_token=None, only_id=None):
    """Ends sessions of one person: all, all but the current one, or one (by the id the list shows). -> how many."""
    keep = _h(keep_token) if keep_token else None
    db = _db()
    try:
        rows = [r['id'] for r in db.execute('SELECT id FROM sessions WHERE username = ?', (username,))]
        gone = [i for i in rows if i != keep and (only_id is None or i.startswith(only_id))]
        db.executemany('DELETE FROM sessions WHERE id = ?', [(i,) for i in gone])
        db.commit()
        return len(gone)
    finally:
        db.close()


def sessions_rename(old, new):
    db = _db()
    try:
        db.execute('UPDATE sessions SET username = ? WHERE username = ?', (new, old))
        db.commit()
    finally:
        db.close()


def active_counts():
    p = policy()
    now = time.time()
    db = _db()
    try:
        rows = db.execute('SELECT username, COUNT(*) FROM sessions WHERE last_seen >= ? AND created >= ? GROUP BY username',
                          (now - p['idle_minutes'] * 60, now - p['max_session_hours'] * 3600)).fetchall()
    finally:
        db.close()
    return {r[0]: r[1] for r in rows}


# ------------------------------------------------------------------ password recovery key
# A key the person keeps (printed, in a password manager) that sets a new password without email or an administrator.
# Shown once; only its hash is kept. Using it replaces it with a new one.
_KEY_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'          # no 0/O, 1/I: easy to read and type


def _key_norm(key):
    return ''.join(c for c in str(key or '').upper() if c.isalnum())


def recovery_key_new(username):
    """A new recovery key for this account (the previous one stops working). -> the key, to show once."""
    raw = ''.join(secrets.choice(_KEY_ALPHABET) for _ in range(20))     # 100 bits
    key = '-'.join(raw[i:i + 5] for i in range(0, 20, 5))
    users.update(username, lambda e: e.__setitem__('recovery_key', {'hash': generate_password_hash(_key_norm(key)), 'created_at': time.time()}))
    return key


def recovery_key_ok(username, key):
    rk = ((users.get(username) or {}).get('recovery_key') or {})
    return bool(rk.get('hash')) and bool(_key_norm(key)) and check_password_hash(rk['hash'], _key_norm(key))


def recovery_key_made(entry):
    """When this account's recovery key was made, or None when it has none."""
    return ((entry or {}).get('recovery_key') or {}).get('created_at')
