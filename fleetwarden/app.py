"""
The portal's web application: HTTP API, authentication gates, and the wiring
between pages and the engine/operation layers.

Structure
- `bp` is a Flask Blueprint holding every route; `create_app()` builds an
  application around it. Nothing runs at import time (no logging set-up, no
  files written), so tests can build as many isolated apps as they need.
- Every route is gated with @auth.login_required or @auth.requires(permission).
  A route with neither is a security bug.
- Nothing here knows a database engine by name: the engine of a host comes from
  its inventory variable `db_engine` (or the default-engine setting) and is
  looked up in the engine profiles.

Run:  python -m fleetwarden      (see fleetwarden/__main__.py)
"""
import logging
import os
import re
import time
from datetime import timedelta

from flask import Blueprint, Flask, current_app, g, jsonify, request, send_from_directory, session
from werkzeug.exceptions import HTTPException

from . import __version__, account_api, accounts, api_v1, auth, config, engines, rbac, secrets_vault, users
from .audit_log import append_entry as audit, query_entries as query_audit_entries
from .logging_setup import (
    get_retention_days, list_log_files, log_path, resolve_log_file, set_retention_days, setup_logging,
)

bp = Blueprint('portal', __name__)
logger = logging.getLogger('fleetwarden.app')

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')

# Credentials are read from the encrypted store only at the moment an operation needs them, and
# `finally`. A hard kill skips that, leaving a secret on disk - so every start sweeps leftovers.
# Safe at start-up: no job can be running yet.


def create_app():
    config.ensure_init()
    users.fill_missing_emails()
    setup_logging()

    app = Flask(__name__, static_folder=STATIC_DIR, static_url_path='')
    auth.ensure_secret_key(app)
    # The cookie only names a session; the session itself lives on the server (accounts.py), which ends it after the
    # idle time and the maximum length of the sign-in policy. The cookie may live as long as the longest policy allows.
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=accounts.LIMITS['max_session_hours'][1])
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_NAME'] = 'fleetwarden_session'
    app.config['SESSION_COOKIE_SECURE'] = os.environ.get('FLEETWARDEN_SECURE_COOKIES', '').lower() in ('1', 'true', 'yes')
    app.register_blueprint(bp)
    app.register_blueprint(account_api.bp)
    app.register_blueprint(api_v1.bp)
    app.before_request(_log_request_start)
    app.after_request(_log_request_end)
    app.register_error_handler(Exception, _log_unhandled_exception)
    return app


def _log_request_start():
    g._start_time = time.monotonic()
    # Never log request bodies: /login, /api/setup and the secret endpoints carry passwords.
    logger.debug('--> %s %s', request.method, request.path)


_build = {'at': 0.0, 'id': ''}


def build_id():
    """Changes whenever the portal's screens change (an upgrade, or a file edited in place). An open browser
    tab compares it with the one it started with, so it can reload instead of running old screens."""
    now = time.monotonic()
    if now - _build['at'] > 3 or not _build['id']:
        newest = 0.0
        for folder, _dirs, files in os.walk(STATIC_DIR):
            for name in files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(folder, name)))
                except OSError:
                    pass
        _build.update(at=now, id=f'{__version__}-{int(newest)}')
    return _build['id']


def _log_request_end(response):
    if request.path.startswith('/api/'):
        response.headers['X-Portal-Build'] = build_id()
    elapsed_ms = (time.monotonic() - g.get('_start_time', time.monotonic())) * 1000
    logger.info('%s %s -> %s (%.1fms)', request.method, request.path, response.status_code, elapsed_ms)
    return response


def _log_unhandled_exception(e):
    # HTTPException covers normal, well-formed responses (404, 405 ...): pass them through.
    if isinstance(e, HTTPException):
        return e
    logger.exception('Unhandled exception on %s %s', request.method, request.path)
    return jsonify({'error': f'Internal error: {e}'}), 500


def error(message, status=400):
    logger.warning('%s %s -> %s: %s', request.method, request.path, status, message)
    return jsonify({'error': message}), status


@bp.get('/')
def index():
    return send_from_directory(current_app.static_folder, 'index.html')


@bp.get('/api/debug/log')
@auth.requires('settings.manage')
def get_debug_log():
    # Serves one log file (today's live webui.log by default, or an older
    # dated one via ?file=webui.log.YYYY-MM-DD from list_log_files) so it's
    # viewable without terminal access — every request, every subprocess
    # command this app has run, and every exception's full traceback lands
    # here. Logs rotate at midnight and are pruned per the retention
    # setting below, so "today" is never the only thing available for long.
    lines_wanted = request.args.get('lines', default=500, type=int)
    lines_wanted = max(1, min(lines_wanted, 5000))
    requested_file = request.args.get('file')
    path = resolve_log_file(requested_file)
    if path is None:
        if requested_file and requested_file != 'webui.log':
            return error('log file not found', 404)
        return jsonify({'path': log_path(), 'lines': []})
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        all_lines = f.readlines()
    tail = [l.rstrip('\n') for l in all_lines[-lines_wanted:]]
    return jsonify({'path': path, 'lines': tail, 'total_lines_in_file': len(all_lines)})


@bp.get('/api/debug/log-files')
@auth.requires('settings.manage')
def get_debug_log_files():
    return jsonify({'files': list_log_files()})


@bp.get('/api/debug/retention')
@auth.requires('settings.manage')
def get_debug_retention():
    return jsonify({'retention_days': get_retention_days()})


@bp.put('/api/debug/retention')
@auth.admin_required
def put_debug_retention():
    data = request.get_json(force=True) or {}
    days = data.get('days')
    try:
        days = int(days)
    except (TypeError, ValueError):
        return error('days must be an integer')
    if days < 1:
        return error('days must be at least 1')
    saved = set_retention_days(days)
    return jsonify({'retention_days': saved})


@bp.get('/api/audit')
@auth.requires('activity.read')
def get_audit_log():
    # Kept indefinitely (no retention/purge here, unlike the debug log) —
    # an audit trail is meant to be a durable record, not noise to be
    # cleaned up.
    host = request.args.get('host') or None
    entry_type = request.args.get('type') or None
    limit = request.args.get('limit', default=200, type=int)
    limit = max(1, min(limit, 1000))
    offset = max(0, request.args.get('offset', default=0, type=int))
    result = query_audit_entries(host=host, entry_type=entry_type, limit=limit, offset=offset)
    return jsonify(result)


# ---------------------------------------------------------------- auth

def _people():
    counts = accounts.active_counts()
    return {'users': [{**u, 'sessions': counts.get(u['username'], 0)} for u in users.list_users()], 'roles': rbac.list_roles(),
            'permissions': rbac.PERMISSIONS, 'password_rules': accounts.password_rules()}


def _password_problem(password, username, email='', full_name=''):
    problems = accounts.check_password(password, username, email, full_name)
    return ' '.join(problems) if problems else None


def _note(kind, target, **extra):
    audit({'user': session.get('username'), 'type': kind, 'hosts': [], 'status': 'success', 'target': target, **extra})


@bp.get('/api/users')
@auth.requires('users.manage')
def list_users_route():
    return jsonify(_people())


@bp.post('/api/users')
@auth.requires('users.manage')
def create_user_route():
    data = request.get_json(force=True) or {}
    bad = _password_problem(data.get('password') or '', (data.get('username') or '').strip(), data.get('email') or '', data.get('full_name') or '')
    if bad:
        return error(bad)
    try:
        # a password an administrator chose is temporary: the person picks their own at the first sign-in
        users.create_user(data.get('username'), data.get('password'), role=data.get('role'), grants=data.get('grants'),
                          email=data.get('email') or '', full_name=data.get('full_name') or '', must_change_password=data.get('temporary', True))
    except ValueError as e:
        return error(str(e))
    logger.info('User %r created by %r', data.get('username'), session.get('username'))
    _note('user_created', data.get('username'), grants=data.get('grants'))
    return jsonify(_people())


@bp.post('/api/roles')
@auth.requires('users.manage')
def create_role_route():
    data = request.get_json(force=True) or {}
    try:
        rbac.save_role(None, data.get('name'), data.get('description'), data.get('permissions'))
    except ValueError as e:
        return error(str(e))
    _note('role_created', data.get('name'), permissions=data.get('permissions'))
    return jsonify(_people())


@bp.put('/api/roles/<role_id>')
@auth.requires('users.manage')
def update_role_route(role_id):
    data = request.get_json(force=True) or {}
    try:
        rbac.save_role(role_id, data.get('name'), data.get('description'), data.get('permissions'))
    except ValueError as e:
        return error(str(e))
    _note('role_updated', data.get('name'), permissions=data.get('permissions'))
    return jsonify(_people())


@bp.delete('/api/roles/<role_id>')
@auth.requires('users.manage')
def delete_role_route(role_id):
    try:
        rbac.delete_role(role_id, users.role_users(role_id))
    except ValueError as e:
        return error(str(e))
    _note('role_deleted', role_id)
    return jsonify(_people())


@bp.put('/api/users/<username>')
@auth.requires('users.manage')
def update_user_route(username):
    data = request.get_json(force=True) or {}
    is_self = session.get('username') == username
    try:
        new_username = (data.get('new_username') or '').strip()
        if new_username and new_username != username:
            users.rename_user(username, new_username)
            accounts.sessions_rename(username, new_username)
            username = new_username
            if is_self:
                # Renaming the account you're logged in as must not log you
                # out — the session cookie already proves who you are, it
                # just needs to keep pointing at the new key in users.json.
                session['username'] = new_username
        if data.get('grants') is not None:
            users.set_grants(username, data['grants'])
        elif data.get('role'):
            users.set_role(username, data['role'])
        if 'email' in data or 'full_name' in data:
            email = (data.get('email') or '').strip()
            if email and users.email_taken(email, but=username):
                raise ValueError('Another account uses this email address.')
            users.update(username, lambda e: e.update({k: (data.get(k) or '').strip() for k in ('email', 'full_name') if k in data}))
        if data.get('password'):
            entry = users.get(username) or {}
            bad = _password_problem(data['password'], username, entry.get('email', ''), entry.get('full_name', ''))
            if bad:
                raise ValueError(bad)
            users.set_password(username, data['password'])
            if not is_self and data.get('temporary', True):
                users.update(username, lambda e: e.__setitem__('must_change_password', True))
            accounts.sessions_end(username, keep_token=session.get('sid') if is_self else None)
    except ValueError as e:
        return error(str(e), 400)
    _note('user_updated', username, changes=sorted(k for k in data if k != 'password') + (['password'] if data.get('password') else []))
    return jsonify({**_people(), 'username': username})


@bp.delete('/api/users/<username>')
@auth.requires('users.manage')
def delete_user_route(username):
    # An admin locking themselves out by deleting their own only account
    # while still logged in as it is a foot-gun worth blocking outright,
    # rather than a "you probably meant this" confirm dialog.
    current = auth.current_user()
    if current and current['username'] == username:
        return error('cannot delete your own account while logged in as it', 400)
    try:
        users.delete_user(username)
    except ValueError as e:
        return error(str(e), 400)
    accounts.sessions_end(username)
    logger.info('User %r deleted by %r', username, session.get('username'))
    _note('user_deleted', username)
    return jsonify(_people())


@bp.get('/api/vault/status')
@auth.login_required
def vault_status():
    return jsonify({'set': secrets_vault.is_set(), 'root_set': secrets_vault.is_root_set()})


@bp.post('/api/vault/set')
@auth.admin_required
def vault_set():
    data = request.get_json(force=True) or {}
    postgres_password = data.get('service_password') or data.get('postgres_password') or ''
    root_password = data.get('root_password') or ''
    if not postgres_password and not root_password:
        return error('postgres_password or root_password is required')
    try:
        if postgres_password:
            secrets_vault.set_password(postgres_password)
            logger.info('Postgres password set by %r', session.get('username'))
        if root_password:
            secrets_vault.set_root_password(root_password)
            logger.info('Root password set by %r', session.get('username'))
    except ValueError as e:
        return error(str(e))
    return jsonify({'set': secrets_vault.is_set(), 'root_set': secrets_vault.is_root_set()})


@bp.get('/healthz')
def healthz():
    # Unauthenticated liveness probe for load balancers and container health checks.
    # Deliberately reveals nothing but "the process is up".
    return jsonify({'status': 'ok'})


# The Help section: the user guides in docs/, the same files as in the repository. Public (the sign-in screens link to
# the recovery guide); only these names are served, so no other file can be asked for.
HELP_PAGES = ('getting-started', 'installation', 'configuration', 'users-and-roles', 'sign-in-and-recovery', 'email',
              'command-line', 'security')


def _help_dir():
    for d in (os.path.join(config.PACKAGE_DIR, 'docs'), os.path.join(os.path.dirname(config.PACKAGE_DIR), 'docs')):
        if os.path.isdir(d):
            return d
    return None


def _help_page(slug):
    d = _help_dir()
    path = os.path.join(d, slug + '.md') if d and slug in HELP_PAGES else None
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as f:
        text = f.read()
    m = re.match(r'#\s+(.+)', text)
    return {'slug': slug, 'title': m.group(1).strip() if m else slug.replace('-', ' ').capitalize(), 'markdown': text}


@bp.get('/api/help')
def help_index():
    pages = [p for p in (_help_page(s) for s in HELP_PAGES) if p]
    return jsonify({'pages': [{'slug': p['slug'], 'title': p['title']} for p in pages]})


@bp.get('/api/help/<slug>')
def help_page(slug):
    page = _help_page(slug)
    if not page:
        return error('This help page is not part of this installation.', 404)
    return jsonify(page)


@bp.get('/api/system')
@auth.login_required
def system_info():
    settings = config.get_settings()
    return jsonify({
        'product_name': settings['product_name'],
        'version': __version__,
        'platform': config.platform_name(),
        'inventory_group': settings['inventory_group'],
    })


@bp.get('/api/engines')
@auth.login_required
def list_engines():
    result = {'engines': [engines.public_view(p) for p in engines.all_profiles().values()]}
    current = auth.current_user()
    if current and current['access'].can_any(('settings.manage', 'servers.add')):
        result['load_errors'] = engines.load_errors()
    return jsonify(result)


@bp.get('/api/settings')
@auth.login_required
def get_settings_route():
    return jsonify({'settings': config.get_settings()})


@bp.put('/api/settings')
@auth.admin_required
def update_settings_route():
    data = request.get_json(force=True) or {}
    try:
        saved = config.update_settings(data.get('settings') or {})
    except ValueError as e:
        return error(str(e))
    logger.info('Settings changed by %r: %s', session.get('username'), sorted((data.get('settings') or {}).keys()))
    return jsonify({'settings': saved})


_DOCS_MAX_BYTES = 2 * 1024 * 1024
_DOCS_SECTION_INDEX = 'README.md'


def _docs_resolve(rel):
    """Maps a client-supplied relative doc path to a real .md file strictly
    inside docs/ — anything else (absolute paths, .., symlink escapes,
    non-markdown files) resolves to None."""
    rel = (rel or '').replace('\\', '/').strip().lstrip('/')
    if not rel or '\x00' in rel or not rel.lower().endswith('.md'):
        return None
    root = os.path.realpath(config.docs_dir())
    full = os.path.realpath(os.path.join(root, *rel.split('/')))
    try:
        if os.path.commonpath([root, full]) != root:
            return None
    except ValueError:
        return None
    return full if os.path.isfile(full) else None


def _docs_read(full):
    with open(full, 'r', encoding='utf-8', errors='replace') as f:
        return f.read(_DOCS_MAX_BYTES)


def _docs_title(full, fallback):
    try:
        with open(full, 'r', encoding='utf-8', errors='replace') as f:
            for _ in range(40):
                line = f.readline()
                if not line:
                    break
                if line.startswith('# '):
                    return line[2:].strip()
    except OSError:
        pass
    return fallback


def _docs_pretty(name):
    base = re.sub(r'^\d+[-_.]\s*', '', os.path.splitext(name)[0])
    return base.replace('-', ' ').replace('_', ' ').strip().capitalize() or name


def _docs_tree(abs_dir, rel_dir=''):
    nodes = []
    try:
        names = sorted(os.listdir(abs_dir))
    except OSError:
        return nodes
    for name in names:
        if name.startswith(('.', '_')):
            continue
        full = os.path.join(abs_dir, name)
        rel = f'{rel_dir}/{name}' if rel_dir else name
        if os.path.isdir(full):
            index = os.path.join(full, _DOCS_SECTION_INDEX)
            has_index = os.path.isfile(index)
            nodes.append({
                'type': 'dir', 'name': name,
                'title': _docs_title(index, _docs_pretty(name)) if has_index else _docs_pretty(name),
                'path': f'{rel}/{_DOCS_SECTION_INDEX}' if has_index else None,
                'children': _docs_tree(full, rel),
            })
        elif name.lower().endswith('.md') and name != _DOCS_SECTION_INDEX:
            nodes.append({'type': 'page', 'name': name, 'title': _docs_title(full, _docs_pretty(name)), 'path': rel})
    # Loose pages in a folder list before its sub-folders; numeric prefixes give the order.
    nodes.sort(key=lambda n: (n['type'] == 'dir', n['name']))
    return nodes


@bp.get('/api/docs/tree')
@auth.login_required
def docs_tree():
    home = os.path.join(config.docs_dir(), _DOCS_SECTION_INDEX)
    return jsonify({
        'home': _DOCS_SECTION_INDEX if os.path.isfile(home) else None,
        'tree': _docs_tree(config.docs_dir()),
    })


@bp.get('/api/docs/page')
@auth.login_required
def docs_page():
    full = _docs_resolve(request.args.get('path'))
    if full is None:
        return error('document not found', 404)
    content = _docs_read(full)
    rel = os.path.relpath(full, os.path.realpath(config.docs_dir())).replace('\\', '/')
    return jsonify({
        'path': rel,
        'title': _docs_title(full, _docs_pretty(os.path.basename(full))),
        'content': content,
        'modified': os.path.getmtime(full),
    })


@bp.get('/api/docs/search')
@auth.login_required
def docs_search():
    q = (request.args.get('q') or '').strip().lower()
    if len(q) < 2:
        return jsonify({'results': []})
    root = os.path.realpath(config.docs_dir())
    results = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(('.', '_')))
        for fname in sorted(filenames):
            if not fname.lower().endswith('.md') or fname.startswith(('.', '_')):
                continue
            full = os.path.join(dirpath, fname)
            try:
                text = _docs_read(full)
            except OSError:
                continue
            count = text.lower().count(q)
            title = _docs_title(full, _docs_pretty(fname))
            title_hit = q in title.lower()
            if count == 0 and not title_hit:
                continue
            snippet = ''
            for line in text.splitlines():
                if q in line.lower():
                    snippet = line.strip()
                    idx = snippet.lower().find(q)
                    start = max(0, idx - 70)
                    snippet = ('…' if start else '') + snippet[start:start + 170]
                    break
            results.append({
                'path': os.path.relpath(full, root).replace('\\', '/'),
                'title': title, 'snippet': snippet, 'count': count, 'title_hit': title_hit,
            })
    results.sort(key=lambda r: (not r['title_hit'], -r['count'], r['path']))
    return jsonify({'results': results[:40]})
