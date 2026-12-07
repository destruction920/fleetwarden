import os
import time
import pytest

from fleetwarden import catalog


@pytest.fixture()
def client(home):
    from fleetwarden.app import create_app
    app = create_app()
    c = app.test_client()
    r = c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    assert r.status_code in (200, 201), r.get_json()
    return c


def _create(client, **body):
    body.setdefault('name', 'orders-db-01')
    body.setdefault('engine', 'postgresql')
    return client.post('/api/v1/servers', json=body)


def test_every_route_needs_a_session(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    for method, path in [('get', '/api/v1/servers'), ('get', '/api/v1/catalog'), ('post', '/api/v1/servers'),
                         ('get', '/api/v1/activity'), ('put', '/api/v1/fleet/settings')]:
        assert getattr(c, method)(path).status_code == 401, path


def test_catalog_lists_engines_and_named_settings(client):
    data = client.get('/api/v1/catalog').get_json()
    assert {e['id'] for e in data['engines']} >= {'postgresql', 'mysql', 'mariadb'}
    keys = {s['key'] for s in data['settings']}
    assert {'ssh_user', 'ssh_port', 'admin_user'} <= keys and not keys & {'scheduler_user', 'scheduler_backup_dir'}
    assert all('label' in s and s['description'] for s in data['settings'])
    assert not any('var' in s for s in data['settings']), 'inventory variable names must not leak to the browser'


def test_create_read_update_delete_a_server(client):
    r = _create(client, engine='postgresql', version='16', address='10.0.0.11',
                settings={'ssh_user': 'dbadmin', 'ssh_port': 2222, 'port': 5433})
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']
    assert s['name'] == 'orders-db-01' and s['engine']['id'] == 'postgresql' and s['version'] == '16'
    assert s['settings'] == {'ssh_user': 'dbadmin', 'ssh_port': '2222', 'port': '5433'}
    assert s['status'] == 'unknown' and s['enabled'] is True

    r = client.patch('/api/v1/servers/orders-db-01', json={'version': '17', 'enabled': False})
    s = r.get_json()['server']
    assert s['version'] == '17' and s['status'] == 'disabled' and s['settings']['ssh_user'] == 'dbadmin'

    r = client.patch('/api/v1/servers/orders-db-01', json={'name': 'orders-db-02', 'settings': {'ssh_user': 'ops'}})
    s = r.get_json()['server']
    assert s['name'] == 'orders-db-02' and s['settings'] == {'ssh_user': 'ops'}
    assert client.get('/api/v1/servers/orders-db-01').status_code == 404

    assert client.delete('/api/v1/servers/orders-db-02').status_code == 204
    assert client.get('/api/v1/servers').get_json()['servers'] == []


@pytest.mark.parametrize('body,field', [
    ({'name': 'bad name'}, 'name'),
    ({'name': '-lead'}, 'name'),
    ({'name': 'x', 'engine': 'oracle'}, 'engine'),
    ({'name': 'x', 'version': '16; rm'}, 'version'),
    ({'name': 'x', 'address': 'a b'}, 'address'),
    ({'name': 'x', 'settings': {'ssh_port': 70000}}, 'ssh_port'),
    ({'name': 'x', 'settings': {'ssh_port': 'abc'}}, 'ssh_port'),
    ({'name': 'x', 'settings': {'ssh_key': 'relative/key'}}, 'ssh_key'),
    ({'name': 'x', 'settings': {'ssh_key': '/has space/key'}}, 'ssh_key'),
    ({'name': 'x', 'connection': 'telnet'}, 'connection'),
    ({'name': 'x', 'settings': {'ssh_jump': 'a b'}}, 'ssh_jump'),
    ({'name': 'x', 'settings': {'ssh_jump': 'x;rm -rf'}}, 'ssh_jump'),
    ({'name': 'x', 'settings': {'nope': 'v'}}, 'nope'),
    ({'name': 'x', 'custom': {'bad key': 'v'}}, 'custom'),
    ({'name': 'x', 'custom': {'admin_user': 'v'}}, 'custom'),
])
def test_invalid_input_is_rejected_with_the_field_named(client, body, field):
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', **body})
    assert r.status_code == 422, r.get_json()
    assert r.get_json()['field'] == field


def test_a_server_needs_an_engine_and_none_is_assumed(client):
    r = client.post('/api/v1/servers', json={'name': 'x'})
    assert r.status_code == 422 and r.get_json()['field'] == 'engine'
    assert 'default_engine' not in client.get('/api/v1/catalog').get_json()
    assert client.patch('/api/v1/servers/none', json={'engine': ''}).status_code in (404, 422)
    assert client.get('/api/v1/servers').get_json()['servers'] == []


def test_duplicate_name_is_a_conflict(client):
    assert _create(client).status_code == 201
    r = _create(client)
    assert r.status_code == 409 and r.get_json()['field'] == 'name'


def test_fleet_settings_are_inherited_by_servers(client):
    r = client.put('/api/v1/fleet/settings', json={'settings': {'ssh_user': 'dbadmin', 'default_database': 'appdb'},
                                                  'custom': {}})
    assert r.status_code == 200, r.get_json()
    _create(client, settings={'ssh_user': 'own'})
    s = client.get('/api/v1/servers/orders-db-01').get_json()['server']
    assert s['settings'] == {'ssh_user': 'own'}
    assert s['inherited'] == {'default_database': 'appdb'}, 'a server-level value hides the fleet one'
    assert client.get('/api/v1/fleet/settings').get_json()['settings']['ssh_user'] == 'dbadmin'


def test_a_server_only_setting_cannot_be_set_for_the_fleet(client):
    r = client.put('/api/v1/fleet/settings', json={'settings': {'data_dir': '/data'}})
    assert r.status_code == 422 and r.get_json()['field'] == 'data_dir'


def test_changes_are_recorded_in_the_activity_log(client):
    _create(client)
    client.patch('/api/v1/servers/orders-db-01', json={'version': '16'})
    entries = client.get('/api/v1/servers/orders-db-01/activity').get_json()['entries']
    assert [e['type'] for e in entries][:2] == ['server_updated', 'server_created']
    assert all(e['user'] == 'admin' for e in entries)


def test_the_activity_log_says_whether_a_server_was_excluded_or_included(client):
    _create(client)
    client.patch('/api/v1/servers/orders-db-01', json={'enabled': False})
    client.patch('/api/v1/servers/orders-db-01', json={'enabled': True})
    entries = client.get('/api/v1/servers/orders-db-01/activity').get_json()['entries']
    assert [(e['type'], e.get('enabled')) for e in entries][:2] == [('server_updated', True), ('server_updated', False)]


def test_readonly_users_cannot_write(client, home):
    from fleetwarden import users
    users.create_user('viewer', 'Another-long-pass-7', 'readonly')
    _create(client)
    c2 = client.application.test_client()
    assert c2.post('/login', json={'username': 'viewer', 'password': 'Another-long-pass-7'}).status_code == 200
    assert c2.get('/api/v1/servers').status_code == 200
    assert c2.post('/api/v1/servers', json={'name': 'y'}).status_code == 403
    assert c2.delete('/api/v1/servers/orders-db-01').status_code == 403


def test_catalog_validators():
    assert catalog.validate_setting('ssh_port', ' 22 ') == '22'
    assert catalog.validate_method('docker') == 'docker'
    assert catalog.validate_setting('ssh_jump', 'ops@bastion:2200') == 'ops@bastion:2200'
    with pytest.raises(catalog.ValidationError):
        catalog.validate_setting('ssh_user', 'bad user')
    with pytest.raises(catalog.ValidationError):
        catalog.validate_setting('backup_log_dir', '')


def test_portal_pages_are_served(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    page = c.get('/')
    assert page.status_code == 200 and b'js/main.js' in page.data
    for path in ('/css/app.css', '/js/main.js', '/js/pages/home.js', '/js/pages/server.js'):
        assert c.get(path).status_code == 200, path
    assert c.get('/legacy/').status_code == 404, 'the old console no longer exists'


# ---------------------------------------------------------------- operations
def test_postgresql_actions_need_only_the_database_account_password(client, monkeypatch):
    from fleetwarden import api_v1, secrets_vault
    monkeypatch.setattr(secrets_vault, '_password', None, raising=False)
    _create(client, engine='postgresql', settings={'privilege_method': 'su'})
    r = client.post('/api/v1/servers/orders-db-01/actions/restart')
    assert r.status_code == 423 and r.get_json()['needs'] == 'service', 'pg_ctl as postgres works without root'

    assert client.put('/api/v1/credentials', json={'service_password': 'not-a-real-pass'}).get_json()['service_password_set'] is True
    started = {}

    def fake_start(kind, servers, work, action=None, on_success=None, on_failure=None, user=None):
        started.update(kind=kind, servers=servers, action=action, work=work, done=on_success)
        return 'op1'

    monkeypatch.setattr(api_v1.jobs, 'start', fake_start)
    monkeypatch.setattr(api_v1, 'get_job', lambda i: {'id': i, 'kind': 'control', 'action': 'restart', 'limit': 'orders-db-01',
                                                      'status': 'running', 'output': [], 'returncode': None, 'started_at': 1})
    r = client.post('/api/v1/servers/orders-db-01/actions/restart')
    assert r.status_code == 202 and r.get_json()['operation']['id'] == 'op1'
    assert started['kind'] == 'control' and started['servers'] == ['orders-db-01'] and started['action'] == 'restart'
    # the work function opens the server's transport and runs the control operation on it
    calls = []
    monkeypatch.setattr(api_v1, '_on_server', lambda server, fn: calls.append(server['name']))
    monkeypatch.setattr(api_v1.metrics_collector, 'collect_server', lambda server: {'ok': True})
    started['work'](lambda line: None)
    assert calls == ['orders-db-01']


def test_mysql_actions_still_need_root_and_forcing_the_system_service_does_too(client, monkeypatch):
    from fleetwarden import secrets_vault
    monkeypatch.setattr(secrets_vault, '_password', 'svc', raising=False)
    monkeypatch.setattr(secrets_vault, '_root_password', None, raising=False)
    client.post('/api/v1/servers', json={'name': 'my1', 'engine': 'mysql', 'connection': 'ssh', 'address': '10.0.0.8', 'settings': {'privilege_method': 'su'}})
    assert client.post('/api/v1/servers/my1/actions/restart').get_json()['needs'] == 'root'
    client.post('/api/v1/servers', json={'name': 'pg1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '10.0.0.9',
                                        'settings': {'privilege_method': 'su', 'control_method': 'systemctl'}})
    assert client.post('/api/v1/servers/pg1/actions/restart').get_json()['needs'] == 'root'


def test_action_errors(client):
    _create(client, engine='postgresql')
    assert client.post('/api/v1/servers/orders-db-01/actions/explode').status_code == 404
    assert client.post('/api/v1/servers/nope/actions/start').status_code == 404
    client.patch('/api/v1/servers/orders-db-01', json={'enabled': False})
    assert client.post('/api/v1/servers/orders-db-01/actions/start').status_code == 409


def test_parameters_need_the_service_password_and_hide_internals(client, monkeypatch):
    from fleetwarden import api_v1, secrets_vault
    monkeypatch.setattr(secrets_vault, '_password', None, raising=False)
    _create(client, engine='postgresql', settings={'privilege_method': 'su'})
    r = client.get('/api/v1/servers/orders-db-01/parameters')
    assert r.status_code == 423 and r.get_json()['needs'] == 'service'
    client.put('/api/v1/credentials', json={'service_password': 'not-a-real-pass'})
    rows = [{'name': 'port', 'value': '5432', 'unit': '', 'category': 'x', 'description': '', 'vartype': '', 'enumvals': [], 'min_val': '', 'max_val': ''}]
    monkeypatch.setattr(api_v1, '_on_server', lambda server, fn: {'parameters': rows, 'from_file': True})
    data = client.get('/api/v1/servers/orders-db-01/parameters').get_json()
    assert data['parameters'] == rows and data['from_file'] is True


def test_credentials_never_echo_secrets(client):
    r = client.put('/api/v1/credentials', json={'service_password': 'top-secret-value'})
    assert 'top-secret-value' not in r.get_data(as_text=True)
    assert client.put('/api/v1/credentials', json={}).status_code == 422


@pytest.mark.parametrize('method', ['local', 'docker', 'podman', 'kubernetes', 'ssh_password'])
def test_every_connection_method_is_stored_and_read_back(client, home, method):
    import json
    from fleetwarden import config
    extra = {}
    if method == 'ssh_password':
        client.post('/api/v1/secrets', json={'name': 'login', 'kind': 'ssh_password', 'username': 'u', 'password': 'p-1'})
        extra = {'settings': {'ssh_credential': 'login'}}
    r = _create(client, connection=method, address='orders-postgres', **extra)
    assert r.status_code == 201, r.get_json()
    assert r.get_json()['server']['connection'] == method
    stored = json.load(open(config.inventory_path(), encoding='utf-8'))['groups']['db_fleet']['hosts'][0]
    assert stored['vars']['connection'] == method


def test_ssh_is_the_default_and_a_jump_host_round_trips(client, home):
    import json
    from fleetwarden import config
    s = _create(client, settings={'ssh_jump': 'ops@bastion:2200', 'ssh_user': 'dbadmin'}).get_json()['server']
    assert s['connection'] == 'ssh' and s['settings']['ssh_jump'] == 'ops@bastion:2200'
    host = json.load(open(config.inventory_path(), encoding='utf-8'))['groups']['db_fleet']['hosts'][0]
    assert host['vars']['ssh_jump'] == 'ops@bastion:2200' and host['vars']['ssh_user'] == 'dbadmin'
    s = client.patch('/api/v1/servers/orders-db-01', json={'connection': 'local'}).get_json()['server']
    assert s['connection'] == 'local'
    s = client.patch('/api/v1/servers/orders-db-01', json={'connection': 'ssh'}).get_json()['server']
    assert s['connection'] == 'ssh'


def test_catalog_describes_methods_and_planned_ones(client):
    c = client.get('/api/v1/catalog').get_json()['connection']
    assert [m['value'] for m in c['methods']] == ['ssh', 'ssh_password', 'local', 'docker', 'podman', 'kubernetes']
    assert c['planned'] == []
    assert not any('plugin' in m for m in c['methods']), 'plugin names must not leak to the browser'


# ------------------------------------------------------------------ file browser
def test_file_browser_lists_names_only_and_is_admin_only(client, home, tmp_path):
    (tmp_path / 'keys').mkdir()
    (tmp_path / 'keys' / 'id_ed25519').write_text('PRIVATE-CONTENT')
    (tmp_path / 'keys' / 'sub').mkdir()
    r = client.get('/api/v1/files', query_string={'path': str(tmp_path / 'keys')})
    assert r.status_code == 200
    data = r.get_json()
    assert [(e['name'], e['type']) for e in data['entries']] == [('sub', 'dir'), ('id_ed25519', 'file')]
    assert data['entries'][1]['size'] == len('PRIVATE-CONTENT') and 'PRIVATE-CONTENT' not in r.get_data(as_text=True)
    assert data['parent'] and chr(92) not in data['path']
    # a half-typed path opens the nearest existing folder; a relative path is refused
    assert client.get('/api/v1/files', query_string={'path': str(tmp_path / 'keys' / 'nope' / 'x')}).get_json()['path'].endswith('keys')
    assert client.get('/api/v1/files', query_string={'path': 'relative/dir'}).status_code == 422
    from fleetwarden import users
    users.create_user('viewer', 'Another-long-pass-7', 'readonly')
    c2 = client.application.test_client()
    c2.post('/login', json={'username': 'viewer', 'password': 'Another-long-pass-7'})
    assert c2.get('/api/v1/files').status_code == 403


def test_only_key_file_settings_offer_the_browse_button(client):
    settings = client.get('/api/v1/catalog').get_json()['settings']
    assert {s['key'] for s in settings if s.get('local_file')} == {'ssh_key', 'ssh_jump_key'}


def test_sudo_is_the_default_way_to_switch_accounts_and_needs_no_stored_password(client, monkeypatch):
    from fleetwarden import api_v1, ops
    monkeypatch.setattr(api_v1.jobs, 'start', lambda *a, **k: 'op1')          # no real background job
    monkeypatch.setattr(api_v1, 'get_job', lambda i: {'id': i, 'kind': 'control', 'action': 'restart', 'limit': 'orders-db-01',
                                                      'status': 'running', 'output': [], 'returncode': None, 'started_at': 1})
    _create(client)
    server = client.get('/api/v1/servers/orders-db-01').get_json()['server']
    assert ops.Context(server).method == 'sudo'
    r = client.post('/api/v1/servers/orders-db-01/actions/restart')
    assert r.status_code != 423, 'sudo needs no root password to be typed in'
    spec = next(s for s in client.get('/api/v1/catalog').get_json()['settings'] if s['key'] == 'privilege_method')
    assert spec['default'] == 'sudo' and [o['value'] for o in spec['options']] == ['sudo', 'su']


def test_api_answers_carry_a_build_id_so_open_tabs_notice_an_update(client):
    from fleetwarden import app as app_module
    first = client.get('/api/v1/servers').headers['X-Portal-Build']
    assert first and client.get('/api/v1/catalog').headers['X-Portal-Build'] == first
    assert 'X-Portal-Build' not in client.get('/js/main.js').headers
    target = os.path.join(app_module.STATIC_DIR, 'js', 'main.js')
    stamp = os.stat(target)
    try:
        os.utime(target, (stamp.st_atime, time.time() + 3600))      # newer than every other file
        app_module._build['at'] = 0
        assert client.get('/api/v1/servers').headers['X-Portal-Build'] != first
    finally:
        os.utime(target, (stamp.st_atime, stamp.st_mtime))
        app_module._build['at'] = 0


def test_a_server_change_records_before_and_after(client):
    """The activity log says what each field was and became (passwords and keys only by name)."""
    assert _create(client, name='diff-db', version='16', connection='ssh', address='192.0.2.20', enabled=False).status_code == 201
    r = client.patch('/api/v1/servers/diff-db', json={'version': '17', 'settings': {'port': '5433', 'data_dir': '/u01/pgsql/17/data'}})
    assert r.status_code == 200, r.get_json()
    log = client.get('/api/v1/activity').get_json()
    entry = next(e for e in log.get('entries', log.get('activity', [])) if e['type'] == 'server_updated')
    diff = {d['field']: d for d in entry['diff']}
    assert diff['version']['old'] == '16' and diff['version']['new'] == '17', diff
    assert any(d.get('new') == '/u01/pgsql/17/data' for d in entry['diff']) and any(d.get('new') == '5433' for d in entry['diff']), diff


def test_a_new_version_drops_the_old_versions_client_program(client):
    assert _create(client, name='cp-db', version='16', connection='ssh', address='192.0.2.21', enabled=False,
                   settings={'client_path': '/usr/pgsql-16/bin/psql'}).status_code == 201
    assert client.patch('/api/v1/servers/cp-db', json={'version': '17'}).status_code == 200
    s = client.get('/api/v1/servers/cp-db').get_json()['server']
    assert s['version'] == '17' and 'client_path' not in s['settings'], s['settings']
    log = client.get('/api/v1/activity').get_json()
    entry = next(e for e in log.get('entries', log.get('activity', [])) if e['type'] == 'server_updated')
    assert any(d.get('old') == '/usr/pgsql-16/bin/psql' for d in entry['diff']), entry['diff']


def test_an_operation_cut_off_by_a_portal_stop_is_reported_at_the_next_start(client):
    """The portal stops mid-operation: the next start lists it as interrupted, in the activity log and the operations."""
    import threading
    from fleetwarden import jobs
    from fleetwarden.audit_log import append_entry
    assert _create(client, name='db-x', connection='ssh', address='192.0.2.30', enabled=False).status_code == 201
    hold = threading.Event()
    job_id = jobs.start('upgrade', ['db-x'], lambda log: hold.wait(5), action='minor', user='admin')
    # what a restart finds: the operation is still marked as running on disk (this process forgets its jobs)
    with jobs._jobs_lock:
        jobs._jobs.pop(job_id)
    found = jobs.recover_interrupted(append_entry)
    assert [f['id'] for f in found] == [job_id] and found[0]['action'] == 'minor'
    op = client.get(f'/api/v1/operations/{job_id}').get_json()['operation']
    assert op['status'] == 'failed' and op['error'].startswith('Interrupted'), op
    log = client.get('/api/v1/activity').get_json()
    e = next(x for x in log.get('entries', log.get('activity', [])) if x.get('interrupted'))
    assert e['type'] == 'upgrade' and e['hosts'] == ['db-x'] and e['status'] == 'failed'
    assert jobs.recover_interrupted(append_entry) == []                 # reported once
    hold.set()                                                         # (in a real restart this thread is gone)


def test_finished_operations_are_still_listed_after_a_restart(client):
    import time
    from fleetwarden import jobs
    assert _create(client, name='db-h', connection='ssh', address='192.0.2.31', enabled=False).status_code == 201
    job_id = jobs.start('control', ['db-h'], lambda log: log('done'), action='restart', user='admin')
    for _ in range(50):
        if jobs.get_job(job_id)['status'] != 'running':
            break
        time.sleep(0.05)
    time.sleep(0.5)                             # the history is written right after the status changes
    with jobs._jobs_lock:                       # a restart: this process forgets everything in memory
        jobs._jobs.clear()
    assert jobs.load_history() >= 1
    r = client.get(f'/api/v1/operations/{job_id}').get_json()
    assert 'operation' in r, (r, jobs.get_job(job_id))
    op = r['operation']
    assert op['status'] == 'success' and 'done' in op['output']
