"""
Session plumbing for the webui's login system: a persistent Flask secret
key (so sessions survive a server restart instead of silently logging
everyone out), and the two decorators every route in app.py is gated
behind — @login_required (any signed-in user) and @requires(permission)
(see rbac.py). Actual routes (/login, /logout, /api/auth/status,
/api/setup) live in app.py, matching how every other route in this
project lives there too; this module only holds the reusable plumbing.
"""
import functools
import logging
import os

from flask import g, jsonify, session

from . import accounts, config, rbac, users  # noqa: E402

logger = logging.getLogger(__name__)

_SECRET_KEY_FILE = 'flask_secret.key'


def ensure_secret_key(app):
    """Generates a random secret key on first run and persists it at
    webui/.runtime/flask_secret.key (0600) so every subsequent server
    start reuses the same one — without this, every restart would
    silently invalidate every logged-in session's cookie."""
    runtime_dir = config.runtime_dir()
    os.makedirs(runtime_dir, exist_ok=True)
    key_path = os.path.join(runtime_dir, _SECRET_KEY_FILE)
    if os.path.exists(key_path):
        with open(key_path, 'rb') as f:
            app.secret_key = f.read()
        return
    key = os.urandom(32)
    tmp_path = key_path + '.tmp'
    with open(tmp_path, 'wb') as f:
        f.write(key)
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, key_path)
    app.secret_key = key
    logger.info('Generated a new persistent Flask secret key at %s', key_path)


def current_user():
    """{'username', 'access': rbac.Access, 'needs': [...]} while signed in, else None.
    The session must exist on the server (see accounts.py: idle and maximum time, signed out elsewhere) and the
    account must exist and be enabled. What a person may do is read on every request, so a change applies at once.
    needs: steps the person must finish before using the portal - 'password' (a new password) and 'mfa' (set up
    two-factor sign-in, when the policy requires it)."""
    username = session.get('username')
    if not username:
        return None
    cached = getattr(g, '_fleetwarden_user', None)
    if cached and cached['username'] == username:
        return cached
    if not accounts.session_check(session.get('sid'), username):
        session.clear()
        return None
    entry = users.get(username)
    if not entry or entry.get('disabled'):
        session.clear()
        return None
    needs = []
    if entry.get('must_change_password') or accounts.password_expired(entry):
        needs.append('password')
    if accounts.mfa_required_for(username) and not (entry.get('mfa') or {}).get('enabled'):
        needs.append('mfa')
    user = {'username': username, 'access': rbac.Access(rbac.grants_of(entry)), 'needs': needs}
    g._fleetwarden_user = user
    return user


def _unfinished(user):
    what = {'password': 'choose a new password', 'mfa': 'set up two-factor sign-in'}
    return jsonify({'error': 'Finish signing in first: ' + ' and '.join(what[n] for n in user['needs']) + '.', 'needs': user['needs']}), 403


def signed_in(view):
    """Any signed-in person, also one who still has to finish signing in (their own account pages)."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return jsonify({'error': 'login required'}), 401
        return view(*args, **kwargs)
    return wrapped


def access():
    user = current_user()
    return user['access'] if user else rbac.Access([])


def denied(perm, server_name=None):
    label = next((p['label'] for p in rbac.PERMISSIONS if p['id'] == perm), perm)
    where = f' on "{server_name}"' if server_name else ' on all servers'
    return jsonify({'error': f'You do not have permission to do this: "{label}"{where}. Ask a user administrator.',
                    'permission': perm, 'server': server_name}), 403


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return jsonify({'error': 'login required'}), 401
        if user['needs']:
            return _unfinished(user)
        return view(*args, **kwargs)
    return wrapped


def requires(perm, anywhere=False):
    """The permission on all servers, or (anywhere=True) on at least one server; the view then checks
    each server it touches. perm may be a tuple: any one of them."""
    perms = (perm,) if isinstance(perm, str) else tuple(perm)
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return jsonify({'error': 'login required'}), 401
            if user['needs']:
                return _unfinished(user)
            have = user['access'].anywhere() if anywhere else None
            ok = any((p in have) if anywhere else user['access'].can(p) for p in perms)
            if not ok:
                return denied(perms[0])
            return view(*args, **kwargs)
        return wrapped
    return deco


def admin_required(view):
    """Kept for routes outside the server API: the portal's own settings and logs."""
    return requires('settings.manage')(view)
