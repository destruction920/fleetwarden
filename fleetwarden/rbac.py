"""
Who may do what in the portal (least privilege).

A person holds one or more *grants*. A grant is a role (a named set of permissions) on a scope:
all servers, a list of servers, or every server carrying a tag (name=value). What a person may do on a
server is the union of the permissions of every grant that covers that server. Changes take effect on
the next request: nothing is cached in the login session.

Permissions are about the portal, not the database: the portal still signs in to each server with the
accounts saved for that server. Somebody without "Start and stop the database" simply cannot ask the
portal to do it.

Built-in roles cannot be changed or removed. Custom roles live in <runtime>/roles.json.
"""
import json
import logging
import os
import re
import threading

from . import config

logger = logging.getLogger(__name__)

# The order is the order the page shows them in; "group" makes the headings. "fleet_only": it only takes effect when
# the role is given on all servers (it is about the portal or the fleet as a whole, not one server).
PERMISSIONS = [
    # --- looking
    {'id': 'view', 'group': 'See', 'label': 'View servers',
     'description': 'See servers, their status, metrics, parameters, databases, networking, backups and upgrades. Every role includes it.'},
    {'id': 'logs.read', 'group': 'See', 'label': 'Read logs',
     'description': 'Read the database logs and the server logs, and download them. Logs can hold queries and data.'},
    {'id': 'queries.read', 'group': 'See', 'label': 'See queries',
     'description': 'Query performance and what runs right now, with the text of the queries.'},
    {'id': 'sql.read', 'group': 'See', 'label': 'Run read-only SQL',
     'description': 'Use the SQL reader: read-only queries in read-only sessions, results and CSV download.'},
    # --- changing one server
    {'id': 'params.change', 'group': 'Change a server', 'label': 'Change parameters',
     'description': 'Edit the database configuration and reload it. A change that needs a restart also needs "Start and stop the database".'},
    {'id': 'network.change', 'group': 'Change a server', 'label': 'Change who can connect',
     'description': 'PostgreSQL access rules (pg_hba.conf) and the hosts MySQL / MariaDB accounts may connect from.'},
    {'id': 'db.control', 'group': 'Change a server', 'label': 'Start and stop the database',
     'description': 'Start, stop, restart and reload the database. Never the machine itself.'},
    {'id': 'backups.run', 'group': 'Change a server', 'label': 'Take backups',
     'description': 'Take backups and check them.'},
    {'id': 'backups.delete', 'group': 'Change a server', 'label': 'Delete backups',
     'description': 'Delete backups the portal took.'},
    {'id': 'upgrade.run', 'group': 'Change a server', 'label': 'Upgrade the database',
     'description': 'Refresh package lists, install database updates and run upgrades (minor and major). The database restarts during an upgrade.'},
    {'id': 'servers.edit', 'group': 'Change a server', 'label': 'Edit server settings',
     'description': 'Change a server\'s connection, tags, saved passwords, monitoring and log settings, and its read-only SQL account.'},
    {'id': 'servers.delete', 'group': 'Change a server', 'label': 'Remove servers',
     'description': 'Remove servers from the portal (the database itself is not touched).'},
    # --- the fleet
    {'id': 'fleet.operate', 'group': 'Fleet', 'label': 'Run fleet operations',
     'description': 'Act on many servers at once in Fleet mode: start, stop, restart, reload or check them together, and change a parameter on all of them. '
                    'Each server still needs the permission for the action itself.'},
    {'id': 'servers.add', 'group': 'Fleet', 'label': 'Add servers', 'fleet_only': True,
     'description': 'Register new servers in the portal.'},
    {'id': 'groups.manage', 'group': 'Fleet', 'label': 'Manage server groups', 'fleet_only': True,
     'description': 'Create, change and remove server groups and shared views.'},
    {'id': 'credentials.manage', 'group': 'Fleet', 'label': 'Manage saved credentials', 'fleet_only': True,
     'description': 'The logins saved once (SSH keys, database passwords) and reused on servers. Nobody can read a saved password back.'},
    {'id': 'settings.manage', 'group': 'Fleet', 'label': 'Change fleet settings', 'fleet_only': True,
     'description': 'How often servers are checked, how long metrics and logs are kept, and the portal\'s own logs.'},
    # --- alerts
    {'id': 'alerts.respond', 'group': 'Alerts', 'label': 'Respond to alerts',
     'description': 'Acknowledge alerts and silence them for a while (for whoever is on call).'},
    {'id': 'alerts.manage', 'group': 'Alerts', 'label': 'Manage alert rules',
     'description': 'Create, change and delete alert rules. Seeing alerts only needs "View servers".'},
    {'id': 'notifications.manage', 'group': 'Alerts', 'label': 'Manage notifications', 'fleet_only': True,
     'description': 'Contact points, who is told about what (notification policies) and the email account the portal sends from.'},
    # --- the portal itself
    {'id': 'users.manage', 'group': 'Portal administration', 'label': 'Manage users and roles', 'fleet_only': True,
     'description': 'Add and remove people, invitations, reset passwords, the sign-in policy, and who may do what.'},
    {'id': 'activity.read', 'group': 'Portal administration', 'label': 'Read everyone\'s activity', 'fleet_only': True,
     'description': 'The full activity log (who did what, when, from where) and other people\'s SQL runs. Without it, people see their own.'},
]
PERMISSION_IDS = [p['id'] for p in PERMISSIONS]
FLEET_ONLY = {p['id'] for p in PERMISSIONS if p.get('fleet_only')}
STRONG = {'users.manage', 'credentials.manage', 'servers.add', 'settings.manage'}   # two-factor policy "for administrators"

_SEE = ['view', 'logs.read', 'queries.read']
BUILTIN_ROLES = [
    {'id': 'viewer', 'name': 'Viewer', 'description': 'Looks only: status, metrics, logs and queries. Cannot run SQL or change anything.', 'permissions': _SEE},
    {'id': 'sql_reader', 'name': 'SQL reader', 'description': 'Looks, and runs read-only SQL.', 'permissions': _SEE + ['sql.read']},
    {'id': 'param_operator', 'name': 'Parameter operator', 'description': 'Looks, changes and reloads parameters and who can connect. Cannot start or stop.',
     'permissions': _SEE + ['params.change', 'network.change']},
    {'id': 'db_operator', 'name': 'Database operator', 'description': 'Looks, starts, stops and restarts the database, and takes backups. Cannot change parameters.',
     'permissions': _SEE + ['db.control', 'backups.run', 'backups.delete']},
    {'id': 'fleet_operator', 'name': 'Fleet operator', 'description': 'A database operator who may also act on many servers at once (Fleet mode) and change parameters.',
     'permissions': _SEE + ['params.change', 'network.change', 'db.control', 'backups.run', 'backups.delete', 'fleet.operate']},
    {'id': 'server_manager', 'name': 'Server manager', 'description': 'Adds, edits and removes servers, server groups and saved credentials. Does not start, stop or change databases.',
     'permissions': ['view', 'logs.read', 'servers.add', 'servers.edit', 'servers.delete', 'groups.manage', 'credentials.manage']},
    {'id': 'on_call', 'name': 'On call', 'description': 'Looks, acknowledges and silences alerts, and restarts databases.',
     'permissions': _SEE + ['db.control', 'alerts.respond']},
    {'id': 'alert_manager', 'name': 'Alert manager', 'description': 'Alert rules, notifications and the email account; responds to alerts.',
     'permissions': _SEE + ['alerts.respond', 'alerts.manage', 'notifications.manage']},
    {'id': 'auditor', 'name': 'Auditor', 'description': 'Reads everything that happened (activity log, logs) without changing anything.',
     'permissions': _SEE + ['activity.read']},
    {'id': 'admin', 'name': 'Administrator', 'description': 'Everything, including users and roles.', 'permissions': list(PERMISSION_IDS)},
]
BUILTIN_IDS = {r['id'] for r in BUILTIN_ROLES}
LEGACY = {'admin': 'admin', 'readonly': 'viewer'}      # the two roles of earlier versions
ROLE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,39}$')

# Custom roles made before the permissions were split keep what they could do: each old permission brings the new
# ones it used to cover. Applied once per role (marked "v": 2); afterwards each can be taken away on its own.
_SPLIT = {
    'view': ['logs.read', 'queries.read'],
    'params.change': ['network.change', 'fleet.operate'],
    'db.control': ['fleet.operate'],
    'backups.run': ['backups.delete'],
    'servers.manage': ['servers.edit', 'servers.delete', 'servers.add', 'groups.manage', 'credentials.manage', 'settings.manage'],
    'alerts.manage': ['alerts.respond', 'notifications.manage'],
    'users.manage': ['activity.read'],
}


def _upgrade_role(r):
    if r.get('v') == 2:
        return False
    perms = set(r.get('permissions') or [])
    for old, new in _SPLIT.items():
        if old in perms:
            perms |= set(new)
    r['permissions'] = [p for p in PERMISSION_IDS if p in perms | {'view'}]
    r['v'] = 2
    return True

_lock = threading.Lock()


class AccessError(ValueError):
    pass


# ------------------------------------------------------------------- roles
def _roles_path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'roles.json')


def _load_custom():
    path = _roles_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        if any([_upgrade_role(r) for r in data.values() if isinstance(r, dict)]):
            _save_custom(data)
            logger.info('Custom roles moved to the finer permissions')
        return data
    except (OSError, ValueError):
        logger.warning('Could not read roles.json, treating as empty', exc_info=True)
        return {}


def _save_custom(data):
    path = _roles_path()
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(path + '.tmp', path)


def list_roles():
    with _lock:
        custom = _load_custom()
    out = [{**r, 'builtin': True} for r in BUILTIN_ROLES]
    for rid, r in sorted(custom.items(), key=lambda x: x[1].get('name', x[0]).lower()):
        out.append({'id': rid, 'name': r.get('name') or rid, 'description': r.get('description') or '',
                    'permissions': _clean_perms(r.get('permissions')), 'builtin': False})
    return out


def role_map():
    return {r['id']: r for r in list_roles()}


def _clean_perms(perms):
    chosen = {p for p in (perms or []) if p in PERMISSION_IDS}
    chosen.add('view')
    return [p for p in PERMISSION_IDS if p in chosen]


def _slug(name):
    return re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:40] or 'role'


def save_role(role_id, name, description, permissions):
    """Creates (role_id None) or changes a custom role. Returns its id."""
    name = (name or '').strip()
    if not name or len(name) > 60:
        raise AccessError('Give the role a name (up to 60 characters).')
    perms = [p for p in (permissions or []) if p in PERMISSION_IDS]
    unknown = [p for p in (permissions or []) if p not in PERMISSION_IDS]
    if unknown:
        raise AccessError(f'Unknown permission: {unknown[0]}.')
    with _lock:
        custom = _load_custom()
        if role_id is None:
            role_id = _slug(name)
            base, n = role_id, 2
            while role_id in custom or role_id in BUILTIN_IDS:
                role_id, n = f'{base}_{n}', n + 1
        elif role_id in BUILTIN_IDS:
            raise AccessError('Built-in roles cannot be changed. Create a new role instead.')
        elif role_id not in custom:
            raise AccessError('This role does not exist.')
        taken = {r['name'].lower() for r in BUILTIN_ROLES} | {v.get('name', '').lower() for k, v in custom.items() if k != role_id}
        if name.lower() in taken:
            raise AccessError(f'A role named "{name}" already exists.')
        custom[role_id] = {'name': name, 'description': (description or '').strip()[:300], 'permissions': _clean_perms(perms), 'v': 2}
        _save_custom(custom)
    return role_id


def delete_role(role_id, in_use):
    if role_id in BUILTIN_IDS:
        raise AccessError('Built-in roles cannot be removed.')
    if in_use:
        raise AccessError(f'The role is still given to: {", ".join(sorted(in_use))}. Take it away from them first.')
    with _lock:
        custom = _load_custom()
        if role_id not in custom:
            raise AccessError('This role does not exist.')
        del custom[role_id]
        _save_custom(custom)


# ------------------------------------------------------------------ grants
def normalize_grants(grants, roles=None):
    """Validates grants from the page. -> clean list. Raises AccessError."""
    roles = roles or role_map()
    if not isinstance(grants, list) or not grants:
        raise AccessError('Give the user at least one role.')
    out = []
    for g in grants:
        if not isinstance(g, dict) or g.get('role') not in roles:
            raise AccessError('Pick a role for every line.')
        scope = g.get('scope') or {'type': 'all'}
        kind = scope.get('type')
        if kind == 'all':
            clean = {'type': 'all'}
        elif kind == 'servers':
            names = sorted({str(n).strip() for n in (scope.get('servers') or []) if str(n).strip()})
            if not names:
                raise AccessError(f'Choose at least one server for "{roles[g["role"]]["name"]}".')
            clean = {'type': 'servers', 'servers': names}
        elif kind == 'tag':
            key, value = str(scope.get('key') or '').strip(), str(scope.get('value') or '').strip()
            if not key:
                raise AccessError(f'Give the tag name for "{roles[g["role"]]["name"]}".')
            clean = {'type': 'tag', 'key': key, 'value': value}
        else:
            raise AccessError('A role applies to all servers, chosen servers, or servers with a tag.')
        if kind != 'all' and 'users.manage' in roles[g['role']]['permissions']:
            raise AccessError(f'"{roles[g["role"]]["name"]}" includes managing users, which only makes sense on all servers.')
        out.append({'role': g['role'], 'scope': clean})
    return out


def grants_of(entry):
    """The grants stored for a user record, upgrading the old single role."""
    grants = entry.get('grants')
    if isinstance(grants, list) and grants:
        return grants
    return [{'role': LEGACY.get(entry.get('role'), 'viewer'), 'scope': {'type': 'all'}}]


def _covers(scope, server):
    kind = scope.get('type')
    if kind == 'all':
        return True
    if server is None:
        return False
    if kind == 'servers':
        return server['name'] in (scope.get('servers') or [])
    if kind == 'tag':
        tags = server.get('custom') or {}
        return scope.get('key') in tags and (not scope.get('value') or tags[scope['key']] == scope['value'])
    return False


class Access:
    """What one person may do. Built once per request from their grants."""

    def __init__(self, grants, roles=None):
        roles = roles or role_map()
        self.grants = [(g, set(roles[g['role']]['permissions']) if g['role'] in roles else set()) for g in grants]

    def on(self, server):
        """Permissions on one server (a server view with 'name' and 'custom')."""
        perms = set()
        for g, p in self.grants:
            if _covers(g['scope'], server):
                perms |= p
        return perms

    def can(self, perm, server=None):
        """server None: on all servers (fleet-wide). Otherwise: on that server."""
        if server is None:
            return any(perm in p for g, p in self.grants if g['scope'].get('type') == 'all')
        return perm in self.on(server)

    def can_any(self, perms, server=None):
        return any(self.can(p, server) for p in perms)

    def anywhere(self):
        """Permissions held on at least one server (or on any scope) - what the menus may offer."""
        out = set()
        for _, p in self.grants:
            out |= p
        return out

    def fleet(self):
        out = set()
        for g, p in self.grants:
            if g['scope'].get('type') == 'all':
                out |= p
        return out

    def summary(self):
        return {'fleet': [p for p in PERMISSION_IDS if p in self.fleet()],
                'anywhere': [p for p in PERMISSION_IDS if p in self.anywhere()]}
