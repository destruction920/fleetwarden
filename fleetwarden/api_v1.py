"""
Resource API (v1).

Servers are first-class resources: a server has an engine, a version, an address,
a typed set of settings (see catalog.py) and a health state. The browser never sees
inventory variable names; this module is the only place that translates between the
resource model and the inventory file.

Conventions
  * every route needs a signed-in user, and the permission it is about (rbac.py) on the server it touches;
    a server the user may not see answers 404 as if it did not exist
  * errors are {"error": message, "field": name-or-null}, with a precise HTTP status
  * PATCH replaces only what the body mentions
"""
import functools
import json
import os
import logging
import re
import threading
import time

from flask import Blueprint, Response, has_request_context, jsonify, request, session

from . import alerts, board_views, notify, tuning, dbload, diagnose, server_groups, pgrepo, queryinsight, serverlogs, troubleshoot, auth, backups, catalog, upgrades, config, logparse, connection_test_runner, credstore, diagnosis, engines, filebrowse, hostsecrets, jobs, metrics, metrics_collector, metrics_store, ops, snapshots, sqlrunner, query_examples, secrets_vault, sqlguard, transport
from .audit_log import append_entry as audit, query_entries as audit_query
from .host_health import forget as forget_health, get_health, record_check, record_health, set_intent
from .fleet_store import FleetStore
from .jobs import get_current_job, get_job
from .pending_state import clear_pending_for_hosts, get_pending, reconcile as reconcile_pending, set_pending, forget as forget_pending

logger = logging.getLogger(__name__)
bp = Blueprint('api_v1', __name__, url_prefix='/api/v1')
_write_lock = threading.Lock()   # the inventory is a file: serialise read-modify-write


def _fail(message, status=400, field=None, diagnosis_=None):
    body = {'error': message, 'field': field}
    if diagnosis_:
        body['diagnosis'] = diagnosis_
    return jsonify(body), status


def _diag_context(server):
    s = {**server['inherited'], **server['settings']}
    return {'address': server['address'] or server['name'], 'port': s.get('ssh_port'), 'user': s.get('ssh_user'), 'jump': s.get('ssh_jump')}


def _group_name():
    return config.get_settings()['inventory_group']


def _load():
    return FleetStore.load(config.inventory_path())


def _engine_view(engine_id):
    try:
        profile = engines.get(engine_id)
    except engines.ProfileError:
        return {'id': engine_id, 'name': engine_id or 'Not set', 'known': False}
    return {'id': profile['id'], 'name': profile['name'], 'known': True, 'family': profile['family'], 'os_user': profile['client']['os_user'],
            'default_port': profile['default_port'], 'features': dict(profile['features'])}


def _server_view(host, group_vars, health, pending, cred_names=None):
    cred_names = cred_names or {}
    v = host['vars']
    engine_id = v.get('engine') or ''
    settings, custom = {}, {}
    for var, value in v.items():
        spec = catalog.BY_KEY.get(var)
        if spec:
            shown = cred_names.get(value, '') if spec['type'] == 'credential' else value
            if shown:
                settings[spec['key']] = shown
        elif var not in catalog.CORE_VARS:
            custom[var] = value
    inherited = {}
    for var, value in group_vars.items():
        spec = catalog.BY_KEY.get(var)
        if spec and spec['key'] not in settings and 'fleet' in spec['scope']:
            shown = cred_names.get(value, '') if spec['type'] == 'credential' else value
            if shown:
                inherited[spec['key']] = shown
    method = v.get('connection') if v.get('connection') in catalog.METHOD_BY_VALUE else 'ssh'
    record = health.get(host['name']) or {}
    if not host['enabled']:
        status = 'disabled'
    else:
        status = record.get('status') if record.get('status') in ('ready', 'stopped', 'db_down', 'unreachable') else 'unknown'
    engine = _engine_view(engine_id)
    conflict = _conflict_text(engine, v.get('version'), record, status)
    if conflict:
        status = 'conflict'
    return {
        'name': host['name'], 'enabled': host['enabled'], 'engine': engine, 'conflict': conflict,
        'version': v.get('version') or (record.get('detected') or {}).get('version') or '', 'address': v.get('address') or '', 'connection': method,
        'capabilities': dict(engine.get('features') or {}),
        'settings': settings, 'inherited': inherited, 'custom': custom,
        'status': status, 'checked_at': record.get('checked_at'), 'updates': _updates_summary(host['name']),
        'checking': metrics_collector.checking(host['name']),
        'health': {'database': record.get('database') or 'unknown', 'detail': record.get('detail'), 'diagnosis': record.get('diagnosis'),
                   'needs': record.get('needs'), 'intent': record.get('intent')},
        'detected': record.get('detected') or {},
        'service_account': settings.get('service_account') or inherited.get('service_account') or engine.get('os_user') or '',
        'pending': pending.get(host['name']),
    }


def _vars_diff(old, new):
    """What changed in a server's saved settings, for the activity log: [{'field', 'old', 'new'}]. Passwords, keys
    and saved logins are named but never shown."""
    out = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a == b or (not a and not b):
            continue
        spec = catalog.BY_KEY.get(key)
        label = spec['label'] if spec else key.replace('_', ' ')
        secret = (spec and spec['type'] in ('credential', 'secret', 'password')) or re.search(r'pass|secret|credential|token|key', key)
        out.append({'field': label, **({'secret': True} if secret else {'old': '' if a is None else str(a), 'new': '' if b is None else str(b)})})
    return out[:30]


def _conflict_text(engine, saved_version, record, status):
    """What does not add up about this entry, or None. While it is set the entry shows "Conflict" and nothing that
    changes the server runs (start, stop, settings, upgrades, backups) until it is resolved and a check is clean:
    - another cluster answers on the entry's port (its own cluster, by its data folder, is not running);
    - the entry is saved as one version, but the database it reaches runs another."""
    detail = record.get('detail') or ''
    if status == 'db_down' and 'is answered by another cluster' in detail:
        return detail
    found = (record.get('detected') or {}).get('version') or ''
    if status == 'ready' and saved_version and found:
        family = engine.get('family') or engine.get('id')
        if upgrades._major(family, str(saved_version)) != upgrades._major(family, str(found)):
            return (f'This entry is saved as {engine.get("name")} {saved_version}, but the database it reaches runs {found}: '
                    'it was upgraded or restored outside the portal, or this machine has more than one cluster.')
    return None


def _conflict_block(server):
    """Changes are not made while the entry is in conflict (see _conflict_text). -> error response or None."""
    if server and server.get('conflict'):
        return _fail('Nothing is changed while this entry is in conflict: ' + server['conflict'] +
                     ' Resolve it on the Overview page, then check the server again.', 409)
    return None


def _credential_names():
    try:
        return {c['id']: c['name'] for c in credstore.get_store().list()}
    except credstore.StoreCorrupt:
        return {}


def _credential_id(spec, name):
    """The id to store for a credential chosen by name; checks it exists and is the right kind."""
    c = credstore.get_store().find(str(name).strip())
    if c is None:
        raise catalog.ValidationError(spec['key'], f'No credential named "{name}". Create it under Credentials first.')
    if c['kind'] != spec['kind']:
        raise catalog.ValidationError(spec['key'], f'"{c["name"]}" is a {credstore.KINDS[c["kind"]]["label"].lower()}, but a {credstore.KINDS[spec["kind"]]["label"].lower()} is needed here.')
    return c['id']


VALID_ACTIONS = {'start', 'stop', 'restart', 'reload'}


def _needs_secret(server, ctx, which):
    """None, or the 423 body naming the password the user has to provide.
    Only `su` over a network login needs a typed password; containers and sudo do not."""
    if server['connection'] not in ('ssh', 'ssh_password') or ctx.method != 'su':
        return None
    if which == 'root':
        return None if ctx.root_password() else _needs('root', 'Enter the Linux password of the "root" account on this server.', server['name'], 'root')
    return None if ctx.service_password() else _needs('service', f'Enter the Linux password of the "{ctx.service_user}" account on this server.', server['name'], ctx.service_user)


def _on_server(server, fn):
    """Opens the server's transport, runs fn(t, ctx), always closes. Raises transport.TransportError / ops.OpError."""
    with transport.open_for_server(server) as t:
        return fn(t, ops.Context(server))


def _error_response(server, exc, status=502, fallback='The operation failed.'):
    text = getattr(exc, 'text', None) or str(exc) or fallback
    d = diagnosis.diagnose(text, server['connection'], _diag_context(server))
    return _fail(text, status, diagnosis_=d)


def _all_servers():
    data = _load().to_dict()
    group = data['groups'].get(_group_name(), {'hosts': [], 'group_vars': {}})
    health, pending = get_health(), get_pending()
    names = _credential_names()
    views = [_server_view(h, group.get('group_vars') or {}, health, pending, names) for h in group['hosts']]
    user = auth.current_user() if has_request_context() else None
    if user:                                     # what this person may do on each server, for the page
        for v in views:
            v['access'] = sorted(user['access'].on(v))
    return views


def _visible_servers():
    """The servers the signed-in user may see."""
    return [s for s in _all_servers() if 'view' in (s.get('access') or [])]


def _may(perm, server):
    return perm in (server.get('access') or [])


def on_server(perm):
    """Route guard for /servers/<name>/...: the user must see the server (else 404) and hold `perm` on it (else 403)."""
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if auth.current_user() is None:
                return jsonify({'error': 'login required'}), 401
            name = kwargs.get('name')
            server = _find(name)
            if server is None or not _may('view', server):
                return _fail(f'Server "{name}" does not exist.', 404)
            if not _may(perm, server):
                return auth.denied(perm, name)
            return view(*args, **kwargs)
        return wrapped
    return deco


def _find(name):
    for s in _all_servers():
        if s['name'] == name:
            return s
    return None


def _auto_login_name(server_name):
    return f'{server_name} login'


def _save_inline_login(body, server_name, existing_vars=None):
    """A server may be given its SSH username and password directly (`login: {username, password}`) instead of
    naming a saved login. The portal keeps it in the credential store under "<server> login" and points the
    server at it. Returns the id of a credential that was newly created (so a failed request can undo it)."""
    login = body.get('login')
    if not isinstance(login, dict) or (body.get('connection') or '') != 'ssh_password':
        return None
    username, password = str(login.get('username') or '').strip(), str(login.get('password') or '')
    store = credstore.get_store()
    try:
        current = store.find((existing_vars or {}).get(hostsecrets.SSH_CREDENTIAL)) if (existing_vars or {}).get(hostsecrets.SSH_CREDENTIAL) else None
        own = current is not None and hostsecrets.credential_usage().get(current['id'], []) == [server_name] \
            and current['name'].lower().startswith(_auto_login_name(server_name).lower())
        if own:                       # this server's own login: change it in place (an empty password keeps the old one)
            store.update(current['id'], username=username, password=password or None)
            name, created = current['name'], None
        else:
            name, n = _auto_login_name(server_name), 1
            while store.find(name) is not None:
                n += 1
                name = f'{_auto_login_name(server_name)} {n}'
            created = store.create(name, 'ssh_password', username, password, user=session.get('username'))['id']
    except credstore.CredentialError as exc:
        raise catalog.ValidationError('login_' + exc.field, exc.message)
    body['settings'] = {**(body.get('settings') or {}), 'ssh_credential': name}
    return created


def _save_key_passphrase(body, server_name, existing_vars=None):
    """`key_passphrase: "..."` stores the private key's passphrase for this server, like a typed login.
    An empty string removes it. Returns the id of a newly created credential (so a failed request can undo it)."""
    if 'key_passphrase' not in body or (body.get('connection') or (existing_vars or {}).get('connection') or 'ssh') != 'ssh':
        return None
    value = body.get('key_passphrase')
    store = credstore.get_store()
    label = f'{server_name} key passphrase'
    current_id = (existing_vars or {}).get(hostsecrets.KEY_PASSPHRASE)
    current = store.find(current_id) if current_id else None
    own = current is not None and current['name'].lower().startswith(label.lower()) and hostsecrets.credential_usage().get(current['id'], []) == [server_name]
    settings = dict(body.get('settings') or {})
    if not value:
        settings.pop('ssh_key_passphrase', None)
        body['settings'] = settings
        return None
    try:
        if own:
            store.update(current['id'], password=str(value))
            name, created = current['name'], None
        else:
            name, n = label, 1
            while store.find(name) is not None:
                n += 1
                name = f'{label} {n}'
            created = store.create(name, 'privilege_password', '', str(value), user=session.get('username'))['id']
    except credstore.CredentialError as exc:
        raise catalog.ValidationError('key_passphrase', exc.message)
    settings['ssh_key_passphrase'] = name
    body['settings'] = settings
    return created


_TYPED_PASSWORDS = {'account': (hostsecrets.SERVICE_CREDENTIAL, 'account password'), 'root': (hostsecrets.PRIVILEGE_CREDENTIAL, 'root password')}


def _save_passwords(body, server_name, existing_vars=None):
    """`passwords: {account, root}` stores the passwords the server's permission method needs, encrypted, for this
    server only. A missing or empty value keeps what is saved. Returns the ids of newly created credentials."""
    typed = body.get('passwords')
    if not isinstance(typed, dict):
        return []
    store, created = credstore.get_store(), []
    settings = dict(body.get('settings') if isinstance(body.get('settings'), dict) else {})
    keep_settings = 'settings' in body
    for which, (setting, suffix) in _TYPED_PASSWORDS.items():
        value = typed.get(which)
        if not value:
            continue
        label = f'{server_name} {suffix}'
        current_id = (existing_vars or {}).get(setting)
        current = store.find(current_id) if current_id else None
        own = current is not None and current['name'].lower().startswith(label.lower()) and hostsecrets.credential_usage().get(current['id'], []) == [server_name]
        try:
            if own:
                store.update(current['id'], password=str(value))
                name = current['name']
            else:
                name, n = label, 1
                while store.find(name) is not None:
                    n += 1
                    name = f'{label} {n}'
                created.append(store.create(name, 'privilege_password', '', str(value), user=session.get('username'))['id'])
        except credstore.CredentialError as exc:
            for cid in created:
                store.delete(cid)
            raise catalog.ValidationError(f'{which}_password', exc.message)
        settings[catalog.BY_KEY[setting]['key']] = name
    if not keep_settings and existing_vars is not None:
        # only passwords were sent: keep every other setting as it is
        names = _credential_names()
        for key, value in existing_vars.items():
            spec = catalog.BY_KEY.get(key)
            if spec and key not in settings:
                settings[key] = names.get(value, '') if spec['type'] == 'credential' else value
        settings = {k: v for k, v in settings.items() if v}
    body['settings'] = settings
    return created


_DB_LOGINS = {'admin': (hostsecrets.DB_CREDENTIAL, 'database login', 'db'), 'reader': (hostsecrets.READER_CREDENTIAL, 'SQL reader login', 'reader')}


def _save_db_logins(body, server_name, existing_vars=None):
    """`db_logins: {admin: {username, password}, reader: {username, password}}`: the database user and password
    the portal signs in with (and the optional read-only SQL reader user), typed in the form and stored encrypted
    for this server only. Without a password, this server's own saved login keeps its password (the user name
    can still change). Returns the ids of newly created credentials."""
    typed = body.get('db_logins')
    if not isinstance(typed, dict):
        return []
    store, created = credstore.get_store(), []
    if 'settings' not in body and existing_vars is not None:   # only the logins were sent: keep every other setting
        names = _credential_names()
        body['settings'] = {k: (names.get(v, '') if catalog.BY_KEY[k]['type'] == 'credential' else v)
                            for k, v in existing_vars.items() if k in catalog.BY_KEY and v}
    settings = body.setdefault('settings', {})
    for which, (var, suffix, field) in _DB_LOGINS.items():
        entry = typed.get(which)
        if not isinstance(entry, dict):
            continue
        username, password = str(entry.get('username') or '').strip(), str(entry.get('password') or '')
        if not username:
            raise catalog.ValidationError(f'{field}_user', 'Enter the database user.')
        label = f'{server_name} {suffix}'
        current_id = (existing_vars or {}).get(var)
        current = store.find(current_id) if current_id else None
        own = current is not None and current['name'].lower().startswith(label.lower()) and hostsecrets.credential_usage().get(current['id'], []) == [server_name]
        try:
            if own:
                store.update(current['id'], username=username, password=password or None)
                name = current['name']
            elif not password:
                raise catalog.ValidationError(f'{field}_password', 'Enter the password of this database user.')
            else:
                name, n = label, 1
                while store.find(name) is not None:
                    n += 1
                    name = f'{label} {n}'
                created.append(store.create(name, 'database_login', username, password, user=session.get('username'))['id'])
        except credstore.CredentialError as exc:
            for cid in created:
                store.delete(cid)
            raise catalog.ValidationError(f'{field}_user', exc.message)
        except catalog.ValidationError:
            for cid in created:
                store.delete(cid)
            raise
        settings[catalog.BY_KEY[var]['key']] = name
    return created


def _drop_login(credential_id):
    if credential_id:
        credstore.get_store().delete(credential_id)


def _vars_from_body(body, existing_vars=None):
    """Builds the inventory variables of a server from an API body. Raises
    catalog.ValidationError. Anything the body does not mention is kept."""
    out = dict(existing_vars or {})

    def put(var, value):
        if value in (None, ''):
            out.pop(var, None)
        else:
            out[var] = value

    if 'engine' in body or existing_vars is None:
        eid = (body.get('engine') or '').strip()
        if not eid:
            raise catalog.ValidationError('engine', 'Choose the database engine of this server.')
        if eid not in engines.engine_ids():
            raise catalog.ValidationError('engine', f'Unknown engine "{eid}".')
        put('engine', eid)
    if 'version' in body:
        version = (body['version'] or '').strip()
        if version and not catalog.VERSION_RE.match(version):
            raise catalog.ValidationError('version', 'Version looks like 16 or 8.0.36 (digits, dots and dashes).')
        put('version', version)
    if 'address' in body:
        address = (body['address'] or '').strip()
        if address and not catalog.ADDRESS_RE.match(address):
            raise catalog.ValidationError('address', 'Enter a host name or an IP address, without spaces.')
        put('address', address)
    if 'connection' in body:
        out['connection'] = catalog.validate_method(body['connection'] or 'ssh')
    if 'settings' in body:
        wanted = body['settings'] or {}
        if not isinstance(wanted, dict):
            raise catalog.ValidationError('settings', 'settings must be an object.')
        for var in [v for v in out if v in catalog.BY_KEY]:
            del out[var]
        for key, value in wanted.items():
            spec = catalog.BY_KEY.get(key)
            if spec and 'server' not in spec['scope']:
                raise catalog.ValidationError(key, f'{spec["label"]} can only be set for the whole fleet.')
            text = catalog.validate_setting(key, value)
            out[key] = _credential_id(spec, text) if spec['type'] == 'credential' else text
    if 'settings' in body and out.get('ssh_jump_key'):
        jump = out.get('ssh_jump', '')
        if not jump:
            raise catalog.ValidationError('ssh_jump_key', 'Set a jump host first, or remove the jump host key.')
        if ',' in jump:
            raise catalog.ValidationError('ssh_jump_key', 'A jump host key works with a single jump host, not a chain.')
    if ('connection' in body or 'settings' in body) and body.get('connection') == 'ssh_password' and not out.get(hostsecrets.SSH_CREDENTIAL):
        raise catalog.ValidationError('ssh_credential', 'Choose a saved login, or click New to create one.')
    if 'custom' in body:
        wanted = body['custom'] or {}
        if not isinstance(wanted, dict):
            raise catalog.ValidationError('custom', 'custom must be an object.')
        for var in [v for v in out if v not in catalog.BY_KEY and v not in catalog.CORE_VARS]:
            del out[var]
        for key, value in wanted.items():
            if not catalog.CUSTOM_KEY_RE.match(key) or key in catalog.BY_KEY or key in catalog.CORE_VARS:
                raise catalog.ValidationError('custom', f'"{key}" is not a valid custom setting name.')
            if not catalog.CUSTOM_VALUE_RE.match(str(value)):
                raise catalog.ValidationError('custom', f'The value of "{key}" must be one word without spaces.')
            out[key] = str(value)
    return out


# ------------------------------------------------------------ file browser
@bp.get('/files')
@auth.requires(('servers.add', 'servers.edit', 'credentials.manage'), anywhere=True)
def browse_files():
    """Folders and files on the machine that runs the portal (names only), for the Browse button."""
    try:
        return jsonify(filebrowse.browse(request.args.get('path')))
    except filebrowse.BrowseError as exc:
        return _fail(str(exc), 422, 'path')


@bp.post('/files/folder')
@auth.requires(('servers.add', 'servers.edit', 'credentials.manage'), anywhere=True)
def make_folder():
    body = request.get_json(silent=True) or {}
    try:
        return jsonify({'path': filebrowse.make_folder(body.get('parent'), body.get('name'))}), 201
    except filebrowse.BrowseError as exc:
        return _fail(str(exc), 422, 'name')


# ------------------------------------------------------------------ catalog
@bp.get('/catalog')
@auth.login_required
def get_catalog():
    return jsonify({
        'engines': [{**engines.public_view(p), 'query_examples': query_examples.for_family(p['family'])} for p in engines.all_profiles().values()],
        'settings': catalog.public_catalog(), 'connection': catalog.public_methods(),
    })


# ------------------------------------------------------------------ servers
@bp.get('/servers')
@auth.login_required
def list_servers():
    return jsonify({'servers': _visible_servers(), 'group': _group_name()})


@bp.get('/servers/<name>')
@on_server('view')
def get_server(name):
    server = _find(name)
    return jsonify({'server': server}) if server else _fail(f'Server "{name}" does not exist.', 404)


@bp.post('/servers')
@auth.requires('servers.add')
def create_server():
    body = request.get_json(silent=True) or {}
    name = (body.get('name') or '').strip()
    if not catalog.NAME_RE.match(name):
        return _fail('Use 1-63 letters, digits, dots, dashes or underscores, starting with a letter or digit.', 422, 'name')
    if _find(name) is not None:
        return _fail(f'A server named "{name}" already exists.', 409, 'name')
    made = None
    try:
        made = _save_inline_login(body, name)
        made_pass = _save_key_passphrase(body, name)
        made_pw = _save_passwords(body, name)
        made_db = _save_db_logins(body, name)
        host_vars = _vars_from_body(body)
    except catalog.ValidationError as exc:
        for cid in [made, locals().get('made_pass'), *(locals().get('made_pw') or []), *(locals().get('made_db') or [])]:
            _drop_login(cid)
        return _fail(exc.message, 422, exc.field)
    with _write_lock:
        inv = _load()
        try:
            inv.add_host(_group_name(), name, host_vars, enabled=bool(body.get('enabled', True)))
        except ValueError:
            _drop_login(made)
            return _fail(f'A server named "{name}" already exists.', 409, 'name')
        inv.save()
    audit({'user': session.get('username'), 'type': 'server_created', 'hosts': [name], 'status': 'success'})
    logger.info('Server %r created by %r', name, session.get('username'))
    # a new server under a name used before: nothing learned about the old one may be used for it
    metrics_collector.forget(name)
    forget_health(name)
    snapshots.forget(name)
    if metrics_collector.background_allowed():
        metrics_collector.check_soon(name, _find)          # the first check runs now, not when someone opens the page
    return jsonify({'server': _find(name)}), 201


@bp.patch('/servers/<name>')
@on_server('servers.edit')
def update_server(name):
    body = request.get_json(silent=True) or {}
    with _write_lock:
        inv = _load()
        host = inv.find_host(_group_name(), name)
        if host is None:
            return _fail(f'Server "{name}" does not exist.', 404)
        new_name = None
        if 'name' in body and (body['name'] or '').strip() != name:
            new_name = (body['name'] or '').strip()
            if not catalog.NAME_RE.match(new_name):
                return _fail('Use 1-63 letters, digits, dots, dashes or underscores.', 422, 'name')
        made = None
        before = dict(host['vars'])                      # for the audit: what each changed field was
        try:
            made = _save_inline_login(body, name, host['vars'])
            made_pass = _save_key_passphrase(body, name, host['vars'])
            made_pw = _save_passwords(body, name, host['vars'])
            made_db = _save_db_logins(body, name, host['vars'])
            host_vars = _vars_from_body(body, host['vars'])
        except catalog.ValidationError as exc:
            for cid in [made, locals().get('made_pass'), *(locals().get('made_pw') or []), *(locals().get('made_db') or [])]:
                _drop_login(cid)
            return _fail(exc.message, 422, exc.field)
        old_ver, new_ver = str(before.get('version') or ''), str(host_vars.get('version') or '')
        cp = host_vars.get('client_path') or ''
        if old_ver and new_ver and old_ver != new_ver and re.search(rf'(pgsql-|postgresql/?|mysql-|mariadb-){re.escape(old_ver)}(/|$)', cp):
            host_vars.pop('client_path', None)                 # the old version's program: the new one is found again
        try:
            inv.update_host(_group_name(), name, new_name=new_name, host_vars=host_vars, enabled=body.get('enabled'))
            if 'version' in body or 'settings' in body:
                snapshots.forget(name)                  # kept views and upgrade info were about what it was before
        except ValueError as exc:
            _drop_login(made)
            return _fail(str(exc), 409)
        inv.save()
    final = new_name or name
    if new_name:
        metrics_store.rename_server(name, new_name)
        dbload.rename_server(name, new_name)
        server_groups.rename_server(name, new_name)
        snapshots.rename(name, new_name)
        alerts.rename_server(name, new_name)
        metrics_collector.forget_overrides(name, new_name)
        metrics_collector.forget(name)
    audit({'user': session.get('username'), 'type': 'server_updated', 'hosts': [final], 'status': 'success',
           'changes': sorted(k for k in body if k != 'name') + (['name'] if new_name else []),
           **({'enabled': bool(body['enabled'])} if 'enabled' in body else {}),
           **({'renamed_from': name} if new_name else {}), 'diff': _vars_diff(before, host_vars)})
    if metrics_collector.background_allowed() and any(k in body for k in ('connection', 'address', 'settings', 'login', 'passwords', 'key_passphrase', 'enabled')):
        metrics_collector.forget(final)                     # what was learned about the old settings no longer holds
        metrics_collector.check_soon(final, _find)
    return jsonify({'server': _find(final)})


@bp.delete('/servers/<name>')
@on_server('servers.delete')
def delete_server(name):
    with _write_lock:
        inv = _load()
        host = inv.find_host(_group_name(), name)
        own_login = (host or {}).get('vars', {}).get(hostsecrets.SSH_CREDENTIAL)
        try:
            inv.remove_host(_group_name(), name)
        except ValueError:
            return _fail(f'Server "{name}" does not exist.', 404)
        inv.save()
    own_pass = (host or {}).get('vars', {}).get(hostsecrets.KEY_PASSPHRASE)
    own_vars = (host or {}).get('vars', {})
    for cid, prefix in ((own_login, _auto_login_name(name)), (own_pass, f'{name} key passphrase'),
                        (own_vars.get(hostsecrets.SERVICE_CREDENTIAL), f'{name} account password'), (own_vars.get(hostsecrets.PRIVILEGE_CREDENTIAL), f'{name} root password'),
                        (own_vars.get(hostsecrets.DB_CREDENTIAL), f'{name} database login'), (own_vars.get(hostsecrets.READER_CREDENTIAL), f'{name} SQL reader login')):
        # a login or passphrase typed in for this server only is removed with it; shared ones are kept
        cred = credstore.get_store().find(cid) if cid else None
        if cred and cred['name'].lower().startswith(prefix.lower()) and not hostsecrets.credential_usage().get(cred['id']):
            credstore.get_store().delete(cred['id'])
    metrics_store.delete_server(name)
    dbload.delete_server(name)
    server_groups.forget_server(name)
    alerts.forget_server(name)
    metrics_collector.forget_overrides(name)
    snapshots.forget(name)
    metrics_collector.forget(name)
    forget_health(name)
    forget_pending(name)
    audit({'user': session.get('username'), 'type': 'server_deleted', 'hosts': [name], 'status': 'success'})
    return '', 204


@bp.post('/servers/<name>/health-check')
@on_server('view')
def health_check(name):
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is disabled.', 409)
    # one check answers both questions: can the portal reach the server, and does the database answer
    if request.args.get('background') == '1':          # answer at once; the page follows the result
        metrics_collector.check_soon(name, _find)
        return jsonify({'server': _find(name)}), 202
    metrics_collector.collect_server(server)
    return jsonify({'server': _find(name)})


def _time_range():
    """?since=&until= (epoch seconds) or ?hours=N: the time range a list is limited to (None: no limit)."""
    since = request.args.get('since', type=float)
    until = request.args.get('until', type=float)
    hours = request.args.get('hours', type=float)
    if since is None and hours:
        since = time.time() - hours * 3600
    return since, until


@bp.get('/servers/<name>/activity')
@on_server('view')
def server_activity(name):
    limit = max(1, min(request.args.get('limit', default=20, type=int), 500))
    since, until = _time_range()
    return jsonify(audit_query(host=name, entry_type=request.args.get('type') or None, limit=limit,
                               offset=max(0, request.args.get('offset', default=0, type=int)), since=since, until=until))


@bp.get('/activity')
@auth.login_required
def fleet_activity():
    limit = max(1, min(request.args.get('limit', default=20, type=int), 200))
    seen = {s['name'] for s in _visible_servers()}
    people = auth.access().can('activity.read')

    def visible(e):                       # server events of servers the user sees; portal events for user managers
        hosts = e.get('hosts') or []
        return all(h in seen for h in hosts) if hosts else people or e.get('user') == session.get('username')
    since, until = _time_range()
    return jsonify(audit_query(host=None, entry_type=request.args.get('type') or None, limit=limit,
                               offset=max(0, request.args.get('offset', default=0, type=int)), visible=visible, since=since, until=until))


# ----------------------------------------------------------- fleet settings
@bp.get('/fleet/settings')
@auth.login_required
def get_fleet_settings():
    group = _load().to_dict()['groups'].get(_group_name(), {})
    gv = group.get('group_vars') or {}
    settings, custom = {}, {}
    for var, value in gv.items():
        spec = catalog.BY_KEY.get(var)
        if spec:
            shown = _credential_names().get(value, '') if spec['type'] == 'credential' else value
            if shown:
                settings[spec['key']] = shown
        elif var not in ('engine', 'connection'):
            custom[var] = value
    return jsonify({'settings': settings, 'custom': custom, 'group': _group_name()})


@bp.put('/fleet/settings')
@auth.requires('settings.manage')
def put_fleet_settings():
    body = request.get_json(silent=True) or {}
    wanted, custom = body.get('settings') or {}, body.get('custom') or {}
    updates = {}
    try:
        for key, value in wanted.items():
            spec = catalog.BY_KEY.get(key)
            if spec is None or 'fleet' not in spec['scope']:
                raise catalog.ValidationError(key, f'"{key}" cannot be set for the whole fleet.')
            text = catalog.validate_setting(key, value)
            updates[key] = _credential_id(spec, text) if spec['type'] == 'credential' else text
        for key, value in custom.items():
            if not catalog.CUSTOM_KEY_RE.match(key) or key in catalog.BY_KEY or key in catalog.CORE_VARS:
                raise catalog.ValidationError('custom', f'"{key}" is not a valid custom setting name.')
            if not catalog.CUSTOM_VALUE_RE.match(str(value)):
                raise catalog.ValidationError('custom', f'The value of "{key}" must be one word without spaces.')
            updates[key] = str(value)
    except catalog.ValidationError as exc:
        return _fail(exc.message, 422, exc.field)
    with _write_lock:
        inv = _load()
        current = (inv.to_dict()['groups'].get(_group_name(), {}).get('group_vars')) or {}
        removals = [v for v in current if v != 'engine' and v not in updates]
        inv.set_group_vars(_group_name(), updates, removals)
        inv.save()
    audit({'user': session.get('username'), 'type': 'fleet_settings_updated', 'hosts': [], 'status': 'success'})
    return get_fleet_settings()


# --------------------------------------------------------------- operations
_ACTION_LABELS = {'start': 'Start', 'stop': 'Stop', 'restart': 'Restart', 'reload': 'Reload'}


def _operation_view(job, server=None):
    out = job.get('output') or []
    failed = job['status'] == 'failed'
    return {
        'diagnosis': (diagnosis.diagnose(job.get('error_summary') or '', server['connection'], _diag_context(server))
                      or diagnosis.diagnose(chr(10).join(out[-60:]), server['connection'], _diag_context(server))) if (failed and server) else None,
        'id': job['id'], 'kind': job['kind'], 'action': job.get('action'), 'servers': (job.get('limit') or '').split(','), 'user': job.get('user'),
        'status': job['status'], 'returncode': job.get('returncode'), 'error': job.get('error_summary'),
        'started_at': job.get('started_at'), 'finished_at': job.get('finished_at'),
        'output': (job.get('output') or [])[-400:],
    }


def _needs(secret_name, message, server_name=None, account=None):
    return jsonify({'error': message, 'field': None, 'needs': secret_name, 'server': server_name, 'account': account}), 423


def _control_run(server, action, user, log):
    """Start / stop / restart / reload one server's database (the same for one server and for a group)."""
    name = server['name']
    log(f'{action.capitalize()} {name}')
    try:
        _on_server(server, lambda t, c: ops.control(t, c, action, log))
        if action in ('start', 'stop', 'restart'):            # what the database is meant to be from now on
            set_intent(name, 'stopped' if action == 'stop' else 'running', user)
    finally:
        snapshots.drop(name, 'parameters')                     # the page shows the real state afterwards, whatever happened
        st = metrics_collector.collect_server(server)
        db = (get_health().get(name) or {}).get('database')
        log('Status refreshed: ' + {'up': 'database running', 'stopped': 'database stopped', 'down': 'database not answering'}.get(db)
            if db in ('up', 'stopped', 'down') else 'Status refreshed: ' + (st.get('error') or 'database not checked'))


def _control_blocker(server, action):
    """Why `action` cannot run on `server` now, in plain words; None when it can."""
    if not (_may('db.control', server) or (action == 'reload' and _may('params.change', server))):
        return 'You may not start or stop this database.'
    if not server['enabled']:
        return 'Excluded from fleet operations.'
    if server.get('conflict'):
        return 'In conflict: resolve it on its Overview first.'
    if not server['capabilities'].get('control') or server['connection'] in ('docker', 'podman', 'kubernetes'):
        return f'{server["engine"]["name"]} on {server["connection"]} cannot be started or stopped from the portal.'
    ctx = ops.Context(server)
    pg = server['engine'].get('family') == 'postgresql'
    need = 'service' if pg and (ctx.settings.get('control_method') or 'auto') != 'systemctl' else 'root'
    if _needs_secret(server, ctx, need):
        return 'A password it needs is not saved (Properties, Permissions).'
    return None


@bp.post('/servers/<name>/actions/<action>')
@on_server('view')
def server_action(name, action):
    """Start, stop, restart or reload the database service. Runs in the background; poll GET /operations/<id>."""
    if action not in VALID_ACTIONS:
        return _fail(f'Unknown action "{action}". Use one of: {", ".join(sorted(VALID_ACTIONS))}.', 404)
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not (_may('db.control', server) or (action == 'reload' and _may('params.change', server))):
        return auth.denied('db.control', name)
    if not server['enabled']:
        return _fail('The server is disabled. Enable it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    if not server['capabilities'].get('control'):
        return _fail(f'{server["engine"]["name"]} servers cannot be started or stopped from the portal yet.', 422)
    ctx = ops.Context(server)
    # PostgreSQL can always fall back to pg_ctl as the database account, so only that password is required;
    # the root password is needed only when the system service must be used.
    pg = server['engine'].get('family') == 'postgresql'
    choice = ctx.settings.get('control_method') or 'auto'
    missing = _needs_secret(server, ctx, 'service' if pg and choice != 'systemctl' else 'root')
    if missing:
        return missing
    user = session.get('username')

    def work(log):
        _control_run(server, action, user, log)

    def done(job):
        clear_pending_for_hosts([name], action)
        audit({'user': user, 'type': 'control', 'action': action, 'hosts': [name], 'status': 'success'})

    try:
        job_id = jobs.start('control', [name], work, action=action, on_success=done, user=user,
                            on_failure=lambda job: audit({'user': user, 'type': 'control', 'action': action, 'hosts': [name], 'status': 'failed',
                                                          'error': (job.get('error_summary') or '')[:300]}))
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.get('/operations')
@auth.login_required
def list_operations():
    """Recent operations (start, stop, parameter changes...) on servers the user may see, newest first: the
    Notifications panel. The output of one is read with GET /operations/<id>."""
    limit = max(1, min(request.args.get('limit', default=30, type=int), 100))
    seen = {s['name'] for s in _visible_servers()}
    out = []
    for job in jobs.recent_jobs(200):
        hosts = [h for h in (job.get('limit') or '').split(',') if h]
        if hosts and not all(h in seen for h in hosts):
            continue
        view = _operation_view(job)
        view.pop('output', None)
        out.append(view)
        if len(out) >= limit:
            break
    return jsonify({'operations': out})


@bp.get('/operations/current')
@auth.login_required
def current_operation():
    job = get_current_job()
    if not job or job['status'] != 'running':
        return jsonify({'operation': None})
    seen = {s['name'] for s in _visible_servers()}
    hosts = [h for h in (job.get('limit') or '').split(',') if h]
    return jsonify({'operation': _operation_view(job) if all(h in seen for h in hosts) else None})


@bp.get('/operations/<op_id>')
@auth.login_required
def get_operation(op_id):
    job = get_job(op_id)
    if not job:
        return _fail('Unknown operation.', 404)
    server = _find((job.get('limit') or '').split(',')[0]) if job.get('limit') else None
    if job.get('limit') and (server is None or not _may('view', server)):
        return _fail('Unknown operation.', 404)
    return jsonify({'operation': _operation_view(job, server)})


# -------------------------------------------------------------- parameters
@bp.get('/servers/<name>/parameters')
@on_server('view')
def server_parameters(name):
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is disabled.', 409)
    if not server['capabilities'].get('parameters_view'):
        return _fail(f'Parameters are not available for {server["engine"]["name"]} yet.', 422)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    body, err = _kept(name, 'parameters')
    if err:
        return err
    return jsonify({**(body['data'] or {}), 'engine': server['engine']['name'], 'as_of': body['as_of'], 'refreshing': body['refreshing'],
                    'refresh_error': body['refresh_error'], 'pending': body.get('pending', False)})


# ------------------------------------------------------------- credentials
@bp.get('/credentials')
@auth.login_required
def credentials_status():
    return jsonify({'service_password_set': secrets_vault.is_set(), 'root_password_set': secrets_vault.is_root_set()})


@bp.put('/credentials')
@auth.requires('credentials.manage')
def set_credentials():
    body = request.get_json(silent=True) or {}
    service, root = body.get('service_password') or '', body.get('root_password') or ''
    if not service and not root:
        return _fail('Enter a password.', 422, 'password')
    try:
        if service:
            secrets_vault.set_password(service)
        if root:
            secrets_vault.set_root_password(root)
    except ValueError as exc:
        return _fail(str(exc), 422, 'password')
    logger.info('Credentials updated by %r (service=%s root=%s)', session.get('username'), bool(service), bool(root))
    return credentials_status()


# ------------------------------------------------------------ secrets store
def _store():
    return credstore.get_store()


def _store_error(exc):
    return _fail(str(exc), 500)


@bp.get('/secrets')
@auth.requires(('credentials.manage', 'servers.add', 'servers.edit'), anywhere=True)
def list_secrets():
    try:
        creds = _store().list()
        usage = hostsecrets.credential_usage()
        key_id, source = _store().key_id(), _store().key_source()
    except credstore.StoreCorrupt as exc:
        return _store_error(exc)
    for c in creds:
        c['used_by'] = usage.get(c['id'], [])
    kinds = [{'value': k, 'label': v['label'], 'description': v['description'], 'needs_username': v['needs_username']}
             for k, v in credstore.KINDS.items()]
    return jsonify({'credentials': creds, 'kinds': kinds, 'encryption': {'algorithm': 'AES-256-GCM', 'key_source': source, 'key_id': key_id}})


@bp.post('/secrets')
@auth.requires(('credentials.manage', 'servers.add', 'servers.edit'), anywhere=True)
def create_secret():
    body = request.get_json(silent=True) or {}
    try:
        c = _store().create(body.get('name'), body.get('kind'), body.get('username'), body.get('password'), user=session.get('username'))
    except credstore.CredentialError as exc:
        return _fail(exc.message, 422, exc.field)
    except credstore.StoreCorrupt as exc:
        return _store_error(exc)
    audit({'user': session.get('username'), 'type': 'credential_created', 'hosts': [], 'status': 'success', 'credential': c['name']})
    return jsonify({'credential': c}), 201


@bp.patch('/secrets/<cid>')
@auth.requires('credentials.manage')
def update_secret(cid):
    body = request.get_json(silent=True) or {}
    try:
        c = _store().update(cid, name=body.get('name'), username=body.get('username'), password=body.get('password') or None)
    except credstore.CredentialError as exc:
        return _fail(exc.message, 422, exc.field)
    except credstore.StoreCorrupt as exc:
        return _store_error(exc)
    if c is None:
        return _fail('That credential does not exist.', 404)
    audit({'user': session.get('username'), 'type': 'credential_updated', 'hosts': [], 'status': 'success', 'credential': c['name'],
           'secret_replaced': bool(body.get('password'))})
    return jsonify({'credential': c})


@bp.delete('/secrets/<cid>')
@auth.requires('credentials.manage')
def delete_secret(cid):
    try:
        c = _store().find(cid)
        if c is None:
            return _fail('That credential does not exist.', 404)
        used = hostsecrets.credential_usage().get(c['id'], [])
        if used:
            return _fail(f'"{c["name"]}" is in use by: {", ".join(used)}. Choose another credential there first.', 409)
        _store().delete(c['id'])
    except credstore.StoreCorrupt as exc:
        return _store_error(exc)
    audit({'user': session.get('username'), 'type': 'credential_deleted', 'hosts': [], 'status': 'success', 'credential': c['name']})
    return '', 204


@bp.post('/secrets/rotate-key')
@auth.requires('credentials.manage')
def rotate_secrets_key():
    if _store().key_source() == 'environment':
        return _fail('The master key comes from FLEETWARDEN_MASTER_KEY. Rotate it in your secrets manager, then restart the portal.', 409)
    try:
        _store().rotate_master_key()
    except credstore.StoreCorrupt as exc:
        return _store_error(exc)
    audit({'user': session.get('username'), 'type': 'credential_key_rotated', 'hosts': [], 'status': 'success'})
    return jsonify({'key_id': _store().key_id()})


# ----------------------------------------------------------- connection test
@bp.post('/servers/<name>/test-connection')
@on_server('view')
def test_connection(name):
    """Checks the connection layer by layer. A failed check is a normal answer (200)."""
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is disabled. Enable it first.', 409)
    try:
        result = connection_test_runner.run_native_test(server, _diag_context(server))
    except catalog.ValidationError as exc:
        return _fail(exc.message, 422, exc.field)
    except credstore.StoreCorrupt as exc:
        return _fail(str(exc), 500, diagnosis_=diagnosis.diagnose(str(exc), server['connection']))
    reach = next((x for x in result['stages'] if x['id'] == 'reach'), None)
    if reach and reach['status'] == 'ok':
        record_health([name], [], [])
    elif reach and reach['status'] == 'fail':
        record_health([], [], [name])
    audit({'user': session.get('username'), 'type': 'connection_test', 'hosts': [name], 'status': 'success' if result['ok'] else 'failed'})
    return jsonify({'result': result, 'server': _find(name)})


# -------------------------------------------------------------------- query
def _setting(server, key):
    return server['settings'].get(key) or server['inherited'].get(key) or ''


@bp.post('/servers/<name>/query')
@on_server('sql.read')
def server_query(name):
    """One read-only statement. Validated against the server's engine, run in a read-only
    session with a time limit and a row cap. Admin-only: it runs under the database's
    administrative account and can read any data."""
    server = _find(name)
    if server is not None and _other_cluster_block(server):
        return _other_cluster_block(server)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is disabled. Enable it first.', 409)
    profile = engines.get(server['engine']['id'])
    if not server['capabilities'].get('sql_query'):
        return _fail(f'The query editor is not available for {profile["name"]} yet.', 422)
    body = request.get_json(silent=True) or {}
    sql, err = sqlguard.validate_sql(body.get('sql'), profile)
    if err:
        return _fail(err, 422, 'sql')
    database, err = sqlguard.validate_database(body.get('database') or _setting(server, 'default_database'), profile['client']['default_database'])
    if err:
        return _fail(err, 422, 'database')
    try:
        timeout_s = max(5, min(int(body.get('timeout_s') or 60), 300))
        max_rows = max(1, min(int(body.get('max_rows') or 1000), 5000))
    except (TypeError, ValueError):
        return _fail('The time limit and row limit must be numbers.', 422, 'limits')
    missing = _needs_secret(server, ops.Context(server), 'service')
    if missing:
        return missing
    try:
        result = _on_server(server, lambda t, ctx: ops.run_query(t, ctx, sql, database, timeout_s, max_rows, as_reader=True))
    except (transport.TransportError, ops.OpError) as exc:
        result = {'host': name, 'engine': profile['id'], 'ok': False, 'columns': [], 'rows': [], 'truncated': False,
                  'error': exc.text, 'elapsed_ms': 0}
    audit({'user': session.get('username'), 'type': 'query', 'hosts': [name], 'status': 'success' if result['ok'] else 'failed',
           'database': database, 'sql': sql[:500], 'rows': len(result['rows']), 'error': (result['error'] or '')[:300] or None})
    result['diagnosis'] = None if result['ok'] else diagnosis.diagnose(result['error'] or '', server['connection'], _diag_context(server))
    result['database'] = database
    return jsonify({'result': result})


# ------------------------------------------------------- read-only user for the SQL reader
@bp.post('/servers/<name>/reader-user')
@on_server('servers.edit')
def create_reader_user(name):
    """Creates a read-only database user on the server, saves its (generated) password encrypted, makes it this
    server's SQL reader user, and proves it can sign in. The password is never shown: only the portal uses it."""
    server = _find(name)
    if server is not None and _other_cluster_block(server):
        return _other_cluster_block(server)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    if not server['capabilities'].get('sql_query'):
        return _fail(f'SQL is not available for {server["engine"]["name"]}.', 422)
    body = request.get_json(silent=True) or {}
    username = (body.get('username') or '').strip()
    if not ops.READER_NAME_RE.match(username):
        return _fail('Use 1-63 lower-case letters, digits or underscores, starting with a letter or underscore.', 422, 'username')
    ctx = ops.Context(server)
    missing = _needs_secret(server, ctx, 'service')
    if missing:
        return missing
    password = ops.new_password()
    try:
        notes = _on_server(server, lambda t, c: ops.create_reader(t, c, username, password))
    except (transport.TransportError, ops.OpError) as exc:
        return _error_response(server, exc, 502, 'The user could not be created.')
    with _write_lock:
        previous = _load().find_host(_group_name(), name)['vars'].get(hostsecrets.READER_CREDENTIAL)
    cred = None

    def roll_back(reason):
        """The new user cannot be used: remove it and its saved password, and keep the reader user as it was."""
        steps = []
        try:
            _on_server(server, lambda t, c: ops.drop_reader(t, c, username))
            steps.append(f'the database user {username} was removed')
        except (transport.TransportError, ops.OpError) as exc:
            steps.append(f'the database user {username} could NOT be removed ({getattr(exc, "text", None) or exc}); remove it by hand')
        if cred:
            with _write_lock:
                inv = _load()
                host = inv.find_host(_group_name(), name)
                new_vars = dict(host['vars'])
                if previous:
                    new_vars[hostsecrets.READER_CREDENTIAL] = previous
                else:
                    new_vars.pop(hostsecrets.READER_CREDENTIAL, None)
                inv.update_host(_group_name(), name, host_vars=new_vars)
                inv.save()
            try:
                credstore.get_store().delete(cred['id'])
                steps.append('its saved password was deleted')
            except Exception:                               # noqa: BLE001 - the user is told
                logger.warning('Could not delete credential %s during rollback', cred['id'], exc_info=True)
        audit({'user': session.get('username'), 'type': 'reader_user_created', 'hosts': [name], 'status': 'failed',
               'database_user': username, 'error': f'Rolled back: {reason}'[:300]})
        return 'Rolled back: ' + '; '.join(steps) + '.'

    try:
        base, n = f'{name} SQL reader', 1
        cred_name = base
        while credstore.get_store().find(cred_name):
            n += 1
            cred_name = f'{base} {n}'
        cred = credstore.get_store().create(cred_name, 'database_login', username, password, user=session.get('username'))
        with _write_lock:
            inv = _load()
            host = inv.find_host(_group_name(), name)
            new_vars = dict(host['vars'])
            new_vars[hostsecrets.READER_CREDENTIAL] = cred['id']
            inv.update_host(_group_name(), name, host_vars=new_vars)
            inv.save()
    except Exception as exc:                                # noqa: BLE001 - nothing may be left half done
        logger.warning('Saving the reader user failed', exc_info=True)
        return _fail(f'The user was created but could not be saved in the portal ({exc}). {roll_back(str(exc))}', 500)
    fresh = _find(name)
    try:
        ok, detail = _on_server(fresh, lambda t, c: ops.sign_in_check(t, c, as_reader=True))
    except (transport.TransportError, ops.OpError) as exc:
        ok, detail = False, exc.text
    if not ok:
        undone = roll_back(detail)
        return jsonify({'error': f'The new user could not sign in: {detail} {undone} Fix the cause shown below, then create it again.',
                        'rolled_back': True,
                        'diagnosis': diagnosis.diagnose(detail, server['connection'], _diag_context(server), ('database', 'host', 'portal'))}), 502
    audit({'user': session.get('username'), 'type': 'reader_user_created', 'hosts': [name], 'status': 'success',
           'database_user': username, 'credential': cred_name})
    return jsonify({'server': fresh, 'credential': cred_name, 'notes': notes, 'check': {'ok': True, 'detail': detail, 'diagnosis': None}}), 201


# ------------------------------------------------------------------ backups
def _backup_view(m, server):
    port = server['settings'].get('port') or (server.get('detected') or {}).get('port') or '5432'
    user = m.get('command', '').split(' -U ')[1].split(' ')[0] if ' -U ' in m.get('command', '') else '<user>'
    out = {k: v for k, v in m.items() if k != 'path'}
    out['restore'] = backups.restore_hint(m, port, user, server['engine'].get('id'))
    return out


def _fleet_hint(name, server, data):
    """Compared with the other servers of the same engine: a newer major version they are offered that this one is not.
    (Worked out when read, so it follows what the other servers learn.) None when nothing is missing."""
    if not data or server['engine'].get('id') != 'postgresql' or not data.get('manager'):
        return None
    def highest(d):
        vals = [int(v) for v in (d.get('majors_available') or []) if str(v).isdigit()]
        run = str(d.get('running') or '').split('.')[0]
        return max(vals + ([int(run)] if run.isdigit() else []), default=0)
    best, where = 0, []
    for other in _all_servers():
        if other['name'] == name or other['engine'].get('id') != 'postgresql':
            continue
        kept = (snapshots.get(other['name'], 'upgrades') or {}).get('data') or {}
        h = highest(kept)
        if h > best:
            best, where = h, [other['name']]
        elif h == best and h:
            where.append(other['name'])
    mine = highest(data)
    if best <= mine:
        return None
    text = f'Other servers are offered PostgreSQL {best} ({", ".join(where[:3])}{"..." if len(where) > 3 else ""}); this one is not. '
    repos = {int(k): v for k, v in (data.get('pg_repos') or {}).items() if str(k).isdigit()}     # kept as JSON: keys are text
    if data['manager'] in ('dnf', 'yum', 'microdnf'):
        if repos and best in repos and not repos[best]:
            text += f'It has the PostgreSQL {best} repository switched off: dnf config-manager --enable pgdg{best}'
        else:
            el = (data.get('os_version') or '8').split('.')[0]
            text += ('Its PostgreSQL repository package is older (it has no pgdg' + str(best) + '). Update it (as root): dnf install -y '
                     + 'https://download.postgresql.org/pub/repos/yum/reporpms/EL-{el}-x86_64/pgdg-redhat-repo-latest.noarch.rpm'.format(el=el))
        text += ' Then refresh the package lists.'
    else:
        text += 'Refresh its package lists; if it still is not offered, the server has no PGDG repository (only the distribution\'s PostgreSQL).'
    return {'major': best, 'servers': where, 'text': text}


def _with_hints(name, server, data):
    if data:
        data = dict(data)
        data['fleet_hint'] = _fleet_hint(name, server, data)
    return data


@bp.get('/servers/<name>/upgrades')
@on_server('view')
def server_upgrades(name):
    """What is running, what is installed, what the server's repositories offer (read only)."""
    server = _find(name)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    if request.args.get('cached'):                         # what the last look found (Overview), answered at once
        kept = snapshots.get(name, 'upgrades')
        if kept and (kept['data'] or {}).get('schema') != upgrades.ADVISOR_SCHEMA:
            kept = None                                    # kept by an earlier portal that read it differently
        refreshing = snapshots.refreshing(name, 'upgrades')
        stale = kept and time.time() - (kept['at'] or 0) > 6 * 3600
        if (not kept or stale) and not refreshing and server['status'] in ('ready', 'stopped', 'db_down', 'conflict'):
            # nothing known yet: look in the background (reads only); the page asks again, it does not wait
            refreshing = snapshots.refresh_in_background(name, 'upgrades', lambda: _on_server(server, lambda t, c: upgrades.advisor(t, c, version)))
        return jsonify({'upgrades': _with_hints(name, server, kept['data']) if kept else None, 'at': kept['at'] if kept else None,
                        'refreshing': bool(refreshing)})
    data, err = _live(name, lambda t, ctx: upgrades.advisor(t, ctx, version))
    if data is not None:
        snapshots.put(name, 'upgrades', data)
    return err or jsonify({'upgrades': _with_hints(name, server, data)})


@bp.post('/servers/<name>/upgrades/check')
@on_server('view')
def check_for_updates(name):
    """Check for updates: the server asks the makers' official download site which stable versions exist for its
    operating system release (read-only requests), then the versions are read again. Nothing is installed or changed."""
    server = _find(name)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    blocked = _conflict_block(server)
    if blocked:
        return blocked
    try:
        found, data = _check_one(name, server)
    except (transport.TransportError, ops.OpError) as exc:
        return _error_response(server, exc)
    return jsonify({'upgrades': _with_hints(name, server, data), 'check': found})


def _check_one(name, server, user=None):
    """Check for updates on one server: the official site asked from the server, the versions read again, kept and
    recorded. -> (what the site has, the versions view). Raises TransportError / OpError."""
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    from . import upstream

    def work(t, ctx):
        data = upgrades.advisor(t, ctx, version)
        engine = ctx.profile['id']
        # newer than what runs (the package's series for MySQL / MariaDB), not only than the version saved for the entry
        pkg = (data.get('server_package') or {}).get('version') or ''
        now = str(data.get('running') or version)
        current = now.split('.')[0] if engine == 'postgresql' else upgrades._major(engine, upgrades._upstream(pkg) if pkg else now)
        found = upstream.published(t, name, engine, upgrades._os(t), current, force=True)
        have = {str(v) for v in data.get('majors_available') or []}
        data['published'] = found
        data['majors_new'] = [v for v in found.get('versions') or [] if str(v) not in have]
        return found, data
    found, data = _on_server(server, work)
    snapshots.put(name, 'upgrades', data)
    audit({'user': user or session.get('username'), 'type': 'updates_checked', 'hosts': [name], 'status': 'success' if not found.get('error') else 'failed',
           'source': found.get('source'), 'versions': [str(v) for v in found.get('versions') or []], 'error': found.get('error')})
    return found, data


@bp.post('/upgrades/check')
@auth.login_required
def check_all_for_updates():
    """Check for updates on many servers at once (all the person may see, or {"servers": [...]}), in the background:
    each server asks the official site; the Servers list shows the result. Reads only."""
    body = request.get_json(silent=True) or {}
    wanted = set(body.get('servers') or [])
    targets = [s for s in _all_servers() if _may('view', s) and s['enabled'] and s['engine'].get('known') and not s.get('conflict')
               and (not wanted or s['name'] in wanted)]
    if not targets:
        return _fail('No server to check: none is included and free of conflicts.', 409)
    user = session.get('username')

    def work(log):
        from concurrent.futures import ThreadPoolExecutor
        log(f'Checking {len(targets)} server(s) for updates on the official download sites (reads only).')
        results = {}

        def one(s):
            try:
                found, data = _check_one(s['name'], s, user)
            except (transport.TransportError, ops.OpError) as exc:
                return s['name'], f'could not be checked: {exc.text[:200]}'
            except Exception as exc:  # noqa: BLE001 - one server never stops the others
                return s['name'], f'could not be checked: {exc}'[:240]
            u = _updates_summary(s['name']) or {}
            if found.get('error'):
                return s['name'], f'the official site could not be reached: {found["error"][:200]}'
            parts = ([f'{s["engine"]["name"]} {u["major"]} available'] if u.get('major') else []) + ([f'update {u["minor"]}'] if u.get('minor') else [])
            return s['name'], ', '.join(parts) or 'up to date'
        with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
            for n, text in pool.map(one, targets):
                results[n] = text
                log(f'{n}: {text}')
        failed = sum(1 for t in results.values() if t.startswith(('could not', 'the official')))
        log(f'Done: {len(results) - failed} checked' + (f', {failed} could not be checked.' if failed else '.'))
    try:
        job_id = jobs.start('check', [s['name'] for s in targets], work, action='updates', user=user, exclusive=False)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id))}), 202


def _updates_summary(name):
    """What the last look found for one server, for the Servers list: {'minor', 'major', 'checked_at', 'error'} or None."""
    kept = snapshots.get(name, 'upgrades')
    d = (kept or {}).get('data') or {}
    if not d:
        return None
    majors = sorted({str(v) for v in (d.get('majors_available') or []) + (d.get('majors_new') or [])}, key=lambda v: [int(x) for x in re.findall(r'\d+', v)])
    pub = d.get('published') or {}
    minor = (d.get('minor') or {}).get('to') or ''
    return {'minor': minor.split('-')[0] or None, 'major': majors[-1] if majors else None, 'checked_at': pub.get('at'), 'error': pub.get('error')}


def _upgrade_request(server):
    body = request.get_json(silent=True) or {}
    kind = body.get('kind')
    if kind not in ('minor', 'major', 'downgrade'):
        return None, None, _fail('Choose a minor update, a major upgrade or an earlier build.', 422, 'kind')
    target = str(body.get('target') or '').strip()
    if kind == 'major' and not re.fullmatch(r'\d+(\.\d+)?', target):
        return None, None, _fail('Choose the version to upgrade to.', 422, 'target')
    if kind == 'downgrade' and not re.fullmatch(r'[0-9][0-9A-Za-z.+~:_-]{0,80}', target):
        return None, None, _fail('Choose the earlier build to go back to.', 422, 'target')
    return kind, target, None


@bp.post('/servers/<name>/upgrades/precheck')
@on_server('upgrade.run')
def upgrade_precheck(name):
    """Validate only: everything an upgrade needs, checked without changing anything on the server."""
    server = _find(name)
    kind, target, err = _upgrade_request(server)
    if err:
        return err
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    body = request.get_json(silent=True) or {}
    backup_dir = (backups.folder() or '') if (body.get('backup') or kind == 'major') else None     # '': wanted, no folder chosen
    data, err = _live(name, lambda t, ctx: upgrades.precheck(t, ctx, kind, target, version, backup_dir))
    if data is not None:
        audit({'user': session.get('username'), 'type': 'upgrade_validated', 'hosts': [name], 'status': 'success' if data['ok'] else 'failed',
               'kind': kind, 'target': target or (data['plan'] or {}).get('to'),
               'problems': [c['name'] for c in data['checks'] if c['blocking'] and not c['ok']]})
    return err or jsonify({'precheck': data})


@bp.post('/servers/<name>/upgrades')
@on_server('upgrade.run')
def start_upgrade(name):
    """Validate and upgrade. Minor update: the newest build of the same major version, with the previous packages
    put back automatically when anything fails. Optionally a backup of every database first."""
    server = _find(name)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    kind, target, err = _upgrade_request(server)
    if err:
        return err
    if kind == 'major':
        return _fail('Major version upgrades can be validated now; running them is the next step of this feature.', 422, 'kind')
    body = request.get_json(silent=True) or {}
    backup_first = bool(body.get('backup'))
    if backup_first:
        if not backups.folder():
            return _fail('Choose the backup folder first (Fleet settings), or upgrade without a backup.', 422, 'backup')
        if not (server['settings'].get('db_credential') or server['inherited'].get('db_credential')):
            return _fail('A backup signs in with the database user and password, and none is set for this server.', 422, 'backup')
    missing = _needs_secret(server, ops.Context(server), 'service')
    if missing:
        return missing
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    major = int(version.split('.')[0]) if version.split('.')[0].isdigit() else None
    user = session.get('username')
    outcome = {}

    def work(log):
        try:
            # everything is checked before anything happens, the backup's space included
            log('Checking what the upgrade needs (reads only: package manager, rights, versions, space)...')
            pre = _on_server(server, lambda t, c: upgrades.precheck(t, c, kind, target, version, backups.folder() if backup_first else None))
            for ch in pre['checks']:
                log(f'Check - {ch["name"]}: {"OK" if ch["ok"] else "NOT OK"} - {ch["detail"]}')
            bad = [ch for ch in pre['checks'] if ch['blocking'] and not ch['ok']]
            if bad:
                raise ops.OpError('The upgrade did not start; nothing was changed. ' + '; '.join(f'{ch["name"]}: {ch["detail"]}' for ch in bad))
            if backup_first:
                log('Taking a backup of every database first')
                spec = backups.clean_spec({'kind': 'all', 'compression': 'gzip', 'level': 6}, major, server['engine'].get('id'))
                try:
                    m = _on_server(server, lambda t, c: backups.run(t, c, server, spec, user, log))
                except (ops.OpError, transport.TransportError) as exc:
                    raise ops.OpError(f'The upgrade did not start; nothing was changed. The backup taken first failed: {getattr(exc, "text", None) or exc}')
                log(f'Backup taken: {m["id"]}')
            if kind == 'downgrade':
                outcome.update(_on_server(server, lambda t, c: upgrades.downgrade(t, c, version, target, log, pre)))
            else:
                outcome.update(_on_server(server, lambda t, c: upgrades.minor_update(t, c, version, log, pre)))
        finally:
            try:                                  # what is offered now (the marker on Overview follows it)
                snapshots.put(name, 'upgrades', _on_server(server, lambda t, c: upgrades.advisor(t, c, version)))
            except (ops.OpError, transport.TransportError):
                pass
            metrics_collector.collect_server(server)

    def done(job):
        audit({'user': user, 'type': 'upgrade', 'hosts': [name], 'status': 'success', 'kind': kind,
               'from': outcome.get('from'), 'to': outcome.get('to'), 'backup': backup_first})

    def failed(job):
        audit({'user': user, 'type': 'upgrade', 'hosts': [name], 'status': 'failed', 'kind': kind, 'backup': backup_first,
               'error': (job.get('error_summary') or '')[:300]})
    try:
        job_id = jobs.start('upgrade', [name], work, action=kind, user=user, on_success=done, on_failure=failed)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


# ---- "Make PostgreSQL N available": the package sources only (nothing installed, nothing restarted)
def _repo_changes_path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'repo_changes.json')


def _repo_changes():
    try:
        with open(_repo_changes_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep_repo_change(name, change):
    data = _repo_changes()
    if change:
        data[name] = change
    else:
        data.pop(name, None)
    with open(_repo_changes_path(), 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)


def _repo_target(body):
    try:
        target = int(body.get('target'))
    except (TypeError, ValueError):
        return None
    return target if 9 < target < 100 else None


@bp.post('/servers/<name>/upgrades/repo-plan')
@on_server('upgrade.run')
def repo_plan(name):
    """What would change on the server to make PostgreSQL <target> offered. Reads only."""
    server = _find(name)
    if server['engine'].get('id') != 'postgresql':
        return _fail('This is for PostgreSQL.', 422)
    target = _repo_target(request.get_json(silent=True) or {})
    if not target:
        return _fail('Choose the PostgreSQL version (for example 18).', 422, 'target')
    data, err = _live(name, lambda t, ctx: pgrepo.plan(t, ctx, target))
    return err or jsonify({'plan': data, 'last_change': _repo_changes().get(name)})


@bp.post('/servers/<name>/upgrades/repo')
@on_server('upgrade.run')
def repo_apply(name):
    """Makes PostgreSQL <target> offered (checked, and undone when it is not offered afterwards)."""
    server = _find(name)
    if _conflict_block(server):
        return _conflict_block(server)
    if server['engine'].get('id') != 'postgresql':
        return _fail('This is for PostgreSQL.', 422)
    target = _repo_target(request.get_json(silent=True) or {})
    if not target:
        return _fail('Choose the PostgreSQL version (for example 18).', 422, 'target')
    missing = _needs_secret(server, ops.Context(server), 'root')
    if missing:
        return missing
    user, outcome = session.get('username'), {}
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')

    def work(log):
        outcome.update(_on_server(server, lambda t, c: pgrepo.apply(t, c, target, log)))
        if outcome.get('action') in ('enable', 'add'):
            _keep_repo_change(name, {**outcome, 'by': user, 'at': time.time()})
        try:
            snapshots.put(name, 'upgrades', _on_server(server, lambda t, c: upgrades.advisor(t, c, version)))
        except (ops.OpError, transport.TransportError):
            pass

    def done(job):
        audit({'user': user, 'type': 'repository_changed', 'hosts': [name], 'status': 'success', 'target': target,
               'action': outcome.get('action'), 'file': outcome.get('file'), 'change': (outcome.get('change') or '')[:600]})

    def failed(job):
        audit({'user': user, 'type': 'repository_changed', 'hosts': [name], 'status': 'failed', 'target': target,
               'error': (job.get('error_summary') or '')[:300]})
    try:
        job_id = jobs.start('upgrade', [name], work, action='repo', user=user, on_success=done, on_failure=failed)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.post('/servers/<name>/upgrades/repo-undo')
@on_server('upgrade.run')
def repo_undo(name):
    """Puts the package sources back as they were before the portal's last change on this server."""
    server = _find(name)
    change = _repo_changes().get(name)
    if not change:
        return _fail('The portal has made no change to the package sources of this server.', 404)
    missing = _needs_secret(server, ops.Context(server), 'root')
    if missing:
        return missing
    user = session.get('username')
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')

    def work(log):
        _on_server(server, lambda t, c: pgrepo.undo(t, c, change, log))
        _keep_repo_change(name, None)
        try:
            snapshots.put(name, 'upgrades', _on_server(server, lambda t, c: upgrades.advisor(t, c, version)))
        except (ops.OpError, transport.TransportError):
            pass

    def done(job):
        audit({'user': user, 'type': 'repository_restored', 'hosts': [name], 'status': 'success', 'target': change.get('target'), 'file': change.get('file')})

    def failed(job):
        audit({'user': user, 'type': 'repository_restored', 'hosts': [name], 'status': 'failed', 'target': change.get('target'),
               'error': (job.get('error_summary') or '')[:300]})
    try:
        job_id = jobs.start('upgrade', [name], work, action='repo_undo', user=user, on_success=done, on_failure=failed)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.post('/servers/<name>/upgrades/refresh')
@on_server('upgrade.run')
def refresh_package_lists(name):
    server = _find(name)
    user = session.get('username')

    def work(log):
        _on_server(server, lambda t, c: upgrades.refresh_lists(t, c, log))
        audit({'user': user, 'type': 'package_lists_refreshed', 'hosts': [name], 'status': 'success'})
    job_id = jobs.start('upgrade', [name], work, action='refresh', user=user, exclusive=False)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.get('/servers/<name>/backups')
@on_server('view')
def list_server_backups(name):
    server = _find(name)
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    major = int(version.split('.')[0]) if version.split('.')[0].isdigit() else None
    ready = {'ok': bool(server['settings'].get('db_credential') or server['inherited'].get('db_credential')),
             'reason': 'Backups sign in with the database user and password, and none is set for this server.'}
    return jsonify({'folder': backups.folder(), 'major': major, 'options': backups.options(major, server['engine'].get('id')), 'ready': ready,
                    'backups': [_backup_view(m, server) for m in backups.list_backups(name)],
                    'family': server['engine'].get('family')})


@bp.post('/servers/<name>/backups')
@on_server('backups.run')
def start_backup(name):
    server = _find(name)
    if server is not None and _other_cluster_block(server):
        return _other_cluster_block(server)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    if not backups.folder():
        return _fail('Choose the backup folder first.', 422, 'folder')
    if not (server['settings'].get('db_credential') or server['inherited'].get('db_credential')):
        return _fail('Backups sign in with the database user and password, and none is set for this server. '
                     'Set them on the Properties page, Database sign-in.', 422, 'signin')
    body = request.get_json(silent=True) or {}
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    major = int(version.split('.')[0]) if version.split('.')[0].isdigit() else None
    try:
        spec = backups.clean_spec(body, major, server['engine'].get('id'))
    except (backups.BackupError, ValueError, TypeError) as exc:
        return _fail(getattr(exc, 'message', str(exc)), 422, getattr(exc, 'field', None))
    user = session.get('username')

    def work(log):
        m = _on_server(server, lambda t, c: backups.run(t, c, server, spec, user, log))
        audit({'user': user, 'type': 'backup', 'hosts': [name], 'status': 'success', 'kind': spec['kind'], 'database': spec.get('database'),
               'format': spec.get('format'), 'size': m.get('size'), 'backup': m['id']})

    def failed(job):
        audit({'user': user, 'type': 'backup', 'hosts': [name], 'status': 'failed', 'kind': spec['kind'], 'database': spec.get('database'),
               'error': (job.get('error_summary') or '')[:300]})
    job_id = jobs.start('backup', [name], work, action=spec['kind'], user=user, exclusive=False, on_failure=failed)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.get('/servers/<name>/backups/requirements')
@on_server('view')
def backup_requirements(name):
    """What a full cluster (physical) backup needs, checked on the server now, without changing anything."""
    data, err = _live(name, lambda t, ctx: backups.physical_requirements(t, ctx))
    return err or jsonify({'requirements': data})


@bp.post('/servers/<name>/backups/preview')
@on_server('view')
def preview_backup(name):
    """The exact command a backup with these choices runs (no password), or what is wrong with the choices."""
    server = _find(name)
    version = str(server.get('version') or (server.get('detected') or {}).get('version') or '')
    major = int(version.split('.')[0]) if version.split('.')[0].isdigit() else None
    try:
        spec = backups.clean_spec(request.get_json(silent=True) or {}, major, server['engine'].get('id'))
    except (backups.BackupError, ValueError, TypeError) as exc:
        return jsonify({'ok': False, 'error': getattr(exc, 'message', str(exc)), 'field': getattr(exc, 'field', None)})
    bin_dir = (server.get('detected') or {}).get('bin_dir') or '<programs folder of the server>'
    cred = credstore.get_store().find(server['settings'].get('db_credential') or '') if server['settings'].get('db_credential') else None
    user = (cred or {}).get('username') or '<database user>'
    if server['engine'].get('family') == 'mysql':
        bin_dir = (server.get('detected') or {}).get('client_path', '').rsplit('/', 1)[0] or '<programs folder of the server>'
    return jsonify({'ok': True, 'command': backups.command_preview(spec, major, bin_dir, user, spec.get('database', '<each database>'), server['engine'].get('id'))})


@bp.get('/servers/<name>/backups/<backup_id>/log')
@on_server('view')
def backup_log(name, backup_id):
    """The backup's own log: every step with its time (also in backup.log next to the backup files)."""
    try:
        m = backups.get(name, backup_id)
    except backups.BackupError as exc:
        return _fail(exc.message, 404)
    return jsonify({'id': backup_id, 'status': m.get('status'), 'lines': m.get('log') or [], 'error': m.get('error')})


@bp.post('/servers/<name>/backups/<backup_id>/verify')
@on_server('backups.run')
def verify_backup(name, backup_id):
    server = _find(name)
    try:
        backups.get(name, backup_id)
    except backups.BackupError as exc:
        return _fail(exc.message, 404)
    user = session.get('username')

    def work(log):
        v = _on_server(server, lambda t, c: backups.verify(t, c, name, backup_id, log))
        audit({'user': user, 'type': 'backup_verified', 'hosts': [name], 'status': 'success' if v['ok'] else 'failed', 'backup': backup_id})
        if not v['ok']:
            raise ops.OpError('; '.join(f"{x['file']}: {x['detail']}" for x in v['results'] if not x['ok']))
    job_id = jobs.start('backup_verify', [name], work, action='verify', user=user, exclusive=False)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.delete('/servers/<name>/backups/<backup_id>')
@on_server('backups.delete')
def delete_backup(name, backup_id):
    try:
        backups.delete(name, backup_id)
    except backups.BackupError as exc:
        return _fail(exc.message, 404)
    audit({'user': session.get('username'), 'type': 'backup_deleted', 'hosts': [name], 'status': 'success', 'backup': backup_id})
    return '', 204


# ------------------------------------------------------- parameter changes
_PARAM_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.\-]{0,127}$')


def _param_change_run(server, clean, apply, old, user, log):
    """Edits the configuration file of one server and applies it as asked (the same for one server and for a
    group). Puts the previous settings back when they cannot be applied. -> {'restart': [names waiting for a restart]}."""
    name = server['name']
    outcome = {'restart': []}

    def edit_and_apply(t, c):
        mark = None
        # set_parameters already puts everything back itself when the server refuses the new values
        reload_only, restart, undo = ops.set_parameters(t, c, clean, log)
        outcome['restart'] = list(restart) if apply != 'restart' else []
        try:
            if apply == 'restart':
                mark = ops.log_mark(t, c)               # to find the database's own reason if it does not come back
                log('Restarting the database to apply the changes')
                ops.control(t, c, 'restart', log)
            elif apply == 'reload' and server['engine'].get('family') != 'postgresql':
                log('Dynamic changes are already in effect (this engine applies them at once).')
            elif apply == 'reload':              # also with only static changes: the server then knows they wait (pending_restart)
                log('Reloading the configuration to apply the changes' if reload_only else 'Reloading the configuration (the changes wait for a restart)')
                ops.control(t, c, 'reload', log)
        except (ops.OpError, transport.TransportError) as exc:
            # applying failed (typically: the database does not start with the new settings): put the old ones back
            reason = (getattr(exc, 'text', None) or str(exc)).strip()
            log(f'Applying failed: {reason}')
            try:
                ops.roll_back_parameters(t, c, undo, log, start=apply == 'restart')
                said = ops.errors_since(t, c, mark) if apply == 'restart' else []
                if said:
                    log('The database said: ' + ' | '.join(said))
                    reason = 'The database did not start with the new settings: ' + '; '.join(said) + '.'
            except (ops.OpError, transport.TransportError) as exc2:
                kept = f' The previous configuration file is kept at {undo["backup"]}.' if undo.get('backup') else ''
                raise ops.OpError(f'{reason} Putting the previous settings back also failed: {getattr(exc2, "text", None) or exc2}.{kept}')
            if apply == 'restart':
                set_intent(name, 'running', user)
            raise ops.OpError(f'Rolled back: {reason} The previous settings were put back and the database runs with them.')
        set_pending(name, reload_only, restart, list(clean), values={k: {'old': old.get(k), 'new': v} for k, v in clean.items()}, user=user)
        if apply == 'restart':
            set_intent(name, 'running', user)
            clear_pending_for_hosts([name], 'restart')
        elif apply == 'reload' and server['engine'].get('family') == 'postgresql':
            clear_pending_for_hosts([name], 'reload')
    try:
        _on_server(server, edit_and_apply)
    finally:
        snapshots.drop(name, 'parameters')
        if apply != 'none':                      # reloaded or restarted: show the real state afterwards
            metrics_collector.collect_server(server)
    return outcome


@bp.post('/servers/<name>/parameters/changes')
@on_server('params.change')
def change_parameters(name):
    """Edits the configuration file (never reloads or restarts: applying is a separate, explicit step).
    Runs in the background; poll GET /operations/<id>."""
    server = _find(name)
    if server is not None and _other_cluster_block(server):
        return _other_cluster_block(server)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is disabled. Enable it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    if not server['capabilities'].get('parameters_set'):
        return _fail(f'Parameters of {server["engine"]["name"]} servers can be viewed but not edited yet.', 422)
    if server['status'] == 'unreachable':
        return _fail('The server did not answer its last health check. Parameter changes are blocked until it is reachable.', 409)
    body = request.get_json(silent=True) or {}
    params, old = body.get('params'), body.get('old_values') or {}
    apply = body.get('apply') or 'none'                     # none | reload | restart
    if apply not in ('none', 'reload', 'restart'):
        return _fail('apply must be none, reload or restart.', 422, 'apply')
    if apply == 'restart' and not _may('db.control', server):
        return auth.denied('db.control', name)
    if not isinstance(params, dict) or not params:
        return _fail('Choose at least one parameter to change.', 422, 'params')
    if len(params) > 50:
        return _fail('Change at most 50 parameters at a time.', 422, 'params')
    clean = {}
    for key, value in params.items():
        text = str(value).strip()
        if not _PARAM_NAME_RE.match(key):
            return _fail(f'"{key}" is not a valid parameter name.', 422, key)
        if text == '' or len(text) > 1000 or any(ord(c) < 32 for c in text):
            return _fail(f'The value of "{key}" must be 1-1000 characters on a single line.', 422, key)
        clean[key] = text
    missing = _needs_secret(server, ops.Context(server), 'service')
    if missing:
        return missing
    user = session.get('username')

    outcome = {'restart': []}

    def work(log):
        outcome.update(_param_change_run(server, clean, apply, old, user, log))

    def done(job):
        audit({'user': user, 'type': 'set_params', 'hosts': [name], 'status': 'success', 'applied': apply, 'waits_for_restart': outcome['restart'],
               'changes': [{'name': k, 'new_value': v, 'old_values': {name: old.get(k)} if old.get(k) is not None else {}} for k, v in clean.items()]})

    try:
        job_id = jobs.start('set_params', [name], work, action=apply, on_success=done, user=user,
                            on_failure=lambda job: audit({'user': user, 'type': 'set_params', 'hosts': [name], 'status': 'failed',
                                                          'changes': [{'name': k, 'new_value': v} for k, v in clean.items()],
                                                          'error': (job.get('error_summary') or '')[:300]}))
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202

@bp.get('/servers/<name>/parameters/history')
@on_server('view')
def parameter_history(name):
    """Recent parameter changes that went through on this server, with the values before them (for Undo)."""
    out = []
    for e in audit_query(host=name, entry_type='set_params', limit=200)['entries']:
        if e.get('status') != 'success':
            continue
        out.append({'ts': e.get('ts'), 'user': e.get('user'), 'applied': e.get('applied'),
                    'changes': [{'name': c.get('name'), 'new': c.get('new_value'), 'old': (c.get('old_values') or {}).get(name)} for c in e.get('changes') or []]})
        if len(out) >= 20:
            break
    return jsonify({'changes': out})


# ------------------------------------------------------------------ metrics
_RANGES = {'30m': 1800, '1h': 3600, '4h': 4 * 3600, '6h': 6 * 3600, '12h': 12 * 3600, '24h': 86400, '48h': 2 * 86400,
           '3d': 3 * 86400, '7d': 7 * 86400, '30d': 30 * 86400}
_MAX_POINTS = 1500


def _granularity(span):
    """?step= (seconds; the time granularity) checked against the range: (step or None, error response)."""
    raw = request.args.get('step')
    if not raw or raw == 'auto':
        return None, None
    try:
        step = int(raw)
    except ValueError:
        return None, _fail('The granularity is a number of seconds.', 422, 'step')
    if step < 60:
        return None, _fail('The finest granularity is 1 minute.', 422, 'step')
    if span / step > _MAX_POINTS:
        return None, _fail(f'That granularity gives more than {_MAX_POINTS} points for this range: choose a larger one.', 422, 'step')
    return step, None


@bp.get('/metrics/settings')
@auth.login_required
def metrics_settings():
    """How metrics are collected and where they are kept (always on the machine that runs the portal)."""
    return jsonify({'settings': metrics_collector.settings(), 'storage': metrics_store.info(), 'ranges': list(_RANGES), 'catalog': metrics.CATALOG})


# ---------------------------------------------------------------- alerts (metric thresholds, like Grafana / a cloud portal)
def _scope_label(scope):
    if scope == '*':
        return 'All servers'
    if scope.startswith('group:'):
        g = next((x for x in server_groups.listing() if x['id'] == scope[6:]), None)
        return f'Group: {g["name"]}' if g else 'A deleted group'
    return scope


def _alert_rule_view(rule, contacts_by_id=None):
    m = metrics.BY_KEY.get(rule['metric'], {})
    contacts_by_id = contacts_by_id if contacts_by_id is not None else {c['id']: c for c in notify.contacts()}
    c = contacts_by_id.get(rule.get('contact') or '')
    return {**rule, 'metric_label': m.get('label', rule['metric']), 'metric_group': m.get('group', ''), 'unit': m.get('unit', ''),
            'families': m.get('families'), 'severity_label': alerts.SEVERITIES.get(rule['severity'], ''), 'condition': alerts._condition(rule),
            'scope_label': _scope_label(rule.get('server', '*')), 'contact_name': c['name'] if c else '', 'for_minutes': rule.get('for_minutes', 0)}


def _may_manage_rule(server_name):
    if server_name == '*' or str(server_name).startswith('group:'):
        user = auth.current_user()
        return bool(user and user['access'].can('alerts.manage'))
    s = _find(server_name)
    return bool(s and _may('alerts.manage', s))


def _may_manage_alerting():
    """Contact points, policies and the email server serve every server: a fleet-wide permission of its own."""
    user = auth.current_user()
    return bool(user and user['access'].can('notifications.manage'))


@bp.get('/alerts')
@auth.login_required
def list_alerts():
    """Fired and resolved alerts of the servers the person may see, newest first. ?state=fired|resolved ?server=<name>.
    Conditions that hold but are still in their pending period come as `pending`."""
    visible = {s['name'] for s in _all_servers() if _may('view', s)}
    if request.args.get('server'):
        visible &= {request.args['server']}
    try:
        limit = min(1000, max(1, int(request.args.get('limit') or 200)))
    except ValueError:
        return _fail('limit is a number.', 422, 'limit')
    items = alerts.listing(visible, request.args.get('state'), limit, since=_time_range()[0])
    firing = len(alerts.listing(visible, 'fired', 1000))
    return jsonify({'alerts': items, 'firing': firing, 'pending': alerts.pending(visible)})


@bp.post('/alerts/<alert_id>/acknowledge')
@auth.login_required
def acknowledge_alert(alert_id):
    row = next((a for a in alerts.listing(None, None, 5000) if a['id'] == alert_id), None)
    if not row:
        return _fail('No such alert.', 404)
    s = _find(row['server'])
    if not (s and _may('alerts.respond', s)):
        return auth.denied('alerts.respond', row['server'])
    alerts.acknowledge(alert_id, session.get('username'))
    audit({'user': session.get('username'), 'type': 'alert_acknowledged', 'hosts': [row['server']], 'status': 'success',
           'rule': row['rule_name']})
    return jsonify({'ok': True})


@bp.get('/alert-rules')
@auth.login_required
def list_alert_rules():
    """The rules of the servers the person may see (rules for every server or a group are always listed). ?server=<name>
    lists the rules that watch that server, with their state on it."""
    servers = [s for s in _all_servers() if _may('view', s)]
    visible = {s['name'] for s in servers}
    only = request.args.get('server')
    items = [r for r in alerts.rules() if r.get('server', '*') == '*' or r['server'].startswith('group:') or r['server'] in visible]
    if only:
        items = [r for r in items if alerts.applies(r, only)]
    firing = {(a['rule_id'], a['server']) for a in alerts.listing(visible, 'fired', 1000)}
    waiting = {(a['rule_id'], a['server']) for a in alerts.pending(visible)}
    by_id = {c['id']: c for c in notify.contacts()}
    out = [{**_alert_rule_view(r, by_id), 'firing': sorted(sv for rid, sv in firing if rid == r['id']),
            'pending': sorted(sv for rid, sv in waiting if rid == r['id']),
            'may_manage': _may_manage_rule(r.get('server', '*'))} for r in items]
    return jsonify({'rules': out, 'severities': alerts.SEVERITIES, 'windows': list(alerts.WINDOWS), 'pending_options': list(alerts.PENDING),
                    'aggregations': list(alerts.AGGREGATIONS), 'recommended': alerts.RECOMMENDED, 'may_manage_fleet': _may_manage_rule('*'),
                    'contacts': [{'id': c['id'], 'name': c['name'], 'type_label': notify.TYPES.get(c['type'], {}).get('label', c['type'])} for c in by_id.values()],
                    'groups': [{'id': g['id'], 'name': g['name'], 'servers': g['servers']} for g in server_groups.listing()]})


def _rule_from_request(existing=None):
    body = {**(existing or {}), **(request.get_json(silent=True) or {})}
    try:
        rule = alerts.check_rule(body, {s['name'] for s in _all_servers()})
    except alerts.RuleError as exc:
        return None, _fail(exc.message, 422, exc.field)
    if not _may_manage_rule(rule['server']):
        return None, auth.denied('alerts.manage', None if rule['server'] == '*' or rule['server'].startswith('group:') else rule['server'])
    return rule, None


def _rule_hosts(rule):
    scope = rule.get('server', '*')
    return [] if scope == '*' else sorted(alerts.group_members(scope[6:])) if scope.startswith('group:') else [scope]


@bp.post('/alert-rules')
@auth.login_required
def create_alert_rule():
    rule, err = _rule_from_request()
    if err:
        return err
    rule = alerts.add_rule(rule, session.get('username'))
    audit({'user': session.get('username'), 'type': 'alert_rule_created', 'hosts': _rule_hosts(rule),
           'status': 'success', 'rule': rule['name'], 'condition': alerts._condition(rule)})
    return jsonify({'rule': _alert_rule_view(rule)}), 201


@bp.put('/alert-rules/<rule_id>')
@auth.login_required
def change_alert_rule(rule_id):
    old = next((r for r in alerts.rules() if r['id'] == rule_id), None)
    if not old:
        return _fail('No such rule.', 404)
    if not _may_manage_rule(old.get('server', '*')):
        return auth.denied('alerts.manage', None)
    rule, err = _rule_from_request(old)
    if err:
        return err
    new = alerts.update_rule(rule_id, rule)
    diff = [{'field': k.replace('_', ' '), 'old': str(old.get(k)), 'new': str(new.get(k))}
            for k in ('name', 'server', 'metric', 'aggregation', 'operator', 'threshold', 'window_minutes', 'for_minutes', 'severity', 'enabled', 'contact')
            if old.get(k) != new.get(k)]
    audit({'user': session.get('username'), 'type': 'alert_rule_changed', 'hosts': _rule_hosts(new),
           'status': 'success', 'rule': new['name'], 'diff': diff})
    return jsonify({'rule': _alert_rule_view(new)})


@bp.delete('/alert-rules/<rule_id>')
@auth.login_required
def remove_alert_rule(rule_id):
    old = next((r for r in alerts.rules() if r['id'] == rule_id), None)
    if not old:
        return _fail('No such rule.', 404)
    if not _may_manage_rule(old.get('server', '*')):
        return auth.denied('alerts.manage', None)
    alerts.delete_rule(rule_id)
    audit({'user': session.get('username'), 'type': 'alert_rule_deleted', 'hosts': _rule_hosts(old),
           'status': 'success', 'rule': old['name'], 'condition': alerts._condition(old)})
    return '', 204


@bp.post('/alert-rules/<rule_id>/test')
@auth.login_required
def test_alert_rule(rule_id):
    """Sends a test message to every contact point this rule's alerts would reach (nothing fires)."""
    rule = next((r for r in alerts.rules() if r['id'] == rule_id), None)
    if not rule:
        return _fail('No such rule.', 404)
    if not _may_manage_rule(rule.get('server', '*')):
        return auth.denied('alerts.manage', None)
    sample = {'id': 'test', 'rule_id': rule['id'], 'rule_name': rule['name'], 'server': (_rule_hosts(rule) or ['any server'])[0],
              'metric': rule['metric'], 'severity': rule['severity'], 'condition': alerts._condition(rule), 'value': rule['threshold']}
    first = _find(sample['server'])
    targets = notify.route(sample, rule, alerts._info(sample['server'], first['engine'].get('id') if first else None))
    by_id = {c['id']: c for c in notify.contacts()}
    contacts = [by_id[cid] for cid, _ in targets if cid in by_id]
    if not contacts:
        return _fail('No contact point receives this rule\'s alerts. Choose one in the rule, or set the notification policies.', 422, 'contact')
    failed = []
    for c in {c['id']: c for c in contacts}.values():
        try:
            notify.test_contact(c)
        except notify.NotifyError as exc:
            failed.append(f'{c["name"]}: {exc.message}')
    if failed:
        return _fail('Not every contact point could be reached. ' + ' '.join(failed), 502)
    return jsonify({'ok': True, 'sent_to': [c['name'] for c in contacts]})


# contact points --------------------------------------------------------------------------------------------
def _contact_types():
    return [{'type': k, 'label': v['label'], 'fields': [{'key': f[0], 'label': f[1], 'kind': f[2], 'required': f[3], 'hint': f[4]} for f in v['fields']]}
            for k, v in notify.TYPES.items()]


def _contact_users(cid):
    pol = notify.policies()
    out = ['Default policy'] if cid in pol['default']['contacts'] else []
    out += [r['name'] for r in pol['routes'] if cid in r['contacts']]
    out += [f'rule "{r["name"]}"' for r in alerts.rules() if r.get('contact') == cid]
    return out


@bp.get('/alert-contacts')
@auth.login_required
def list_alert_contacts():
    return jsonify({'contacts': [{**notify.public_contact(c), 'used_by': _contact_users(c['id'])} for c in sorted(notify.contacts(), key=lambda c: c['name'].lower())],
                    'types': _contact_types(), 'smtp': notify.smtp_settings(), 'may_manage': _may_manage_alerting()})


def _contact_save(contact_id=None):
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    try:
        c = notify.save_contact(request.get_json(silent=True) or {}, session.get('username'), contact_id)
    except notify.NotifyError as exc:
        return _fail(exc.message, 422, exc.field)
    except LookupError as exc:
        return _fail(str(exc), 404)
    audit({'user': session.get('username'), 'type': 'alert_contact_changed' if contact_id else 'alert_contact_created', 'hosts': [], 'status': 'success',
           'contact': c['name'], 'kind': notify.TYPES[c['type']]['label']})
    return jsonify({'contact': notify.public_contact(c)}), 200 if contact_id else 201


@bp.post('/alert-contacts')
@auth.login_required
def create_alert_contact():
    return _contact_save()


@bp.put('/alert-contacts/<cid>')
@auth.login_required
def change_alert_contact(cid):
    return _contact_save(cid)


@bp.delete('/alert-contacts/<cid>')
@auth.login_required
def delete_alert_contact(cid):
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    rules_using = [r['name'] for r in alerts.rules() if r.get('contact') == cid]
    if rules_using:
        return _fail(f'Rules send to this contact point: {", ".join(rules_using)}. Change them first.', 409)
    try:
        c = notify.delete_contact(cid)
    except LookupError as exc:
        return _fail(str(exc), 404)
    except notify.NotifyError as exc:
        return _fail(exc.message, 409)
    audit({'user': session.get('username'), 'type': 'alert_contact_deleted', 'hosts': [], 'status': 'success', 'contact': c['name']})
    return '', 204


@bp.post('/alert-contacts/test')
@auth.login_required
def test_alert_contact():
    """Sends a test message: to a saved contact point ({id}), or to one being filled in ({name, type, settings}) - the
    stored secrets of {id} are used for what the form leaves empty."""
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    body = request.get_json(silent=True) or {}
    old = next((c for c in notify.contacts() if c['id'] == body.get('id')), None)
    if body.get('id') and not old:
        return _fail('This contact point does not exist (any more).', 404)
    try:
        if body.get('type'):
            name, kind, settings, secret, _ = notify.check_contact({**body, 'name': body.get('name') or 'test'}, old)
            sealed = dict(old.get('sealed') or {}) if old and old['type'] == kind else {}
            sealed.update({k: credstore.get_store().seal(v) for k, v in secret.items()})
            contact = {'id': 'test', 'name': name, 'type': kind, 'settings': settings, 'sealed': sealed}
        else:
            contact = old
        notify.test_contact(contact)
    except notify.NotifyError as exc:
        return _fail(f'The test message could not be sent: {exc.message}', 422 if exc.field else 502, exc.field)
    return jsonify({'ok': True})


@bp.put('/alert-smtp')
@auth.login_required
def save_alert_smtp():
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    try:
        smtp = notify.save_smtp(request.get_json(silent=True) or {}, session.get('username'))
    except notify.NotifyError as exc:
        return _fail(exc.message, 422, exc.field)
    audit({'user': session.get('username'), 'type': 'alert_email_server_changed', 'hosts': [], 'status': 'success', 'host': smtp['host']})
    return jsonify({'smtp': smtp})


@bp.post('/alert-smtp/test')
@auth.login_required
def test_alert_smtp():
    """A test email through the saved email server, to the person who asks (their account's address)."""
    from . import users
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    me = session.get('username')
    to = users.address(me)
    if not to:
        return _fail('Your account has no email address to send the test to. Add one under My account.', 422)
    try:
        notify.send_email(to, 'FleetWarden: test email', f'This test was sent by {me} from the portal. '
                          'Email works: password reset links, invitations and alerts by email will arrive.\n')
    except notify.NotifyError as exc:
        audit({'user': me, 'type': 'alert_email_test', 'hosts': [], 'status': 'failed', 'error': exc.message})
        return _fail(exc.message[:1].upper() + exc.message[1:], 502)
    audit({'user': me, 'type': 'alert_email_test', 'hosts': [], 'status': 'success', 'to': to})
    return jsonify({'to': to})


# notification policies -------------------------------------------------------------------------------------
@bp.get('/alert-policies')
@auth.login_required
def get_alert_policies():
    return jsonify({'policies': notify.policies(), 'may_manage': _may_manage_alerting(),
                    'contacts': [{'id': c['id'], 'name': c['name'], 'type_label': notify.TYPES.get(c['type'], {}).get('label', c['type'])} for c in notify.contacts()],
                    'groups': [{'id': g['id'], 'name': g['name']} for g in server_groups.listing()],
                    'servers': sorted(s['name'] for s in _all_servers() if _may('view', s)),
                    'engines': [{'id': e['id'], 'name': e['name']} for e in catalog.public_catalog()['engines']],
                    'rules': [{'id': r['id'], 'name': r['name']} for r in alerts.rules()], 'severities': alerts.SEVERITIES})


@bp.put('/alert-policies')
@auth.login_required
def save_alert_policies():
    if not _may_manage_alerting():
        return auth.denied('notifications.manage', None)
    try:
        pol = notify.save_policies(request.get_json(silent=True) or {}, session.get('username'))
    except notify.NotifyError as exc:
        return _fail(exc.message, 422, exc.field)
    audit({'user': session.get('username'), 'type': 'alert_policies_changed', 'hosts': [], 'status': 'success', 'policies': len(pol['routes'])})
    return jsonify({'policies': pol})


# silences --------------------------------------------------------------------------------------------------
@bp.get('/alert-silences')
@auth.login_required
def list_alert_silences():
    visible = {s['name'] for s in _all_servers() if _may('view', s)}
    names = {r['id']: r['name'] for r in alerts.rules()}
    items = [{**x, 'rule_names': [names.get(r, 'a deleted rule') for r in x['rules']]} for x in notify.silences()
             if not x['servers'] or set(x['servers']) & visible]
    user = auth.current_user()
    return jsonify({'silences': items, 'may_manage': bool(user and user['access'].can('alerts.respond'))})


def _may_silence(servers):
    if not servers:                                   # every server
        user = auth.current_user()
        return bool(user and user['access'].can('alerts.respond'))
    return all((s := _find(n)) and _may('alerts.respond', s) for n in servers)


@bp.post('/alert-silences')
@auth.login_required
def create_alert_silence():
    body = request.get_json(silent=True) or {}
    servers = [str(x) for x in body.get('servers') or [] if str(x).strip()]
    if not _may_silence(servers):
        return auth.denied('alerts.respond', None)
    try:
        sil = notify.add_silence(body, session.get('username'), {s['name'] for s in _all_servers()}, {r['id'] for r in alerts.rules()})
    except notify.NotifyError as exc:
        return _fail(exc.message, 422, exc.field)
    audit({'user': session.get('username'), 'type': 'alert_silence_created', 'hosts': sil['servers'], 'status': 'success',
           'until': time.strftime('%Y-%m-%d %H:%M', time.localtime(sil['ends'])), 'comment': sil['comment']})
    return jsonify({'silence': sil}), 201


@bp.delete('/alert-silences/<sid>')
@auth.login_required
def end_alert_silence(sid):
    sil = next((x for x in notify.silences(True) if x['id'] == sid), None)
    if not sil:
        return _fail('This silence does not exist (any more).', 404)
    if not _may_silence(sil['servers']):
        return auth.denied('alerts.respond', None)
    notify.end_silence(sid, session.get('username'))
    audit({'user': session.get('username'), 'type': 'alert_silence_ended', 'hosts': sil['servers'], 'status': 'success', 'comment': sil['comment']})
    return '', 204


@bp.get('/servers/<name>/metrics')
@on_server('view')
def server_metrics(name):
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    family = server['engine'].get('family') or ''
    catalog_ = metrics.catalog_for(family)
    agg = request.args.get('agg') or 'avg'
    if agg not in ('avg', 'min', 'max', 'sum'):
        return _fail('Aggregation is avg, min, max or sum.', 422, 'agg')
    until = int(time.time())
    if request.args.get('since'):                     # a custom range (seconds since 1970), at most 30 days
        try:
            since, until = int(request.args['since']), int(request.args.get('until') or until)
        except ValueError:
            return _fail('since and until are times in seconds.', 422, 'since')
        if not 0 < until - since <= 31 * 86400:
            return _fail('Choose a range of up to 30 days, with the start before the end.', 422, 'since')
        span = until - since
    else:
        span = _RANGES.get(request.args.get('range') or '1h')
        if span is None:
            return _fail('Unknown time range. Use one of: ' + ', '.join(_RANGES) + '.', 422, 'range')
    known = {m['key'] for m in catalog_}
    wanted = [k for k in (request.args.get('metrics') or '').split(',') if k] or sorted(known)
    unknown = [k for k in wanted if k not in known]
    if unknown:
        return _fail(f'Unknown metric: {unknown[0]}.', 422, 'metrics')
    grain, err = _granularity(span)
    if err:
        return err
    data, step = metrics_store.series(name, wanted, until - span, until, points=max(1, span // grain) if grain else 240, agg=agg)
    return jsonify({'catalog': catalog_, 'series': data, 'latest': metrics_store.latest(name, max_age=600),
                    'range': {'since': until - span, 'until': until, 'step': step},
                    'needs_password': server['health'].get('needs') == 'service',
                    'collection': {**metrics_collector.settings(), 'status': metrics_collector.status(name), 'included': server['enabled']}})


@bp.get('/servers/<name>/monitoring-settings')
@on_server('view')
def get_monitoring_settings(name):
    """How this server is monitored: its own choices, the fleet's defaults, and what is kept for it."""
    own = metrics_collector.overrides().get(name) or {}
    return jsonify({'own': own, 'effective': {**metrics_collector.for_server(name), **dbload.for_server(name)},
                    'fleet': {**metrics_collector.settings(), 'load_sampling': dbload.settings()['enabled'], 'load_every': dbload.settings()['every']},
                    'stored': metrics_store.server_info(name), 'may_change': _may('servers.edit', _find(name)),
                    'may_change_fleet': bool(auth.current_user() and auth.current_user()['access'].can('settings.manage'))})


@bp.put('/servers/<name>/monitoring-settings')
@on_server('servers.edit')
def put_monitoring_settings(name):
    """recording: 'fleet' | 'on' | 'off'; retention_days: 'fleet' or 1-730."""
    body = request.get_json(silent=True) or {}
    rec = body.get('recording', 'fleet')
    if rec not in ('fleet', 'on', 'off'):
        return _fail('Recording is fleet, on or off.', 422, 'recording')
    ret = body.get('retention_days', 'fleet')
    if ret not in ('fleet', None, ''):
        try:
            ret = int(ret)
        except (TypeError, ValueError):
            return _fail('Keep the metrics for 1 to 730 days.', 422, 'retention_days')
        if not 1 <= ret <= 730:
            return _fail('Keep the metrics for 1 to 730 days.', 422, 'retention_days')
    else:
        ret = None
    sampling = body.get('load_sampling', (metrics_collector.overrides().get(name) or {}).get('load_sampling', 'fleet'))   # left out: kept
    if sampling not in ('fleet', 'on', 'off'):
        return _fail('Database load sampling is fleet, on or off.', 422, 'load_sampling')
    before = metrics_collector.overrides().get(name) or {}
    after = metrics_collector.set_overrides(name, None if rec == 'fleet' else rec, ret, None if sampling == 'fleet' else sampling)
    show = lambda v, unit='': 'default for all servers' if v is None else f'{v}{unit}'  # noqa: E731
    diff = [{'field': f, 'old': show(before.get(k), u), 'new': show(after.get(k), u)}
            for f, k, u in (('Record metrics', 'recording', ''), ('Keep metrics', 'retention_days', ' days'), ('Sample database load', 'load_sampling', ''))
            if before.get(k) != after.get(k)]
    if diff:
        audit({'user': session.get('username'), 'type': 'monitoring_settings_changed', 'hosts': [name], 'status': 'success', 'diff': diff})
    return get_monitoring_settings(name=name)


@bp.post('/servers/<name>/metrics/collect')
@on_server('view')
def collect_metrics_now(name):
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    return jsonify({'status': metrics_collector.collect_server(server, record=True)})       # asked for: always stored


# --------------------------------------------------------- live, read-only views
def _view_fetchers(server):
    """How each kept view is read from the server (each opens its own connection)."""
    def parameters(t, ctx):
        rows, from_file = ops.read_parameters(t, ctx)
        if not from_file and server['engine'].get('id') in ('postgresql', 'mysql'):
            # the running server says which saved changes still wait for a restart: that wins over what was remembered
            reconcile_pending(server['name'], [r['name'] for r in rows if r.get('pending_restart')],
                              {r['name']: {'old': r['value'], 'new': r.get('file_value')} for r in rows if r.get('pending_restart')})
        return {'parameters': rows, 'from_file': from_file}
    return {'databases': ops.databases, 'networking': ops.networking, 'parameters': parameters}


def _not_reachable(server, exc):
    """A read could not even connect: remember it, so every other page answers at once instead of waiting again."""
    record_check(server['name'], 'unreachable', 'unknown', exc.text[:400], diagnosis.diagnose(exc.text, server['connection'], _diag_context(server)))


def _read_view(server, fetch_fn):
    """Reads one view from the server; a failed connection marks the server as not reachable."""
    try:
        return _on_server(server, fetch_fn)
    except transport.TransportError as exc:
        _not_reachable(server, exc)
        raise


def _unreachable_answer(server):
    """The last check could not reach the server: say so now, with its reason, instead of trying and timing out."""
    hl = server['health']
    when = time.strftime('%H:%M', time.localtime(server['checked_at'])) if server.get('checked_at') else ''
    text = f'The server could not be reached{" at " + when if when else ""}: {hl.get("detail") or "no answer"}'
    return _fail(text, 503, diagnosis_=hl.get('diagnosis'))


def _other_cluster_block(server):
    """When the last check found that another cluster answers on this entry's port (e.g. 16 and 17 set to the same
    port, 17 holds it, this entry is 16): nothing read from there belongs to this entry. -> error response or None."""
    conflict = server.get('conflict') or ''
    if 'is answered by another cluster' in conflict:
        return _fail(conflict, 409)
    return None


def _kept(name, kind, needs_password=True):
    """The kept view of a server, answered at once and marked with its time, while a fresh read from the server
    starts in the background: every open reads again, so nothing old is ever shown as current.
    ?peek=1 only reports the state (for polling, starts nothing). ?refresh=1 reads now and answers when done.
    Returns (body, None) or (None, error)."""
    server = _find(name)
    if server is None:
        return None, _fail(f'Server "{name}" does not exist.', 404)
    blocked = _other_cluster_block(server)
    if blocked:
        return None, blocked
    fetch_fn = _view_fetchers(server)[kind]
    snap = snapshots.get(name, kind)
    if snap and request.args.get('refresh') != '1':
        refreshing = snapshots.refreshing(name, kind)
        blocked = needs_password and _needs_secret(server, ops.Context(server), 'service')
        down = server['status'] == 'unreachable'
        if (request.args.get('peek') != '1' and not refreshing and server['enabled'] and not blocked and not down
                and metrics_collector.background_allowed()):
            refreshing = snapshots.refresh_in_background(name, kind, lambda: _read_view(server, fetch_fn))
        failed = snapshots.failure(name, kind)
        return {'data': snap['data'], 'as_of': snap['at'], 'refreshing': bool(refreshing),
                'refresh_error': failed['error'] if failed and failed['at'] > snap['at'] and not refreshing else
                ('The password needed to read this is not saved.' if blocked else
                 f'The server could not be reached: {server["health"].get("detail") or "no answer"}' if down and not refreshing else None)}, None
    if not server['enabled']:
        return None, _fail('The server is excluded from fleet operations. Include it first.', 409)
    if needs_password:
        missing = _needs_secret(server, ops.Context(server), 'service')
        if missing:
            return None, missing
    if request.args.get('refresh') != '1':
        if server['status'] == 'unreachable' and not snapshots.refreshing(name, kind):
            return None, _unreachable_answer(server)
        if snapshots.refreshing(name, kind):            # already being read (the server page started it): wait for that
            return {'data': None, 'as_of': None, 'refreshing': True, 'refresh_error': None, 'pending': True}, None
        failed = snapshots.failure(name, kind)
        if request.args.get('peek') == '1' and failed:  # that first read failed: say why, the page offers Try again
            return None, _error_response(server, ops.OpError(failed['error']))
    try:
        data = _read_view(server, fetch_fn)
    except (transport.TransportError, ops.OpError) as exc:
        return None, _error_response(server, exc)
    except credstore.StoreCorrupt as exc:
        return None, _fail(str(exc), 500)
    snapshots.put(name, kind, data)
    if server['status'] == 'unreachable' and metrics_collector.background_allowed():
        metrics_collector.check_soon(name, _find)       # it answered again: bring its status up to date
    return {'data': data, 'as_of': time.time(), 'refreshing': False, 'refresh_error': None}, None


@bp.post('/servers/<name>/views/warm')
@on_server('view')
def warm_views(name):
    """Opening a server starts reading its Databases, Networking and Server parameters in the background, so
    those pages are ready (or already being read) when they are clicked. Nothing is read twice at the same time."""
    server = _find(name)
    if not server['enabled'] or server['status'] == 'unreachable':
        return jsonify({'started': []})
    if _needs_secret(server, ops.Context(server), 'service'):
        return jsonify({'started': []})
    fetchers = _view_fetchers(server)
    started = []
    for kind in ('databases', 'parameters', 'networking'):
        if kind == 'parameters' and not server['capabilities'].get('parameters_view'):
            continue
        snap = snapshots.get(name, kind)
        if snap and time.time() - snap['at'] < 60:      # just read: opening the page itself reads again anyway
            continue
        if snapshots.refresh_in_background(name, kind, lambda f=fetchers[kind]: _read_view(server, f)):
            started.append(kind)
    return jsonify({'started': started})


def _live(name, fn):
    """Runs a read-only operation on the server and returns (data, None) or (None, error response)."""
    server = _find(name)
    if server is None:
        return None, _fail(f'Server "{name}" does not exist.', 404)
    if not server['enabled']:
        return None, _fail('The server is excluded from fleet operations. Include it first.', 409)
    missing = _needs_secret(server, ops.Context(server), 'service')
    if missing:
        return None, missing
    try:
        return _on_server(server, fn), None
    except (transport.TransportError, ops.OpError) as exc:
        return None, _error_response(server, exc)
    except credstore.StoreCorrupt as exc:
        return None, _fail(str(exc), 500)


@bp.get('/servers/<name>/databases')
@on_server('view')
def server_databases(name):
    body, err = _kept(name, 'databases')
    return err or jsonify({'databases': body['data'], 'as_of': body['as_of'], 'refreshing': body['refreshing'], 'refresh_error': body['refresh_error'],
                           'pending': body.get('pending', False)})


@bp.get('/servers/<name>/networking')
@on_server('view')
def server_networking(name):
    body, err = _kept(name, 'networking')
    return err or jsonify({'networking': body['data'], 'as_of': body['as_of'], 'refreshing': body['refreshing'], 'refresh_error': body['refresh_error'],
                           'pending': body.get('pending', False)})


@bp.get('/servers/<name>/networking/rules')
@on_server('view')
def server_access_rules(name):
    """PostgreSQL: the rules of pg_hba.conf as the server reads them (for editing), with any line it cannot use."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    if server['engine'].get('family') != 'postgresql':
        return _fail('Only PostgreSQL has pg_hba.conf.', 422)
    data, err = _live(name, lambda t, ctx: ops.read_hba_rules(t, ctx))
    if err:
        return err
    path, rules, errors = data
    return jsonify({'path': path, 'rules': rules, 'errors': errors, 'based_on': [ops.hba_rule_text(r) for r in rules]})


def _network_change(name, action, work_fn, audit_extra):
    """Runs a change of who may connect as an operation: blocked while in conflict, audited with before and after."""
    server = _find(name)
    if not server['enabled']:
        return _fail('The server is excluded from fleet operations. Include it first.', 409)
    if _conflict_block(server):
        return _conflict_block(server)
    if not _may('network.change', server):
        return auth.denied('network.change', name)
    missing = _needs_secret(server, ops.Context(server), 'service')
    if missing:
        return missing
    user, outcome = session.get('username'), {}

    def work(log):
        outcome.update(_on_server(server, lambda t, c: work_fn(t, c, log)) or {})
        snapshots.forget(name)                               # the Networking page reads it again

    def done(job):
        audit({'user': user, 'type': 'network_access', 'action': action, 'hosts': [name], 'status': 'success', **audit_extra, **outcome})

    def failed(job):
        audit({'user': user, 'type': 'network_access', 'action': action, 'hosts': [name], 'status': 'failed', **audit_extra,
               'error': (job.get('error_summary') or '')[:300]})
    try:
        job_id = jobs.start('network', [name], work, action=action, user=user, on_success=done, on_failure=failed)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id), server)}), 202


@bp.put('/servers/<name>/networking/rules')
@on_server('view')
def change_access_rules(name):
    """PostgreSQL: replaces the rules of pg_hba.conf (checked, reloaded, rolled back when anything is wrong)."""
    body = request.get_json(silent=True) or {}
    try:
        rules = ops.check_hba_rules(body.get('rules'))
    except ops.OpError as exc:
        return _fail(exc.text, 422, 'rules')
    based_on = body.get('based_on')

    def work(t, c, log):
        before, after = ops.set_hba_rules(t, c, rules, based_on, log)
        b, a = [ops.hba_rule_text(r) for r in before], [ops.hba_rule_text(r) for r in after]
        return {'removed': [x for x in b if x not in a][:50], 'added': [x for x in a if x not in b][:50],
                'reordered': sorted(b) == sorted(a) and b != a}
    return _network_change(name, 'rules', work, {})


@bp.put('/servers/<name>/networking/account-host')
@on_server('view')
def change_account_host(name):
    """MySQL / MariaDB: where one account may connect from (RENAME USER; renamed back when the portal cannot sign in)."""
    body = request.get_json(silent=True) or {}
    account, old, new = (str(body.get(k) or '').strip() for k in ('user', 'old_host', 'new_host'))
    if not account or not old or not new:
        return _fail('Name the account, its host now and the new host.', 422)
    return _network_change(name, 'account_host', lambda t, c, log: ops.set_account_host(t, c, account, old, new, log),
                           {'account': account, 'old_host': old, 'new_host': new})


@bp.get('/servers/<name>/query-insight')
@on_server('queries.read')
def query_insight(name):
    """Top statements (by total time, average time, executions or rows) and what runs now. Reads only."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    order = request.args.get('order') or 'total'
    if order not in queryinsight.ORDERS:
        return _fail('Order by total, mean, calls or rows.', 422, 'order')

    def read(t, ctx):
        st = queryinsight.status(t, ctx)
        top = queryinsight.top(t, ctx, order) if st['available'] else []
        return {'status': st, 'top': top, 'running': queryinsight.running(t, ctx), 'orders': queryinsight.ORDERS, 'order': order}
    data, err = _live(name, read)
    return err or jsonify(data)


@bp.get('/servers/<name>/db-load')
@on_server('queries.read')
def db_load(name):
    """Database load (average active sessions) over a time range, cut by waits, statements, users, clients or
    databases, and the top contributors of one of those. From the portal's own samples: nothing is asked of the server.
    ?since=&until= (seconds) or ?hours=; group=wait|sql|user|host|database; top=sql|wait|user|host|database;
    filter_<dimension>=<key> narrows both (e.g. the load of one statement, by wait)."""
    if _find(name) is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    now = time.time()
    try:
        if request.args.get('since'):
            since, until = float(request.args['since']), float(request.args.get('until') or now)
        else:
            hours = float(request.args.get('hours') or 1)
            since, until = now - hours * 3600, now
    except ValueError:
        return _fail('since, until and hours are numbers.', 422)
    if not 0 < until - since <= 31 * 86400:
        return _fail('Choose a range of up to 31 days.', 422)
    grain, err = _granularity(until - since)
    if err:
        return err
    group = request.args.get('group') or 'wait'
    topdim = request.args.get('top') or 'sql'
    if group not in dbload.DIMENSIONS or topdim not in dbload.DIMENSIONS:
        return _fail('Group by wait, sql, user, host or database.', 422)
    filters = {d: request.args[f'filter_{d}'] for d in dbload.DIMENSIONS if f'filter_{d}' in request.args}
    return jsonify({'since': since, 'until': until, 'load': dbload.load(name, since, until, group, filters=filters, step=grain),
                    'top': dbload.top_items(name, since, until, topdim, filters=filters), 'top_by': topdim, 'filters': filters,
                    'dimensions': dbload.DIMENSIONS, 'sampling': {**dbload.for_server(name), 'status': dbload.status(name), 'stored': dbload.info(name)}})


@bp.get('/servers/<name>/server-logs')
@on_server('logs.read')
def list_server_logs(name):
    """The database's log files on the server from the last N days (N: this server's setting, or ?days=)."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    try:
        days = int(request.args.get('days') or metrics_collector.log_days(name))
    except ValueError:
        return _fail('days is a number.', 422, 'days')
    if not 1 <= days <= 90:
        return _fail('Choose 1 to 90 days.', 422, 'days')
    data, err = _live(name, lambda t, ctx: serverlogs.files(t, ctx, days))
    if err:
        return err
    return jsonify({**data, 'days': days, 'saved_days': metrics_collector.log_days(name), 'may_change': _may('servers.edit', server)})


@bp.put('/servers/<name>/server-logs/settings')
@on_server('servers.edit')
def set_server_logs_days(name):
    body = request.get_json(silent=True) or {}
    try:
        days = int(body.get('days'))
    except (TypeError, ValueError):
        return _fail('Choose 1 to 90 days.', 422, 'days')
    if not 1 <= days <= 90:
        return _fail('Choose 1 to 90 days.', 422, 'days')
    old = metrics_collector.log_days(name)
    metrics_collector.set_log_days(name, days)
    if old != days:
        audit({'user': session.get('username'), 'type': 'monitoring_settings_changed', 'hosts': [name], 'status': 'success',
               'diff': [{'field': 'Server log files listed', 'old': f'{old} days', 'new': f'{days} days'}]})
    return jsonify({'days': days})


@bp.get('/servers/<name>/server-logs/download')
@on_server('logs.read')
def download_server_log(name):
    """One log file, fetched from the server through the portal (compressed on the way)."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    folder, fname = request.args.get('folder') or '', request.args.get('name') or ''
    days = metrics_collector.log_days(name)
    try:
        days = max(days, int(request.args.get('days') or days))
    except ValueError:
        pass
    data, err = _live(name, lambda t, ctx: serverlogs.fetch(t, ctx, folder, fname, days))
    if err:
        return err
    audit({'user': session.get('username'), 'type': 'server_log_downloaded', 'hosts': [name], 'status': 'success', 'file': fname})
    return Response(data, mimetype='application/gzip' if fname.endswith('.gz') else 'text/plain',
                    headers={'Content-Disposition': f'attachment; filename="{name}-{fname}"', 'Cache-Control': 'no-store'})


@bp.post('/servers/<name>/diagnose')
@on_server('view')
def diagnose_server(name):
    """Diagnose and solve problems: every common problem checked, findings with what to do and where."""
    server = _find(name)
    missing = _needs_secret(server, ops.Context(server), 'service') if server['enabled'] else None
    if missing:
        return missing
    result = diagnose.run(server, lambda: transport.open_for_server(server))
    audit({'user': session.get('username'), 'type': 'diagnose', 'hosts': [name], 'status': 'success',
           'found': {k: v for k, v in result['counts'].items() if k != 'ok'}})
    return jsonify(result)


@bp.get('/servers/<name>/troubleshoot/<section>')
@on_server('view')
def troubleshoot_section(name, section):
    """A live part of a troubleshooting guide (long transactions, blocking, waits, connections, settings, vacuum...)."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    if section not in troubleshoot.SECTIONS:
        return _fail('Unknown section: ' + ', '.join(troubleshoot.SECTIONS) + '.', 404)
    data, err = _live(name, lambda t, ctx: troubleshoot.read(t, ctx, section))
    return err or jsonify({'section': section, 'data': data, 'at': time.time()})


@bp.get('/servers/<name>/tuning')
@on_server('view')
def server_tuning(name):
    """Performance tuning: a read-only review (sessions, vacuum / purge, indexes, configuration, write path, memory,
    instrumentation) with what to change and why."""
    server = _find(name)
    blocked = _other_cluster_block(server)
    if blocked:
        return blocked
    data, err = _live(name, lambda t, ctx: tuning.review(t, ctx))
    return err or jsonify({**data, 'at': time.time()})


@bp.post('/servers/<name>/query-insight/extension')
@on_server('params.change')
def query_insight_extension(name):
    """PostgreSQL: CREATE EXTENSION pg_stat_statements in the default database (the library must be loaded already)."""
    server = _find(name)
    if _conflict_block(server):
        return _conflict_block(server)
    if server['engine'].get('family') != 'postgresql':
        return _fail('Only PostgreSQL uses an extension for this.', 422)
    try:
        _on_server(server, lambda t, c: queryinsight.create_extension(t, c))
    except (ops.OpError, transport.TransportError) as exc:
        return _error_response(server, exc, 502, 'The extension could not be created.')
    audit({'user': session.get('username'), 'type': 'query_stats_enabled', 'hosts': [name], 'status': 'success'})
    return jsonify({'ok': True})


@bp.get('/servers/<name>/logs')
@on_server('logs.read')
def server_logs(name):
    try:
        lines = max(10, min(int(request.args.get('lines') or 200), 5000))
        since = int(request.args['since']) if request.args.get('since') else None
        until = int(request.args.get('until') or time.time()) if since else None
    except ValueError:
        return _fail('lines, since and until are numbers.', 422, 'lines')
    if since and not 0 < until - since <= 31 * 86400:
        return _fail('Choose a range of up to 31 days, with the start before the end.', 422, 'since')
    data, err = _live(name, lambda t, ctx: ops.server_logs(t, ctx, lines, since, until))
    if err:
        return err
    server = _find(name)
    family = server['engine'].get('family') or 'postgresql'
    settings = data.get('settings') or {}
    entries = logparse.parse(data['lines'], family, data.get('format') or 'stderr', settings.get('log_line_prefix'))
    if data.get('window'):
        entries = logparse.in_window(entries, data['window'])
        data['read_lines'], data['capped'] = len(data['lines']), len(data['lines']) >= ops.LOG_RANGE_CAP
        data['lines'] = []                                   # the parsed entries are what the page shows
    data['truncated'] = len(entries) > 5000
    data['entries'] = entries[-5000:]
    if request.args.get('templates'):
        data['templates'] = logparse.templates(entries)
    data['recording'] = logparse.recording(settings) if family == 'postgresql' else []
    return jsonify({'logs': data})


@bp.get('/servers/<name>/connect')
@on_server('view')
def server_connect(name):
    """Ready-to-copy ways to reach this server and its database. Never contains a password."""
    server = _find(name)
    if server is None:
        return _fail(f'Server "{name}" does not exist.', 404)
    s = {**server['inherited'], **server['settings']}
    profile = engines.get(server['engine']['id']) if server['engine'].get('known') else None
    host = server['address'] or server['name']
    family = profile['family'] if profile else ''
    db_port = s.get('port') or (profile['default_port'] if profile else '')
    database = s.get('default_database') or (profile['client']['default_database'] if profile else '')
    os_user = profile['client']['os_user'] if profile else ''
    client = 'psql' if family == 'postgresql' else ('mariadb' if server['engine']['id'] == 'mariadb' else 'mysql')
    items = []
    method = server['connection']
    if method in ('ssh', 'ssh_password'):
        user = s.get('ssh_user') or ''
        if method == 'ssh_password' and s.get('ssh_credential'):
            cred = credstore.get_store().find(s['ssh_credential'])
            user = (cred or {}).get('username') or user
        cmd = 'ssh'
        if s.get('ssh_port') and str(s['ssh_port']) != '22':
            cmd += f' -p {s["ssh_port"]}'
        if s.get('ssh_jump'):
            cmd += f' -J {s["ssh_jump"]}'
        if method == 'ssh' and s.get('ssh_key'):
            cmd += f' -i "{s["ssh_key"]}"'
        cmd += f' {user + "@" if user else ""}{host}'
        items.append({'group': 'Server', 'title': 'Open a terminal on the server', 'description': 'Run this from a machine that can reach the server.', 'value': cmd})
        if s.get('privilege_method', 'sudo') == 'sudo':
            local = f'sudo -u {os_user} {client}' if family == 'postgresql' else f'sudo {client}'
        else:
            local = f'su - {os_user} -c {client}' if family == 'postgresql' else f'su - -c {client}'
        items.append({'group': 'Server', 'title': 'Open the database client on the server', 'description': 'After signing in to the server.', 'value': local})
    elif method in ('docker', 'podman'):
        items.append({'group': 'Server', 'title': 'Open a shell in the container', 'description': 'Run this on the machine that runs the portal.', 'value': f'{method} exec -it {host} sh'})
        items.append({'group': 'Server', 'title': 'Open the database client in the container', 'description': '',
                      'value': f'{method} exec -it {host} {client} -U {os_user}' if family == 'postgresql' else f'{method} exec -it {host} {client} -u root -p'})
    elif method == 'kubernetes':
        ns = f' -n {s["namespace"]}' if s.get('namespace') else ''
        items.append({'group': 'Server', 'title': 'Open a shell in the pod', 'description': 'Uses your current kubectl context.', 'value': f'kubectl exec -it{ns} {host} -- sh'})
    remote = method in ('ssh', 'ssh_password')      # a container name is not an address an application can use
    if remote and family == 'postgresql':
        items += [
            {'group': 'Applications', 'title': 'psql', 'description': 'From another machine. The database must accept connections from it (see Networking).',
             'value': f'psql "host={host} port={db_port} dbname={database} user=<user> sslmode=prefer"'},
            {'group': 'Applications', 'title': 'Connection URI', 'description': 'For most drivers and tools.', 'value': f'postgresql://<user>:<password>@{host}:{db_port}/{database}'},
            {'group': 'Applications', 'title': 'JDBC', 'description': 'For Java applications.', 'value': f'jdbc:postgresql://{host}:{db_port}/{database}?user=<user>&password=<password>'},
        ]
    elif remote and family:
        items += [
            {'group': 'Applications', 'title': client, 'description': 'From another machine. The account must be allowed to connect from it (see Networking).',
             'value': f'{client} -h {host} -P {db_port} -u <user> -p {database}'},
            {'group': 'Applications', 'title': 'Connection URI', 'description': 'For most drivers and tools.', 'value': f'mysql://<user>:<password>@{host}:{db_port}/{database}'},
            {'group': 'Applications', 'title': 'JDBC', 'description': 'For Java applications.', 'value': f'jdbc:{"mariadb" if server["engine"]["id"] == "mariadb" else "mysql"}://{host}:{db_port}/{database}?user=<user>&password=<password>'},
        ]
    return jsonify({'connect': {'host': host, 'port': str(db_port), 'database': database, 'items': items}})


# ---------------------------------------------------------- check before saving
@bp.post('/servers/probe')
@auth.requires(('servers.add', 'servers.edit'), anywhere=True)
def probe_server():
    """Connects with what the create form holds (nothing is saved, typed passwords stay in memory for this
    request) and reports what is on the server: can it be reached, does switching account work, and where the
    database is: port, data folder, programs, how it is run, and every instance when there are several."""
    body = request.get_json(silent=True) or {}
    name = (body.get('name') or 'new-server').strip() or 'new-server'
    temp, settings = {}, dict(body.get('settings') or {})
    login = body.get('login') if isinstance(body.get('login'), dict) else None
    if login and body.get('connection') == 'ssh_password':
        temp['__typed_login__'] = {'kind': 'ssh_password', 'username': str(login.get('username') or '').strip(), 'password': str(login.get('password') or '')}
        settings['ssh_credential'] = '__typed_login__'
    typed = body.get('passwords') if isinstance(body.get('passwords'), dict) else {}
    for which, key in (('account', 'service_credential'), ('root', 'privilege_credential')):
        if typed.get(which):
            temp[f'__typed_{which}__'] = {'kind': 'privilege_password', 'password': str(typed[which])}
            settings[key] = f'__typed_{which}__'
    if body.get('key_passphrase'):
        temp['__typed_passphrase__'] = {'kind': 'privilege_password', 'password': str(body['key_passphrase'])}
        settings['ssh_key_passphrase'] = '__typed_passphrase__'
    logins = body.get('db_logins') if isinstance(body.get('db_logins'), dict) else {}
    for which, key in (('admin', 'db_credential'), ('reader', 'reader_credential')):
        e = logins.get(which)
        if isinstance(e, dict) and str(e.get('username') or '').strip() and e.get('password'):
            temp[f'__typed_db_{which}__'] = {'kind': 'database_login', 'username': str(e['username']).strip(), 'password': str(e['password'])}
            settings[key] = f'__typed_db_{which}__'
    with credstore.temporary(temp):
        try:
            host_vars = _vars_from_body({**body, 'settings': settings})
        except catalog.ValidationError as exc:
            return _fail(exc.message, 422, exc.field)
        fleet = (_load().to_dict()['groups'].get(_group_name(), {}) or {}).get('group_vars') or {}
        names = {**_credential_names(), **{k: k for k in temp}}
        server = _server_view({'name': name, 'enabled': True, 'vars': host_vars}, fleet, {}, {}, names)
        if not server['engine'].get('known'):
            return _fail('Choose the database engine first.', 422, 'engine')
        ctx = ops.Context(server)
        out = {'reach': None, 'privilege': None, 'detected': {}, 'diagnosis': None, 'plan': None}
        try:
            with transport.open_for_server(server, connect_timeout=10) as t:
                t.check(timeout=20)
                out['reach'] = {'ok': True}
                can_query = metrics.needs_password(server, ctx) is False
                if can_query:
                    r = ctx.as_service(t, 'whoami', timeout=30)
                    ok = r.rc == 0 and r.out.strip() == ctx.service_user
                    out['privilege'] = {'ok': ok, 'detail': '' if ok else (r.text or f'Could not become {ctx.service_user}.')}
                    if not ok:
                        out['diagnosis'] = diagnosis.diagnose(out['privilege']['detail'], server['connection'], _diag_context(server))
                        can_query = False
                found = ops.detect(t, ctx, can_query=can_query)
                out['detected'] = found
                if not ctx.settings.get('db_credential'):
                    out['signin'] = {'ok': None, 'detail': 'Enter the database user and password, then check again.', 'diagnosis': None}
                elif can_query and found.get('instances') and not found.get('ambiguous'):
                    for key, as_reader in (('signin', False), ('reader', True)):
                        if as_reader and not ctx.settings.get('reader_credential'):
                            continue
                        ok, msg = ops.sign_in_check(t, ctx, as_reader=as_reader)
                        out[key] = {'ok': ok, 'detail': msg,
                                    'diagnosis': None if ok else diagnosis.diagnose(msg, server['connection'], _diag_context(server), ('database', 'privilege', 'host', 'portal'))}
                try:
                    out['services'] = ops.database_services(t, ctx)
                except (ops.OpError, transport.TransportError):
                    out['services'] = []
                if not found.get('ambiguous'):
                    try:
                        plan = ops.find_service_plan(t, ctx)
                        out['plan'] = {'unit': plan['unit'], 'running': bool(plan['pid'])}
                    except (ops.OpError, transport.TransportError):
                        pass
                if t.name == 'ssh' and server['engine'].get('family') == 'postgresql':
                    try:                                  # backups: the server's own pg_dump, streamed here over SSH
                        bk = ops.backup_check(t, ctx)
                        if bk['signin'] and not bk['signin']['ok']:
                            bk['signin']['diagnosis'] = diagnosis.diagnose(bk['signin']['detail'], server['connection'], _diag_context(server), ('database', 'host', 'portal'))
                        out['backups'] = bk
                    except (ops.OpError, transport.TransportError) as exc:
                        out['backups'] = {'tool': {'ok': False, 'detail': exc.text[:300]}, 'signin': None}
        except (transport.TransportError, ops.OpError) as exc:
            text = getattr(exc, 'text', str(exc))
            stage = 'reach' if out['reach'] is None else 'privilege'
            out[stage] = {'ok': False, 'detail': text}
            out['diagnosis'] = diagnosis.diagnose(text, server['connection'], _diag_context(server))
    return jsonify({'probe': out})


# --------------------------------------------------------------------- SQL reader
@bp.get('/sql/targets')
@auth.requires('sql.read', anywhere=True)
def sql_targets():
    """Every server the reader can use, grouped by engine."""
    groups = {}
    for s in _all_servers():
        if not s['engine'].get('known') or not _may('sql.read', s):
            continue
        g = groups.setdefault(s['engine']['id'], {'engine': s['engine']['id'], 'name': s['engine']['name'], 'servers': []})
        g['servers'].append({'name': s['name'], 'version': s['version'], 'status': s['status'], 'enabled': s['enabled'],
                             'available': s['enabled'] and bool(s['capabilities'].get('sql_query'))})
    out = sorted(groups.values(), key=lambda g: g['name'])
    for g in out:
        g['servers'].sort(key=lambda x: x['name'].lower())
    return jsonify({'groups': out})


def _sql_servers(names):
    wanted = [str(n) for n in (names or [])]
    by_name = {s['name']: s for s in _all_servers() if _may('sql.read', s)}
    missing = [n for n in wanted if n not in by_name]
    if missing:
        raise sqlrunner.RunError(f'Unknown server: {missing[0]}.', 'servers')
    excluded = [n for n in wanted if not by_name[n]['enabled']]
    if excluded:
        raise sqlrunner.RunError(f'{excluded[0]} is excluded from fleet operations.', 'servers')
    return [by_name[n] for n in wanted]


@bp.post('/sql/databases')
@auth.requires('sql.read', anywhere=True)
def sql_databases():
    """The databases of the chosen servers that match the filter, read live (servers in parallel)."""
    body = request.get_json(silent=True) or {}
    try:
        servers = _sql_servers(body.get('servers'))
        held = next((x for x in servers if _other_cluster_block(x)), None)
        if held:
            raise sqlrunner.RunError(f'{held["name"]}: ' + held['health']['detail'], 'servers')
    except sqlrunner.RunError as exc:
        return _fail(exc.message, 422, exc.field)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(servers)))) as pool:
        results = list(pool.map(lambda s: (s['name'], sqlrunner.list_databases(s, body.get('filter') or '')), servers))
    return jsonify({'servers': [{'name': n, **r} for n, r in results]})


@bp.post('/sql/runs')
@auth.requires('sql.read', anywhere=True)
def sql_start():
    body = request.get_json(silent=True) or {}
    try:
        servers = _sql_servers(body.get('servers'))
        selection = body.get('databases') or {}
        if not isinstance(selection, dict):
            raise sqlrunner.RunError('databases must be an object of server name to database names.', 'databases')
        selection = {k: [str(d) for d in v] for k, v in selection.items() if isinstance(v, list) and v}
        options = {'timeout_s': max(5, min(int(body.get('timeout_s') or 60), 600)),
                   'max_rows': max(1, min(int(body.get('max_rows') or 10000), 100000)),
                   'filter': str(body.get('filter') or '')[:500]}
        run = sqlrunner.start(session.get('username'), body.get('sql') or '', servers, selection, options)
    except sqlrunner.RunError as exc:
        return _fail(exc.message, 422, exc.field)
    except (TypeError, ValueError):
        return _fail('The time limit and row limit must be numbers.', 422, 'limits')
    audit({'user': session.get('username'), 'type': 'sql_reader', 'hosts': [s['name'] for s in servers], 'status': 'success',
           'sql': (body.get('sql') or '')[:500], 'run': run.id})
    return jsonify({'run': run.view()}), 202


@bp.get('/sql/runs/<run_id>')
@auth.requires('sql.read', anywhere=True)
def sql_status(run_id):
    run = sqlrunner.get(run_id)
    if run is None or not (run.user == session.get('username') or auth.access().can('activity.read')):
        return _fail('This run no longer exists (results are kept for 24 hours).', 404)
    try:
        since = max(0, int(request.args.get('since') or 0))
    except ValueError:
        since = 0
    return jsonify({'run': run.view(since)})


@bp.post('/sql/runs/<run_id>/stop')
@auth.requires('sql.read', anywhere=True)
def sql_stop(run_id):
    run = sqlrunner.get(run_id)
    if run is None or not (run.user == session.get('username') or auth.access().can('activity.read')):
        return _fail('This run no longer exists.', 404)
    run.stop.set()
    run.note('warn', f'Stop requested by {session.get("username")}: databases already started finish, nothing new starts.')
    return jsonify({'run': run.view()})


@bp.get('/sql/runs/<run_id>/csv')
@auth.requires('sql.read', anywhere=True)
def sql_csv(run_id):
    from flask import Response, stream_with_context
    run = sqlrunner.get(run_id)
    if run is None or not (run.user == session.get('username') or auth.access().can('activity.read')):
        return _fail('This run no longer exists (results are kept for 24 hours).', 404)
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', (request.args.get('name') or '').strip())[:100] or f'query_result_{time.strftime("%Y%m%d_%H%M%S")}'
    if not name.lower().endswith('.csv'):
        name += '.csv'
    with_server, with_db = request.args.get('server', '1') != '0', request.args.get('database', '1') != '0'
    return Response(stream_with_context(sqlrunner.csv_chunks(run, with_server, with_db)), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{name}"'})


# =============================================================== fleet operations: many servers at once
# Every fleet operation works on a list of servers chosen in the portal (the selection, or a saved group). Each server
# is checked first (may this person do it, is the server included, free of conflicts, has its passwords...): the ones
# that cannot take part are listed with the reason and left out. A run is one operation in Notifications, with one
# line per step prefixed "[server]"; servers run one at a time (stopping at the first failure, if asked) or all at once.
FLEET_ACTIONS = ('start', 'stop', 'restart', 'reload', 'health')
_FLEET_PARALLEL = 8


def _fleet_targets(body):
    """The servers named in the request that this person may see: (list, error response)."""
    names = body.get('servers')
    if not isinstance(names, list) or not names:
        return None, _fail('Choose at least one server.', 422, 'servers')
    if len(names) > 500:
        return None, _fail('Choose at most 500 servers at a time.', 422, 'servers')
    known = {s['name']: s for s in _all_servers()}
    out = []
    for n in dict.fromkeys(str(x) for x in names):
        s = known.get(n)
        if s is None or not _may('view', s):
            return None, _fail(f'Server "{n}" does not exist.', 404, 'servers')
        out.append(s)
    return out, None


def _fleet_run(targets, one, mode, stop_on_failure, log):
    """Runs one(server, log) on every target and logs one result line per server. Raises OpError when any failed."""
    results = {}
    lock = threading.Lock()

    def run(s):
        name = s['name']

        def slog(line):
            log(f'[{name}] {line}')
        slog('Started')
        try:
            one(s, slog)
            with lock:
                results[name] = None
            slog('Finished')
        except (transport.TransportError, ops.OpError) as exc:
            text = (getattr(exc, 'text', None) or str(exc)).strip()[:400]
            with lock:
                results[name] = text
            slog(f'Failed: {text}')
        except Exception as exc:  # noqa: BLE001 - one server never stops the others
            with lock:
                results[name] = f'Unexpected error: {exc}'[:400]
            slog(f'Failed: unexpected error: {exc}')
    if mode == 'parallel':
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(_FLEET_PARALLEL, len(targets))) as pool:
            list(pool.map(run, targets))
    else:
        for s in targets:
            if stop_on_failure and any(v is not None for v in results.values()):
                log(f'[{s["name"]}] Not run: stopped after a failure')
                continue
            run(s)
    failed = [n for n, v in results.items() if v is not None]
    skipped = len(targets) - len(results)
    log(f'Summary: {len(results) - len(failed)} finished, {len(failed)} failed' + (f', {skipped} not run' if skipped else '') + '.')
    if failed:
        raise ops.OpError(f'{len(failed)} of {len(targets)} server(s) failed: ' + '; '.join(f'{n}: {results[n][:120]}' for n in failed[:5]))


def _fleet_mode(body):
    mode = body.get('mode') or 'rolling'
    if mode not in ('rolling', 'parallel'):
        return None, _fail('Run one at a time (rolling) or all at once (parallel).', 422, 'mode')
    return mode, None


def _action_blocker(server, action):
    if action == 'health':
        return None if server['enabled'] else 'Excluded from fleet operations.'
    if not _may('fleet.operate', server):
        return 'You may not include this server in fleet operations.'
    return _control_blocker(server, action)


@bp.get('/fleet/groups')
@auth.login_required
def fleet_groups():
    seen = {s['name'] for s in _visible_servers()}
    return jsonify({'groups': [{**g, 'servers': [s for s in g['servers'] if s in seen]} for g in server_groups.listing()],
                    'may_change': bool(auth.current_user() and auth.current_user()['access'].can('groups.manage'))})


@bp.post('/fleet/groups')
@auth.requires('groups.manage')
def create_fleet_group():
    body = request.get_json(silent=True) or {}
    try:
        g = server_groups.create(body.get('name'), body.get('servers'), session.get('username'))
    except ValueError as exc:
        return _fail(str(exc), 422, 'name')
    audit({'user': session.get('username'), 'type': 'group_saved', 'hosts': [], 'status': 'success', 'group': g['name'], 'servers': g['servers']})
    return jsonify({'group': g}), 201


@bp.put('/fleet/groups/<group_id>')
@auth.requires('groups.manage')
def update_fleet_group(group_id):
    body = request.get_json(silent=True) or {}
    try:
        g = server_groups.update(group_id, body.get('name'), body.get('servers'), session.get('username'))
    except LookupError as exc:
        return _fail(str(exc), 404)
    except ValueError as exc:
        return _fail(str(exc), 422, 'name')
    audit({'user': session.get('username'), 'type': 'group_saved', 'hosts': [], 'status': 'success', 'group': g['name'], 'servers': g['servers']})
    return jsonify({'group': g})


# ---- saved views of the fleet Board (filters, grouping, layout), shared by everyone
def _may_manage():
    u = auth.current_user()
    return bool(u and u['access'].can('groups.manage'))


@bp.get('/fleet/views')
@auth.login_required
def fleet_views():
    return jsonify({'views': board_views.listing(), 'user': session.get('username'), 'may_manage': _may_manage()})


@bp.post('/fleet/views')
@auth.login_required
def create_fleet_view():
    body = request.get_json(silent=True) or {}
    try:
        v = board_views.create(body.get('name'), body.get('spec'), session.get('username'))
    except ValueError as exc:
        return _fail(str(exc), 422, 'name')
    audit({'user': session.get('username'), 'type': 'view_saved', 'hosts': [], 'status': 'success', 'view': v['name']})
    return jsonify({'view': v}), 201


@bp.put('/fleet/views/<view_id>')
@auth.login_required
def update_fleet_view(view_id):
    body = request.get_json(silent=True) or {}
    try:
        v = board_views.update(view_id, body.get('name'), body.get('spec'), session.get('username'), _may_manage())
    except LookupError as exc:
        return _fail(str(exc), 404)
    except PermissionError as exc:
        return _fail(str(exc), 403)
    except ValueError as exc:
        return _fail(str(exc), 422, 'name')
    audit({'user': session.get('username'), 'type': 'view_saved', 'hosts': [], 'status': 'success', 'view': v['name']})
    return jsonify({'view': v})


@bp.delete('/fleet/views/<view_id>')
@auth.login_required
def delete_fleet_view(view_id):
    try:
        board_views.delete(view_id, session.get('username'), _may_manage())
    except LookupError as exc:
        return _fail(str(exc), 404)
    except PermissionError as exc:
        return _fail(str(exc), 403)
    audit({'user': session.get('username'), 'type': 'view_deleted', 'hosts': [], 'status': 'success', 'view': view_id})
    return '', 204


@bp.delete('/fleet/groups/<group_id>')
@auth.requires('groups.manage')
def delete_fleet_group(group_id):
    try:
        server_groups.delete(group_id)
    except LookupError as exc:
        return _fail(str(exc), 404)
    audit({'user': session.get('username'), 'type': 'group_deleted', 'hosts': [], 'status': 'success', 'group': group_id})
    return '', 204


@bp.post('/fleet/actions/preview')
@auth.login_required
def fleet_action_preview():
    """Which of the servers can take part in the action, and why the others cannot. Changes nothing."""
    body = request.get_json(silent=True) or {}
    action = body.get('action')
    if action not in FLEET_ACTIONS:
        return _fail('Choose start, stop, restart, reload or health.', 422, 'action')
    targets, err = _fleet_targets(body)
    if err:
        return err
    return jsonify({'servers': [{'name': s['name'], 'engine': s['engine']['name'], 'version': s['version'], 'status': s['status'],
                                 'reason': _action_blocker(s, action)} for s in targets]})


@bp.post('/fleet/actions')
@auth.login_required
def fleet_action():
    """Start / stop / restart / reload / check the health of many servers, as one operation."""
    body = request.get_json(silent=True) or {}
    action = body.get('action')
    if action not in FLEET_ACTIONS:
        return _fail('Choose start, stop, restart, reload or health.', 422, 'action')
    targets, err = _fleet_targets(body)
    if err:
        return err
    mode, err = _fleet_mode(body)
    if err:
        return err
    ready = [s for s in targets if not _action_blocker(s, action)]
    if not ready:
        return _fail('None of the chosen servers can take part (see the reasons in the preview).', 409)
    user = session.get('username')
    left_out = [(s['name'], _action_blocker(s, action)) for s in targets if s not in ready]

    def one(server, log):
        if action == 'health':
            st = metrics_collector.collect_server(server)
            db = (get_health().get(server['name']) or {}).get('database')
            log('Reachable; database ' + {'up': 'running', 'stopped': 'stopped', 'down': 'not answering'}.get(db, 'not checked') if st.get('ok')
                else f'Not reachable: {st.get("error") or "no answer"}')
            if not st.get('ok'):
                raise ops.OpError(st.get('error') or 'Not reachable.')
            return
        try:
            _control_run(server, action, user, log)
            clear_pending_for_hosts([server['name']], action)
            audit({'user': user, 'type': 'control', 'action': action, 'hosts': [server['name']], 'status': 'success', 'via': 'group'})
        except (ops.OpError, transport.TransportError) as exc:
            audit({'user': user, 'type': 'control', 'action': action, 'hosts': [server['name']], 'status': 'failed', 'via': 'group',
                   'error': (getattr(exc, 'text', None) or str(exc))[:300]})
            raise

    def work(log):
        word = {'health': 'Health check'}.get(action, action.capitalize())
        log(f'{word} of {len(ready)} server(s), {"one at a time" if mode == "rolling" else "all at once"}.')
        for n, why in left_out:
            log(f'[{n}] Left out: {why}')
        _fleet_run(ready, one, mode, bool(body.get('stop_on_failure', True)), log)
    try:
        job_id = jobs.start('fleet', [s['name'] for s in ready], work, action=action, user=user, exclusive=action != 'health')
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id)), 'left_out': [{'name': n, 'reason': r} for n, r in left_out]}), 202


def _fleet_parameters(server, fresh):
    """(rows, as_of) of one server's parameters: kept from the last read, or read now."""
    snap = snapshots.get(server['name'], 'parameters')
    if snap and not fresh and (snap.get('data') or {}).get('parameters'):
        return snap['data']['parameters'], snap['at']
    data = _read_view(server, _view_fetchers(server)['parameters'])
    snapshots.put(server['name'], 'parameters', data)
    return data.get('parameters') or [], time.time()


def _param_reader_blocker(server):
    if not server['enabled']:
        return 'Excluded from fleet operations.'
    if not server['capabilities'].get('parameters_view'):
        return f'Parameters of {server["engine"]["name"]} are not available.'
    if server.get('conflict'):
        return 'In conflict: resolve it on its Overview first.'
    return None


@bp.post('/fleet/parameters/compare')
@auth.login_required
def fleet_parameters_compare():
    """The parameters of many servers side by side: {'servers': [...], 'families': {family: [{'name', ..., 'values'}]}}.
    fresh=true reads every server now; otherwise the values kept from the last read are used where there are any."""
    body = request.get_json(silent=True) or {}
    targets, err = _fleet_targets(body)
    if err:
        return err
    fresh = bool(body.get('fresh'))
    found = {}

    def read(s):
        why = _param_reader_blocker(s) or (_needs_secret(s, ops.Context(s), 'service') and 'A password it needs is not saved.')
        if why:
            return s['name'], None, None, why
        try:
            rows, at = _fleet_parameters(s, fresh)
            return s['name'], rows, at, None
        except (transport.TransportError, ops.OpError) as exc:
            return s['name'], None, None, (getattr(exc, 'text', None) or str(exc))[:300]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(_FLEET_PARALLEL, len(targets))) as pool:
        for name, rows, at, why in pool.map(read, targets):
            found[name] = (rows, at, why)
    servers, families = [], {}
    for s in targets:
        rows, at, why = found[s['name']]
        fam = s['engine'].get('family') or s['engine'].get('id')
        servers.append({'name': s['name'], 'engine': s['engine']['name'], 'family': fam, 'version': s['version'], 'as_of': at, 'error': why})
        if rows is None:
            continue
        table = families.setdefault(fam, {})
        for r in rows:
            p = table.setdefault(r['name'], {'name': r['name'], 'category': r.get('category') or '', 'unit': r.get('unit') or '',
                                             'description': r.get('description') or '', 'apply': r.get('apply') or '', 'values': {}, 'sources': {},
                                             # what a new value must look like (the change form checks it before anything is sent)
                                             'vartype': r.get('vartype') or '', 'enumvals': r.get('enumvals') or [],
                                             'min_val': r.get('min_val') or '', 'max_val': r.get('max_val') or '', 'default': r.get('default') or ''})
            p['values'][s['name']] = r.get('value')
            p['sources'][s['name']] = r.get('source') or ''
    out = {}
    for fam, table in families.items():
        names = [x['name'] for x in servers if x['family'] == fam and not x['error']]
        rows = []
        for p in sorted(table.values(), key=lambda x: x['name']):
            vals = [p['values'].get(n) for n in names]
            p['differs'] = len({str(v) for v in vals}) > 1          # also when it is missing on some server
            rows.append(p)
        out[fam] = rows
    return jsonify({'servers': servers, 'families': out})


def _clean_params(params):
    """{name: value} checked like the single-server change: (clean, error response)."""
    if not isinstance(params, dict) or not params:
        return None, _fail('Choose at least one parameter to change.', 422, 'params')
    if len(params) > 50:
        return None, _fail('Change at most 50 parameters at a time.', 422, 'params')
    clean = {}
    for key, value in params.items():
        text = str(value).strip()
        if not _PARAM_NAME_RE.match(key):
            return None, _fail(f'"{key}" is not a valid parameter name.', 422, key)
        if text == '' or len(text) > 1000 or any(ord(c) < 32 for c in text):
            return None, _fail(f'The value of "{key}" must be 1-1000 characters on a single line.', 422, key)
        clean[key] = text
    return clean, None


def _param_change_blocker(server, apply):
    if not _may('fleet.operate', server):
        return 'You may not include this server in fleet operations.'
    if not _may('params.change', server):
        return 'You may not change the parameters of this server.'
    if apply == 'restart' and not _may('db.control', server):
        return 'You may not restart this database.'
    if not server['enabled']:
        return 'Excluded from fleet operations.'
    if server.get('conflict'):
        return 'In conflict: resolve it on its Overview first.'
    if not server['capabilities'].get('parameters_set'):
        return f'Parameters of {server["engine"]["name"]} cannot be changed from the portal yet.'
    if server['status'] == 'unreachable':
        return 'Did not answer its last health check.'
    if _needs_secret(server, ops.Context(server), 'service'):
        return 'A password it needs is not saved (Properties, Permissions).'
    return None


def _value_problem(row, value):
    """Why `value` does not fit the parameter on this server (from its own type and limits), or None."""
    vt = row.get('vartype') or ''
    if vt == 'enum' and row.get('enumvals') and value not in row['enumvals']:
        return f'must be one of {", ".join(row["enumvals"][:8])}'
    if vt == 'bool' and value.lower() not in ('on', 'off', 'true', 'false', 'yes', 'no', '1', '0'):
        return 'must be on or off'
    if vt in ('integer', 'real') and re.fullmatch(r'-?\d+(\.\d+)?', value):
        try:
            v = float(value)
            if row.get('min_val') not in ('', None) and v < float(row['min_val']):
                return f'must be at least {row["min_val"]}'
            if row.get('max_val') not in ('', None) and v > float(row['max_val']):
                return f'must be at most {row["max_val"]}'
        except ValueError:
            pass
    return None


@bp.post('/fleet/parameters/preview')
@auth.login_required
def fleet_parameters_preview():
    """Per server: can it take the change, each parameter's value now -> new, and how it applies (reload or restart).
    From the values kept from the last read (read now where there are none). Changes nothing."""
    body = request.get_json(silent=True) or {}
    targets, err = _fleet_targets(body)
    if err:
        return err
    clean, err = _clean_params(body.get('params'))
    if err:
        return err
    apply = body.get('apply') or 'reload'
    out = []

    def one(s):
        why = _param_change_blocker(s, apply)
        rows = {}
        if not why:
            try:
                rows = {r['name']: r for r in _fleet_parameters(s, False)[0]}
            except (transport.TransportError, ops.OpError) as exc:
                why = (getattr(exc, 'text', None) or str(exc))[:300]
        changes = []
        for k, v in clean.items():
            r = rows.get(k)
            changes.append({'name': k, 'now': r.get('value') if r else None, 'unit': (r or {}).get('unit') or '', 'new': v, 'known': bool(r) if rows else None,
                            'apply': (r or {}).get('apply') or '', 'same': bool(r) and str(r.get('value')) == v,
                            'problem': _value_problem(r, v) if r else ('not a parameter of this server' if rows else None)})
        if not why and rows and any(c['problem'] for c in changes):
            why = '; '.join(f'{c["name"]} {c["problem"]}' for c in changes if c['problem'])
        return {'name': s['name'], 'engine': s['engine']['name'], 'version': s['version'], 'reason': why, 'changes': changes}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(_FLEET_PARALLEL, len(targets))) as pool:
        out = list(pool.map(one, targets))
    return jsonify({'servers': out, 'apply': apply})


@bp.post('/fleet/parameters/changes')
@auth.login_required
def fleet_parameters_change():
    """The same parameter values on many servers, applied as asked (none | reload | restart), one at a time or all
    at once. Each server goes through the same safe path as a single change: backup, checked file, put back on failure."""
    body = request.get_json(silent=True) or {}
    targets, err = _fleet_targets(body)
    if err:
        return err
    clean, err = _clean_params(body.get('params'))
    if err:
        return err
    apply = body.get('apply') or 'reload'
    if apply not in ('none', 'reload', 'restart'):
        return _fail('apply must be none, reload or restart.', 422, 'apply')
    mode, err = _fleet_mode(body)
    if err:
        return err
    ready = [s for s in targets if not _param_change_blocker(s, apply)]
    if not ready:
        return _fail('None of the chosen servers can take the change (see the reasons in the preview).', 409)
    left_out = [(s['name'], _param_change_blocker(s, apply)) for s in targets if s not in ready]
    user = session.get('username')

    def one(server, log):
        name = server['name']
        snap = snapshots.get(name, 'parameters')
        now = {r['name']: r.get('value') for r in ((snap or {}).get('data') or {}).get('parameters') or []}
        old = {k: now.get(k) for k in clean}
        try:
            outcome = _param_change_run(server, clean, apply, old, user, log)
            if outcome.get('restart'):
                log('Waits for a restart: ' + ', '.join(outcome['restart']))
            audit({'user': user, 'type': 'set_params', 'hosts': [name], 'status': 'success', 'applied': apply, 'via': 'group',
                   'waits_for_restart': outcome.get('restart') or [],
                   'changes': [{'name': k, 'new_value': v, 'old_values': {name: old.get(k)} if old.get(k) is not None else {}} for k, v in clean.items()]})
        except (ops.OpError, transport.TransportError) as exc:
            audit({'user': user, 'type': 'set_params', 'hosts': [name], 'status': 'failed', 'via': 'group',
                   'changes': [{'name': k, 'new_value': v} for k, v in clean.items()], 'error': (getattr(exc, 'text', None) or str(exc))[:300]})
            raise

    def work(log):
        log(f'Setting {", ".join(f"{k} = {v}" for k, v in clean.items())} on {len(ready)} server(s), '
            f'{"one at a time" if mode == "rolling" else "all at once"}; then {"nothing (applied later)" if apply == "none" else apply}.')
        for n, why in left_out:
            log(f'[{n}] Left out: {why}')
        _fleet_run(ready, one, mode, bool(body.get('stop_on_failure', True)), log)
    try:
        job_id = jobs.start('fleet', [s['name'] for s in ready], work, action='params', user=user)
    except RuntimeError as exc:
        return _fail(str(exc), 409)
    return jsonify({'operation': _operation_view(get_job(job_id)), 'left_out': [{'name': n, 'reason': r} for n, r in left_out]}), 202
