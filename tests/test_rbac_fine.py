"""The finer permissions: fleet operations as a permission of its own, server management split into add / edit /
remove, alert response apart from alert rules, and custom roles of earlier versions keeping what they could do.
No real server is contacted: the test servers are excluded from fleet operations, so nothing ever connects."""
import json
import os

from test_rbac import ALL, PW, admin, person  # noqa: F401  (admin is a fixture)


def custom_role(admin, name, permissions):
    body = admin.post('/api/roles', json={'name': name, 'permissions': permissions}).get_json()
    return next(r['id'] for r in body['roles'] if r['name'] == name)


def _reasons(client, action):
    r = client.post('/api/v1/fleet/actions/preview', json={'servers': ['prod-1', 'test-1'], 'action': action})
    assert r.status_code == 200, r.get_json()
    return {s['name']: s['reason'] for s in r.get_json()['servers']}


def test_fleet_operations_need_their_own_permission(admin):
    # a database operator may restart one server, but not include servers in a fleet-wide restart
    op = person(admin, 'dbop', [{'role': 'db_operator', 'scope': ALL}])
    assert set(_reasons(op, 'restart').values()) == {'You may not include this server in fleet operations.'}
    # checking health is reading, and stays open to everyone who can see the servers
    assert 'fleet operations' not in json.dumps(_reasons(op, 'health')).replace('Excluded from fleet operations.', '')
    # the fleet operator gets past the permission; what stops it here is only that the test servers are excluded
    fo = person(admin, 'fleetop', [{'role': 'fleet_operator', 'scope': ALL}])
    assert all('may not' not in (why or '') for why in _reasons(fo, 'restart').values())


def test_fleet_parameter_changes_need_fleet_operations(admin):
    op = person(admin, 'paramop', [{'role': 'param_operator', 'scope': ALL}])
    r = op.post('/api/v1/fleet/parameters/preview', json={'servers': ['prod-1'], 'params': {'work_mem': '8MB'}, 'apply': 'reload'})
    text = json.dumps(r.get_json())
    assert r.status_code in (200, 422) and 'You may not include this server in fleet operations.' in text


def test_server_management_is_split(admin):
    adder = person(admin, 'adder', [{'role': custom_role(admin, 'Adds servers', ['servers.add']), 'scope': ALL}])
    assert adder.post('/api/v1/servers', json={'name': 'new-1', 'engine': 'postgresql', 'connection': 'ssh',
                                               'address': '192.0.2.20', 'enabled': False}).status_code == 201
    assert adder.patch('/api/v1/servers/prod-1', json={'custom': {'env': 'x'}}).status_code == 403
    assert adder.delete('/api/v1/servers/prod-1').status_code == 403
    assert adder.get('/api/v1/secrets').status_code == 200            # may pick a saved login for the new server
    assert adder.delete('/api/v1/secrets/nothing').status_code == 403  # but not manage them

    editor = person(admin, 'editor', [{'role': custom_role(admin, 'Edits servers', ['servers.edit']), 'scope': ALL}])
    assert editor.patch('/api/v1/servers/prod-1', json={'custom': {'env': 'prod'}}).status_code == 200
    assert editor.delete('/api/v1/servers/prod-1').status_code == 403
    assert editor.post('/api/v1/servers', json={'name': 'new-2', 'engine': 'postgresql'}).status_code == 403
    assert editor.put('/api/v1/fleet/settings', json={'settings': {}}).status_code == 403


def test_reading_logs_and_queries_can_be_withheld(admin):
    quiet = person(admin, 'quiet', [{'role': custom_role(admin, 'Status only', ['view']), 'scope': ALL}])
    for path in ('/api/v1/servers/prod-1/logs', '/api/v1/servers/prod-1/server-logs', '/api/v1/servers/prod-1/query-insight',
                 '/api/v1/servers/prod-1/db-load'):
        assert quiet.get(path).status_code == 403, path
    assert quiet.get('/api/v1/servers/prod-1').status_code == 200


def test_responding_to_alerts_is_not_managing_them(admin):
    oncall = person(admin, 'oncall', [{'role': 'on_call', 'scope': ALL}])
    assert oncall.get('/api/v1/alert-silences').get_json()['may_manage'] is True
    assert oncall.put('/api/v1/alert-smtp', json={'host': 'mail.example.com'}).status_code == 403
    assert oncall.post('/api/v1/alert-contacts', json={'name': 'x', 'type': 'email'}).status_code == 403
    viewer = person(admin, 'v', [{'role': 'viewer', 'scope': ALL}])
    assert viewer.get('/api/v1/alert-silences').get_json()['may_manage'] is False


def test_portal_administration_is_split(admin):
    auditor = person(admin, 'aud', [{'role': 'auditor', 'scope': ALL}])
    assert auditor.get('/api/audit').status_code == 200
    assert auditor.get('/api/users').status_code == 403
    st = auditor.get('/api/auth/status').get_json()
    assert 'activity.read' in st['access']['fleet'] and 'users.manage' not in st['access']['fleet']


def test_fleet_wide_permissions_only_count_on_all_servers(admin):
    rid = custom_role(admin, 'Narrow adder', ['servers.add', 'db.control'])
    p = person(admin, 'narrow', [{'role': rid, 'scope': {'type': 'servers', 'servers': ['test-1']}}])
    assert p.post('/api/v1/servers', json={'name': 'n', 'engine': 'postgresql'}).status_code == 403
    assert 'db.control' in p.get('/api/v1/servers/test-1').get_json()['server']['access']


def test_custom_roles_of_earlier_versions_keep_what_they_could_do(home):
    from fleetwarden import config, rbac
    os.makedirs(config.runtime_dir(), exist_ok=True)
    with open(os.path.join(config.runtime_dir(), 'roles.json'), 'w', encoding='utf-8') as f:
        json.dump({'ops': {'id': 'ops', 'name': 'Ops', 'description': '', 'permissions': ['view', 'db.control', 'servers.manage', 'alerts.manage']}}, f)
    role = next(r for r in rbac.list_roles() if r['id'] == 'ops')
    perms = set(role['permissions'])
    assert {'db.control', 'fleet.operate', 'servers.add', 'servers.edit', 'servers.delete', 'groups.manage',
            'credentials.manage', 'settings.manage', 'alerts.manage', 'alerts.respond', 'notifications.manage',
            'logs.read', 'queries.read'} <= perms
    assert 'servers.manage' not in perms and 'users.manage' not in perms
    # moved once: a permission taken away afterwards stays away
    rbac.save_role('ops', 'Ops', '', [p for p in role['permissions'] if p != 'fleet.operate'])
    assert 'fleet.operate' not in next(r for r in rbac.list_roles() if r['id'] == 'ops')['permissions']


def test_two_factor_for_administrators_covers_the_strong_permissions(home):
    from fleetwarden import accounts, users
    users.create_user('keeper', PW, 'admin')
    rid_users = 'keeper'
    assert accounts.mfa_required_for(rid_users, {**accounts.policy(), 'mfa': 'admins'})
    users.create_user('plain', PW, 'readonly')
    assert not accounts.mfa_required_for('plain', {**accounts.policy(), 'mfa': 'admins'})
