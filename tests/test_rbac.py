"""Least privilege: who may do what, enforced by the server (never just hidden in the page).
No real server is contacted: every request here is refused, or answered from the inventory, before any connection."""
import pytest

PW = 'Long-enough-pass-42'


@pytest.fixture()
def admin(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code == 200
    for name, tags in (('prod-1', {'env': 'prod'}), ('prod-2', {'env': 'prod'}), ('test-1', {'env': 'test'})):
        r = c.post('/api/v1/servers', json={'name': name, 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10',
                                            'enabled': False, 'custom': tags})
        assert r.status_code == 201, r.get_json()
    return c


def person(admin, username, grants):
    r = admin.post('/api/users', json={'temporary': False, 'username': username, 'password': PW, 'grants': grants})
    assert r.status_code == 200, r.get_json()
    c = admin.application.test_client()
    assert c.post('/login', json={'username': username, 'password': PW}).status_code == 200
    return c


ALL = {'type': 'all'}


def test_old_admin_and_readonly_users_keep_working(home):
    from fleetwarden import rbac, users
    users.create_user('old-admin', PW, 'admin')
    users.create_user('old-viewer', PW, 'readonly')
    assert rbac.Access(users.grants('old-admin')).can('users.manage')
    v = rbac.Access(users.grants('old-viewer'))
    assert v.can('view') and not v.can('db.control') and not v.can('sql.read')


def test_status_tells_the_page_what_the_person_may_do(admin):
    alice = person(admin, 'alice', [{'role': 'viewer', 'scope': ALL}])
    st = alice.get('/api/auth/status').get_json()
    see = ['view', 'logs.read', 'queries.read']
    assert st['access'] == {'fleet': see, 'anywhere': see}
    servers = alice.get('/api/v1/servers').get_json()['servers']
    assert {s['name'] for s in servers} == {'prod-1', 'prod-2', 'test-1'} and all(s['access'] == sorted(see) for s in servers)


def test_a_viewer_cannot_start_stop_change_parameters_run_sql_or_manage(admin):
    alice = person(admin, 'alice', [{'role': 'viewer', 'scope': ALL}])
    for method, path, body in [
        ('post', '/api/v1/servers/prod-1/actions/stop', None),
        ('post', '/api/v1/servers/prod-1/actions/reload', None),
        ('post', '/api/v1/servers/prod-1/parameters/changes', {'changes': {'work_mem': '8MB'}}),
        ('post', '/api/v1/servers/prod-1/query', {'sql': 'select 1'}),
        ('post', '/api/v1/sql/runs', {'sql': 'select 1', 'servers': ['prod-1']}),
        ('get', '/api/v1/sql/targets', None),
        ('patch', '/api/v1/servers/prod-1', {'custom': {'env': 'x'}}),
        ('delete', '/api/v1/servers/prod-1', None),
        ('post', '/api/v1/servers', {'name': 'new', 'engine': 'postgresql'}),
        ('post', '/api/v1/servers/probe', {}),
        ('get', '/api/v1/secrets', None),
        ('put', '/api/v1/fleet/settings', {'settings': {}}),
        ('get', '/api/users', None),
        ('post', '/api/roles', {'name': 'x', 'permissions': ['view']}),
    ]:
        r = getattr(alice, method)(path, json=body) if body is not None else getattr(alice, method)(path)
        assert r.status_code == 403, (path, r.status_code, r.get_json())
        assert 'permission' in r.get_json()['error']


def test_parameter_operator_cannot_start_or_stop_but_may_reload(admin):
    op = person(admin, 'param-op', [{'role': 'param_operator', 'scope': ALL}])
    assert op.post('/api/v1/servers/prod-1/actions/stop').status_code == 403
    assert op.post('/api/v1/servers/prod-1/actions/restart').status_code == 403
    # allowed through the permission check; refused afterwards only because the test server is disabled
    assert op.post('/api/v1/servers/prod-1/actions/reload').status_code == 409
    assert op.post('/api/v1/servers/prod-1/parameters/changes', json={'changes': {'work_mem': '8MB'}}).status_code != 403


def test_database_operator_cannot_change_parameters(admin):
    op = person(admin, 'db-op', [{'role': 'db_operator', 'scope': ALL}])
    assert op.post('/api/v1/servers/prod-1/parameters/changes', json={'changes': {'work_mem': '8MB'}}).status_code == 403
    assert op.post('/api/v1/servers/prod-1/actions/stop').status_code == 409          # passed the check; server disabled
    assert op.post('/api/v1/servers/prod-1/query', json={'sql': 'select 1'}).status_code == 403


def test_sql_reader_only_sees_the_sql_reader(admin):
    r = person(admin, 'reader', [{'role': 'sql_reader', 'scope': ALL}])
    assert r.get('/api/v1/sql/targets').status_code == 200
    assert r.post('/api/v1/servers/prod-1/actions/start').status_code == 403
    assert r.post('/api/v1/servers/prod-1/parameters/changes', json={'changes': {'a': 'b'}}).status_code == 403


def test_a_role_on_chosen_servers_hides_the_others(admin):
    op = person(admin, 'op', [{'role': 'db_operator', 'scope': {'type': 'servers', 'servers': ['test-1']}}])
    assert [s['name'] for s in op.get('/api/v1/servers').get_json()['servers']] == ['test-1']
    assert op.get('/api/v1/servers/prod-1').status_code == 404               # as if it did not exist
    assert op.post('/api/v1/servers/prod-1/actions/stop').status_code == 404
    assert op.get('/api/v1/servers/test-1').get_json()['server']['access'] == ['backups.delete', 'backups.run', 'db.control', 'logs.read', 'queries.read', 'view']


def test_roles_combine_and_a_tag_scope_follows_the_tags(admin):
    p = person(admin, 'mixed', [{'role': 'viewer', 'scope': ALL},
                                {'role': 'db_operator', 'scope': {'type': 'tag', 'key': 'env', 'value': 'test'}}])
    access = {s['name']: s['access'] for s in p.get('/api/v1/servers').get_json()['servers']}
    see = ['logs.read', 'queries.read', 'view']
    assert access == {'prod-1': see, 'prod-2': see, 'test-1': ['backups.delete', 'backups.run', 'db.control', 'logs.read', 'queries.read', 'view']}
    # re-tagging a server moves it into the scope at once (nothing is cached in the session)
    assert admin.patch('/api/v1/servers/prod-2', json={'custom': {'env': 'test'}}).status_code == 200
    access = {s['name']: s['access'] for s in p.get('/api/v1/servers').get_json()['servers']}
    assert access['prod-2'] == ['backups.delete', 'backups.run', 'db.control', 'logs.read', 'queries.read', 'view']


def test_changes_to_a_users_roles_apply_immediately(admin):
    p = person(admin, 'alice', [{'role': 'viewer', 'scope': ALL}])
    assert p.get('/api/v1/sql/targets').status_code == 403
    assert admin.put('/api/users/alice', json={'grants': [{'role': 'sql_reader', 'scope': ALL}]}).status_code == 200
    assert p.get('/api/v1/sql/targets').status_code == 200
    assert admin.delete('/api/users/alice').status_code == 200
    assert p.get('/api/v1/servers').status_code == 401                     # a removed user is signed out


def test_custom_roles(admin):
    r = admin.post('/api/roles', json={'name': 'Night shift', 'description': 'Restart only', 'permissions': ['db.control']})
    body = r.get_json()
    role = next(x for x in body['roles'] if x['name'] == 'Night shift')
    assert role['permissions'] == ['view', 'db.control'] and not role['builtin']
    p = person(admin, 'night', [{'role': role['id'], 'scope': ALL}])
    assert p.post('/api/v1/servers/prod-1/actions/restart').status_code == 409          # allowed; server disabled
    assert admin.delete(f'/api/roles/{role["id"]}').status_code == 400                  # still given to someone
    assert admin.put('/api/roles/admin', json={'name': 'X', 'permissions': []}).status_code == 400
    assert admin.post('/api/roles', json={'name': 'Bad', 'permissions': ['root']}).status_code == 400


def test_user_management_only_on_all_servers_and_never_left_without_it(admin):
    bad = admin.post('/api/users', json={'temporary': False, 'username': 'x', 'password': PW,
                                         'grants': [{'role': 'admin', 'scope': {'type': 'servers', 'servers': ['prod-1']}}]})
    assert bad.status_code == 400 and 'all servers' in bad.get_json()['error']
    r = admin.put('/api/users/admin', json={'grants': [{'role': 'viewer', 'scope': ALL}]})
    assert r.status_code == 400 and 'nobody' in r.get_json()['error']


def test_activity_and_sql_runs_stay_private(admin):
    p = person(admin, 'op', [{'role': 'viewer', 'scope': {'type': 'servers', 'servers': ['test-1']}}])
    hosts = {h for e in p.get('/api/v1/activity?limit=200').get_json()['entries'] for h in e.get('hosts') or []}
    assert hosts <= {'test-1'}
    assert admin.get('/api/v1/activity?limit=200').get_json()['entries']
