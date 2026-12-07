"""
Per-person portal accounts and what each may do (their grants, see rbac.py).
Stored at <runtime>/users.json. Records from earlier versions carry a single
'role' ('admin' or 'readonly'); rbac.grants_of upgrades them when read.

Same load/save convention as host_health.py / pending_state.py: a
module-level lock guarding every read-modify-write, atomic .tmp + rename
on save, and a missing/corrupt file is treated as empty rather than
crashing the app. Passwords are never stored in plain text — only a
werkzeug password hash (PBKDF2, salted, same mechanism Flask itself
ships with, so this needed no new dependency).
"""
import json
import logging
import os
import re
import threading
import time

from werkzeug.security import generate_password_hash, check_password_hash

from . import config, rbac  # noqa: E402

logger = logging.getLogger(__name__)

_lock = threading.Lock()
VALID_ROLES = ('admin', 'readonly')


def _path():
    runtime_dir = config.runtime_dir()
    os.makedirs(runtime_dir, exist_ok=True)
    return os.path.join(runtime_dir, 'users.json')


def _load():
    path = _path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        logger.warning('Could not read users.json, treating as empty', exc_info=True)
        return {}


def _save(data):
    path = _path()
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, path)


def any_users_exist():
    with _lock:
        return len(_load()) > 0


def list_users():
    """Returns [{username, role, created_at}, ...] — never includes a
    password hash, this is what the Users page renders."""
    with _lock:
        data = _load()
    return [public(u, v) for u, v in sorted(data.items())]


def public(username, v):
    """What the Users page sees of one account (never a hash or a secret)."""
    return {'username': username, 'grants': rbac.grants_of(v), 'created_at': v.get('created_at'), 'email': v.get('email', ''),
            'full_name': v.get('full_name', ''), 'disabled': bool(v.get('disabled')), 'mfa': bool((v.get('mfa') or {}).get('enabled')),
            'locked_until': v.get('locked_until') if (v.get('locked_until') or 0) > time.time() else None,
            'last_login_at': v.get('last_login_at'), 'password_changed_at': v.get('password_changed_at'),
            'must_change_password': bool(v.get('must_change_password'))}


def get(username):
    """The stored record of one account (a copy), or None."""
    with _lock:
        entry = _load().get((username or '').strip())
    return json.loads(json.dumps(entry)) if entry else None


LOOKS_LIKE_EMAIL = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+')


def address(username):
    """Where emails for this account go: its email, else its username when that is an email address."""
    entry = get(username) or {}
    if entry.get('email'):
        return entry['email']
    return username if LOOKS_LIKE_EMAIL.fullmatch(username or '') else ''


def fill_missing_emails():
    """Accounts made before a username that is an email address counted as the email: fill it in (once, at start)."""
    with _lock:
        data = _load()
        taken = {(v.get('email') or '').lower() for v in data.values()}
        changed = []
        for name, v in data.items():
            if not v.get('email') and LOOKS_LIKE_EMAIL.fullmatch(name) and name.lower() not in taken:
                v['email'] = name
                taken.add(name.lower())
                changed.append(name)
        if changed:
            _save(data)
    return changed


def find(login):
    """The username for a username or an email address (emails ignore case), or None."""
    login = (login or '').strip()
    if not login:
        return None
    with _lock:
        data = _load()
    if login in data:
        return login
    low = login.lower()
    hits = [u for u, v in data.items() if (v.get('email') or '').lower() == low]
    return hits[0] if len(hits) == 1 else None


def update(username, fn):
    """Changes one record under the lock: fn(entry) edits it in place. Returns the new record (a copy)."""
    with _lock:
        data = _load()
        if username not in data:
            raise ValueError(f"user '{username}' not found")
        fn(data[username])
        _save(data)
        return json.loads(json.dumps(data[username]))


def email_taken(email, but=None):
    low = (email or '').strip().lower()
    if not low:
        return False
    with _lock:
        data = _load()
    return any((v.get('email') or '').lower() == low and u != but for u, v in data.items())


def grants(username):
    """The user's grants, or None when the user does not exist (any more)."""
    with _lock:
        entry = _load().get(username or '')
    return rbac.grants_of(entry) if entry else None


def role_users(role_id):
    """Usernames holding this role on any scope."""
    with _lock:
        data = _load()
    return [u for u, v in data.items() if any(g['role'] == role_id for g in rbac.grants_of(v))]


def user_managers(data=None):
    """Users who can manage users on all servers (there must always be one)."""
    if data is None:
        with _lock:
            data = _load()
    return [u for u, v in data.items() if rbac.Access(rbac.grants_of(v)).can('users.manage')]


def create_user(username, password, role=None, grants=None, email='', full_name='', must_change_password=False):
    username = (username or '').strip()
    if not username:
        raise ValueError('username is required')
    if any(c.isspace() for c in username):
        raise ValueError('username cannot contain whitespace')
    if not password:
        raise ValueError('password is required')
    if grants is None:
        if role not in VALID_ROLES:
            raise ValueError(f'role must be one of {VALID_ROLES}')
        grants = [{'role': rbac.LEGACY[role], 'scope': {'type': 'all'}}]
    grants = rbac.normalize_grants(grants)
    if not (email or '').strip() and LOOKS_LIKE_EMAIL.fullmatch(username):
        email = username                      # signing in with an email address: that is where its emails go
    with _lock:
        data = _load()
        if username in data:
            raise ValueError(f"user '{username}' already exists")
        if email and any((v.get('email') or '').lower() == email.strip().lower() for v in data.values()):
            raise ValueError('Another account already uses this email address.')
        data[username] = {
            'password_hash': generate_password_hash(password),
            'grants': grants,
            'created_at': time.time(),
            'password_changed_at': time.time(),
            'email': (email or '').strip(),
            'full_name': (full_name or '').strip(),
        }
        if must_change_password:
            data[username]['must_change_password'] = True
        _save(data)
    logger.info('Created user %r with grants %r', username, grants)


def delete_user(username):
    with _lock:
        data = _load()
        if username not in data:
            raise ValueError(f"user '{username}' not found")
        rest = {k: v for k, v in data.items() if k != username}
        if username in user_managers(data) and not user_managers(rest):
            raise ValueError('This is the last user who can manage users. Give someone else that permission first.')
        del data[username]
        _save(data)
    logger.info('Deleted user %r', username)


def rename_user(old_username, new_username):
    new_username = (new_username or '').strip()
    if not new_username:
        raise ValueError('new username is required')
    if any(c.isspace() for c in new_username):
        raise ValueError('username cannot contain whitespace')
    with _lock:
        data = _load()
        if old_username not in data:
            raise ValueError(f"user '{old_username}' not found")
        if new_username == old_username:
            return
        if new_username in data:
            raise ValueError(f"user '{new_username}' already exists")
        data[new_username] = data.pop(old_username)
        _save(data)
    logger.info('Renamed user %r -> %r', old_username, new_username)


def set_password(username, new_password):
    if not new_password:
        raise ValueError('password is required')
    with _lock:
        data = _load()
        if username not in data:
            raise ValueError(f"user '{username}' not found")
        entry = data[username]
        entry['password_history'] = ([entry['password_hash']] + entry.get('password_history', []))[:10]
        entry['password_hash'] = generate_password_hash(new_password)
        entry['password_changed_at'] = time.time()
        entry.pop('must_change_password', None)
        entry.pop('locked_until', None)
        entry['failed_logins'] = 0
        _save(data)
    logger.info('Password changed for user %r', username)


def set_role(username, new_role):
    """Old API: one role on all servers."""
    if new_role not in VALID_ROLES:
        raise ValueError(f'role must be one of {VALID_ROLES}')
    set_grants(username, [{'role': rbac.LEGACY[new_role], 'scope': {'type': 'all'}}])


def set_grants(username, new_grants):
    new_grants = rbac.normalize_grants(new_grants)
    with _lock:
        data = _load()
        if username not in data:
            raise ValueError(f"user '{username}' not found")
        before = user_managers(data)
        data[username]['grants'] = new_grants
        data[username].pop('role', None)
        if before and not user_managers(data):
            raise ValueError('This would leave nobody who can manage users. Keep "Manage users and roles" on all servers for at least one user.')
        _save(data)
    logger.info('Grants changed for user %r -> %r', username, new_grants)


def verify_login(username, password):
    """Returns True on success, or None on bad username/password
    — deliberately doesn't distinguish "no such user" from "wrong password"
    in what it returns, so a login form can't be used to enumerate accounts."""
    with _lock:
        data = _load()
    entry = data.get((username or '').strip())
    if not entry:
        check_password_hash(_DUMMY, password or '')         # same time as a real check: no account probing by timing
        return None
    if not check_password_hash(entry['password_hash'], password or ''):
        return None
    return True


def password_matches(username, password):
    entry = get(username)
    return bool(entry) and check_password_hash(entry['password_hash'], password or '')


def used_before(username, password, last=5):
    """True when the password is the current one or one of the `last` ones before it."""
    entry = get(username)
    if not entry:
        return False
    return any(check_password_hash(x, password or '') for x in [entry['password_hash']] + entry.get('password_history', [])[:max(0, last)])


_DUMMY = generate_password_hash('not-a-real-password')
