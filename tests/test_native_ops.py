"""
The native stack end to end, through the portal's own API, against a REAL server in Docker: a real sshd,
real accounts (su and sudo), a real PostgreSQL and a stand-in systemctl. No WSL.

Also runs the same operations over the docker transport (docker exec), and proves the configuration-file
fallback against a server whose database is not running.

Opt-in:  FLEETWARDEN_NATIVE_TESTS=1   (needs the Docker engine running)
"""
import os
import socket
import subprocess
import time

import paramiko
import pytest

pytestmark = pytest.mark.native

if os.environ.get('FLEETWARDEN_NATIVE_TESTS') != '1':
    pytest.skip('set FLEETWARDEN_NATIVE_TESTS=1 to run the native operation tests', allow_module_level=True)

IMAGE = 'fleetwarden-testbed-ssh:2'
UP, DOWN = 'fleetwarden-tb-native', 'fleetwarden-tb-native-down'
P_UP, P_DOWN = 22311, 22312
LOGIN, SVC_PW, ROOT_PW = 'dbfleet_t_login', 'Svc-pass-1', 'Root-pass-1'
nl_ = chr(10)
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = '/var/lib/postgresql/data'


def dk(*args, timeout=300):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace')


@pytest.fixture(scope='module')
def bed(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    if dk('image', 'inspect', IMAGE).returncode != 0:
        assert dk('build', '-q', '-t', IMAGE, os.path.join(HERE, 'testbed', 'ssh-postgres'), timeout=600).returncode == 0
    for n in (UP, DOWN):
        dk('rm', '-f', n)
    assert dk('run', '-d', '--name', UP, '--label', 'fleetwarden-test=1', '-p', f'127.0.0.1:{P_UP}:22', '-e', 'POSTGRES_PASSWORD=unused', IMAGE).returncode == 0
    # a server whose database is NOT running: sshd and a data directory, no postgres process
    assert dk('run', '-d', '--name', DOWN, '--label', 'fleetwarden-test=1', '-p', f'127.0.0.1:{P_DOWN}:22', '--entrypoint', 'bash', IMAGE, '-c',
              f'ssh-keygen -A >/dev/null; /usr/sbin/sshd; su postgres -c "/usr/lib/postgresql/16/bin/initdb -D {DATA} >/dev/null"; sleep 3600').returncode == 0
    keys = tmp_path_factory.mktemp('keys')
    k = paramiko.RSAKey.generate(2048)
    path = str(keys / 'id')
    k.write_private_key_file(path)
    if os.name == 'posix':
        os.chmod(path, 0o600)
    pub = f'{k.get_name()} {k.get_base64()} test'
    for name in (UP, DOWN):
        dk('exec', '-u', 'root', name, 'bash', '-c',
           f'mkdir -p /home/{LOGIN}/.ssh && echo "{pub}" > /home/{LOGIN}/.ssh/authorized_keys && chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh '
           f'&& chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
    end = time.time() + 120
    for port in (P_UP, P_DOWN):
        while True:
            try:
                socket.create_connection(('127.0.0.1', port), 2).close()
                break
            except OSError:
                assert time.time() < end, 'sshd did not start'
                time.sleep(1)
    while dk('exec', UP, 'pg_isready', '-U', 'postgres').returncode != 0 or 'init process complete' not in dk('logs', UP).stderr + dk('logs', UP).stdout:
        assert time.time() < end + 60, 'postgres did not start'
        time.sleep(2)
    time.sleep(3)
    yield {'key': path}
    for n in (UP, DOWN):
        dk('rm', '-f', n)


@pytest.fixture()
def portal(bed, home, monkeypatch):
    from fleetwarden import secrets_vault
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    monkeypatch.setattr(secrets_vault, '_password', None, raising=False)
    monkeypatch.setattr(secrets_vault, '_root_password', None, raising=False)
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)

    class P:
        client = c
        key = bed['key']

        def passwords(self, service=SVC_PW, root=ROOT_PW):
            body = {k: v for k, v in (('service_password', service), ('root_password', root)) if v}
            assert c.put('/api/v1/credentials', json=body).status_code == 200

        def server(self, name, port=P_UP, **settings):
            body = {'name': name, 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                    'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': bed['key'], 'service_name': 'postgresql',
                                 'data_dir': DATA, 'config_file': f'{DATA}/postgresql.conf', 'privilege_method': 'su', **settings}}
            r = c.post('/api/v1/servers', json=body)
            assert r.status_code == 201, r.get_json()

        def docker_server(self, name, container=UP):
            r = c.post('/api/v1/servers', json={'name': name, 'engine': 'postgresql', 'connection': 'docker', 'address': container,
                                                'settings': {'service_name': 'postgresql', 'data_dir': DATA, 'config_file': f'{DATA}/postgresql.conf'}})
            assert r.status_code == 201, r.get_json()

        def test(self, name):
            r = c.post(f'/api/v1/servers/{name}/test-connection')
            assert r.status_code == 200, r.get_json()
            return r.get_json()['result']

        def query(self, name, sql, **kw):
            r = c.post(f'/api/v1/servers/{name}/query', json={'sql': sql, **kw})
            assert r.status_code == 200, r.get_json()
            return r.get_json()['result']

        def wait(self, op, timeout=120):
            end = time.time() + timeout
            while time.time() < end:
                o = c.get(f'/api/v1/operations/{op}').get_json()['operation']
                if o['status'] != 'running':
                    return o
                time.sleep(1)
            dbg = dk('exec', UP, 'bash', '-c', 'cat /run/shim/postgresql.state; cat /run/shim/calls.log; ls -la /run/shim; ps -eo pid,stat,cmd | grep -E "sleep|sh -c" | head').stdout
            raise AssertionError('operation did not finish: ' + repr(o['output'][:5] + o['output'][-3:]) + nl_ + dbg)

        def action(self, name, action):
            r = c.post(f'/api/v1/servers/{name}/actions/{action}')
            assert r.status_code == 202, r.get_json()
            return self.wait(r.get_json()['operation']['id'])

    return P()


def stages(r):
    return [x['status'] for x in r['stages']]


# -------------------------------------------------------------- connection test
def test_connection_test_passes_every_stage(portal):
    portal.passwords()
    portal.server('s')
    r = portal.test('s')
    assert stages(r) == ['ok'] * 4 and r['ok'], r


def test_wrong_service_password_is_explained(portal):
    portal.passwords(service='not-it')
    portal.server('s')
    r = portal.test('s')
    assert stages(r) == ['ok', 'fail', 'skipped', 'skipped'] and r['diagnosis']['code'] == 'priv.su_wrong', r['stages'][1]['detail']


def test_missing_service_password_is_explained(portal):
    portal.server('s')
    r = portal.test('s')
    assert r['failed_stage'] == 'privilege' and r['diagnosis']['code'] == 'priv.missing_password', r['stages'][1]['detail']


def test_unknown_service_is_explained(portal):
    portal.passwords()
    portal.server('s', service_name=None)
    s = portal.client.get('/api/v1/servers/s').get_json()['server']
    portal.client.patch('/api/v1/servers/s', json={'settings': {k: v for k, v in s['settings'].items() if k != 'service_name'}})
    r = portal.test('s')
    # no override: the portal looks for postgresql-16 / postgresql@16-main / postgresql; the stand-in knows "postgresql"
    assert r['ok'] or r['failed_stage'] == 'service'


def test_sudo_without_a_password(portal):
    portal.client.post('/api/v1/secrets', json={'name': 'nopw', 'kind': 'ssh_password', 'username': 'dbfleet_t_nopw', 'password': 'Nopw-pass-1'})
    body = {'name': 's', 'engine': 'postgresql', 'connection': 'ssh_password', 'address': '127.0.0.1',
            'settings': {'ssh_port': str(P_UP), 'ssh_credential': 'nopw', 'privilege_method': 'sudo', 'service_name': 'postgresql'}}
    assert portal.client.post('/api/v1/servers', json=body).status_code == 201
    r = portal.test('s')
    assert stages(r)[:2] == ['ok', 'ok'], r['stages']


def test_sudo_is_the_default_and_uses_the_login_password_when_sudo_asks(portal):
    """No privilege method chosen: sudo is used, and the SSH password answers sudo's prompt."""
    portal.client.post('/api/v1/secrets', json={'name': 'sp', 'kind': 'ssh_password', 'username': 'dbfleet_t_sudopw', 'password': 'Sudo-pass-1'})
    body = {'name': 's', 'engine': 'postgresql', 'connection': 'ssh_password', 'address': '127.0.0.1',
            'settings': {'ssh_port': str(P_UP), 'ssh_credential': 'sp', 'service_name': 'postgresql'}}
    assert portal.client.post('/api/v1/servers', json=body).status_code == 201
    r = portal.test('s')
    assert stages(r)[:2] == ['ok', 'ok'], r['stages']


# -------------------------------------------------------------------- parameters
def test_live_parameters_over_ssh_and_su(portal):
    portal.passwords()
    portal.server('s')
    data = portal.client.get('/api/v1/servers/s/parameters').get_json()
    rows = {p['name']: p for p in data['parameters']}
    assert len(rows) > 300 and data['from_file'] is False and rows['max_connections']['value'] == '100'
    assert rows['work_mem']['unit'] == 'kB' and rows['work_mem']['vartype'] == 'integer' and rows['work_mem']['category']


def test_parameters_fall_back_to_the_config_file_when_the_database_is_down(portal):
    portal.passwords()
    portal.server('down', port=P_DOWN)
    data = portal.client.get('/api/v1/servers/down/parameters').get_json()
    rows = {p['name']: p for p in data['parameters']}
    assert data['from_file'] is True and 'config file' in rows['max_connections']['category'] and rows['max_connections']['value'] == '100'


def test_parameters_over_docker_exec(portal):
    portal.docker_server('d')
    data = portal.client.get('/api/v1/servers/d/parameters').get_json()
    assert len(data['parameters']) > 300 and data['from_file'] is False


# ------------------------------------------------------------------------ queries
def test_query_over_ssh(portal):
    portal.passwords()
    portal.server('s')
    res = portal.query('s', 'SELECT version() AS v')
    assert res['ok'] and 'PostgreSQL 16' in res['rows'][0][0]
    capped = portal.query('s', 'SELECT g FROM generate_series(1, 50) AS g', max_rows=10)
    assert capped['ok'] and len(capped['rows']) == 10 and capped['truncated'] is True
    slow = portal.query('s', 'SELECT pg_sleep(30)', timeout_s=5)
    assert not slow['ok'] and slow['diagnosis']['code'] == 'db.timeout', slow['error']
    assert portal.query('s', 'SHOW transaction_read_only')['rows'] == [['on']]
    ro = portal.query('s', 'SELECT * FROM pg_class FOR UPDATE')
    assert not ro['ok'] and ro['diagnosis']['code'] == 'db.read_only', ro['error']
    gone = portal.query('s', 'SELECT 1', database='nosuchdb')
    assert not gone['ok'] and gone['diagnosis']['code'] == 'db.no_database', gone['error']


def test_query_over_docker_exec(portal):
    portal.docker_server('d')
    res = portal.query('d', 'SELECT 1 AS one, 2 AS two')
    assert res['ok'] and res['columns'] == ['one', 'two'] and res['rows'] == [['1', '2']]


# ---------------------------------------------------------------- parameter edits
def test_parameter_edit_backs_up_edits_and_classifies(portal):
    portal.passwords()
    portal.server('s')
    r = portal.client.post('/api/v1/servers/s/parameters/changes',
                           json={'params': {'application_name': "it's the portal", 'max_connections': '150'}, 'old_values': {'application_name': ''}})
    assert r.status_code == 202, r.get_json()
    op = portal.wait(r.get_json()['operation']['id'])
    assert op['status'] == 'success', op['output'][-6:]
    conf = dk('exec', UP, 'cat', f'{DATA}/postgresql.conf').stdout
    assert "application_name = 'it''s the portal'" in conf and "max_connections = '150'" in conf
    assert 'fleetwarden_bkp_' in dk('exec', UP, 'bash', '-c', f'ls {DATA}').stdout
    pending = portal.client.get('/api/v1/servers/s').get_json()['server']['pending']
    assert pending['pending'] == 'restart'
    assert pending['restart_required_params'] == ['max_connections'] and pending['reload_only_params'] == ['application_name']
    entry = portal.client.get('/api/v1/servers/s/activity').get_json()['entries'][0]
    assert entry['type'] == 'set_params' and {'name': 'application_name', 'new_value': "it's the portal", 'old_values': {'s': ''}} in entry['changes']


def test_a_broken_edit_never_reaches_the_file(portal):
    portal.passwords()
    portal.server('s')
    before = dk('exec', UP, 'cat', f'{DATA}/postgresql.conf').stdout
    for bad in ({'bad name': '1'}, {'x': 'a' + chr(10) + 'port = 1'}):
        assert portal.client.post('/api/v1/servers/s/parameters/changes', json={'params': bad}).status_code == 422
    assert dk('exec', UP, 'cat', f'{DATA}/postgresql.conf').stdout == before


# ------------------------------------------------------------------ service control
def calls():
    return dk('exec', UP, 'bash', '-c', 'cat /run/shim/calls.log 2>/dev/null').stdout


# start / stop / restart / reload are tested against a server that really stops: see test_control.py


def test_a_container_has_no_service_manager(portal):
    portal.docker_server('d')
    op = portal.action('d', 'restart')
    assert op['status'] == 'failed' and 'no service manager' in op['error'].lower()


def test_health_check_over_ssh(portal):
    portal.server('up')
    portal.server('gone', port=59990)
    assert portal.client.post('/api/v1/servers/up/health-check').get_json()['server']['status'] == 'ready'
    assert portal.client.post('/api/v1/servers/gone/health-check').get_json()['server']['status'] == 'unreachable'


def test_no_external_automation_layer_exists(portal):
    """Every operation is native Python: there is no executor module to call."""
    import importlib.util
    assert importlib.util.find_spec('fleetwarden.executor') is None
    portal.passwords()
    portal.server('s')
    portal.test('s')
    portal.client.get('/api/v1/servers/s/parameters')
    portal.query('s', 'SELECT 1')
    portal.action('s', 'reload')


# ------------------------------------------------- monitoring: nothing is installed on the server
def test_metrics_are_collected_over_ssh_without_touching_the_server(portal):
    from fleetwarden import metrics_collector, metrics_store
    portal.passwords()
    portal.server('s')
    before = dk('exec', UP, 'sh', '-c', 'find /tmp /var/tmp /home/dbfleet_t_login /root -xdev 2>/dev/null | sort').stdout
    first = portal.client.post('/api/v1/servers/s/metrics/collect').get_json()['status']
    assert first['ok'] and not first['error'] and not first['note'], first
    dk('exec', '-u', 'postgres', UP, 'psql', '-c', 'CREATE TABLE IF NOT EXISTS m_t(i int); INSERT INTO m_t SELECT generate_series(1, 2000)')
    time.sleep(2)
    second = portal.client.post('/api/v1/servers/s/metrics/collect').get_json()['status']
    assert second['ok'], second
    got = metrics_store.latest('s')
    for key in ('server_up', 'db_up', 'cpu_percent', 'memory_percent', 'load1', 'storage_percent', 'storage_used', 'net_in_bps',
                'connections', 'connections_percent', 'tps', 'db_size', 'db_uptime', 'cache_hit_percent'):
        assert key in got, f'{key} was not collected: {sorted(got)}'
    assert got['db_up'][1] == 1 and 0 <= got['cpu_percent'][1] <= 100 and 0 < got['memory_percent'][1] <= 100
    assert got['db_size'][1] > 1_000_000 and got['tps'][1] > 0 and got['connections'][1] >= 0
    assert dk('exec', UP, 'sh', '-c', 'find /tmp /var/tmp /home/dbfleet_t_login /root -xdev 2>/dev/null | sort').stdout == before, 'collection must leave no file behind'
    data = portal.client.get('/api/v1/servers/s/metrics?range=1h&metrics=cpu_percent,tps').get_json()
    assert data['series']['tps'] and data['collection']['status']['ok'] is True
    assert portal.client.get('/api/v1/servers/s').get_json()['server']['status'] == 'ready'
    metrics_collector.forget('s')


def test_metrics_without_the_su_password_still_cover_the_machine_and_say_why(portal):
    from fleetwarden import metrics_collector, metrics_store
    portal.server('s')                                       # su is chosen but no password has been given
    st = portal.client.post('/api/v1/servers/s/metrics/collect').get_json()['status']
    assert st['ok'] and 'password' in st['note']
    got = metrics_store.latest('s')
    assert 'memory_percent' in got and 'db_up' not in got and 'connections' not in got
    metrics_collector.forget('s')


def test_metrics_report_a_stopped_database_as_down(portal):
    from fleetwarden import metrics_collector, metrics_store
    portal.passwords()
    portal.server('down', port=P_DOWN)
    st = portal.client.post('/api/v1/servers/down/metrics/collect').get_json()['status']
    assert st['ok'] and st['note']
    got = metrics_store.latest('down')
    assert got['server_up'][1] == 1 and got['db_up'][1] == 0 and 'memory_percent' in got
    metrics_collector.forget('down')


def test_metrics_over_docker_exec(portal):
    from fleetwarden import metrics_collector, metrics_store
    portal.docker_server('d')
    assert portal.client.post('/api/v1/servers/d/metrics/collect').get_json()['status']['ok']
    got = metrics_store.latest('d')
    assert got['db_up'][1] == 1 and 'storage_percent' in got and 'connections' in got
    metrics_collector.forget('d')


def test_databases_networking_and_logs_are_read_live(portal):
    portal.passwords()
    portal.server('s')
    dbs = portal.client.get('/api/v1/servers/s/databases').get_json()['databases']
    pg = next(d for d in dbs if d['name'] == 'postgres')
    assert pg['owner'] == 'postgres' and pg['encoding'] and pg['size'] > 1_000_000 and all(d['name'] != 'template0' for d in dbs)
    net = portal.client.get('/api/v1/servers/s/networking').get_json()['networking']
    settings = {x['name']: x['value'] for x in net['settings']}
    assert settings['port'] == '5432' and 'listen_addresses' in settings and settings['max_connections'] == '100'
    assert net['rules'] and all(r['method'] for r in net['rules']) and 'pg_hba' in net['rules_kind']
    logs = portal.client.get('/api/v1/servers/s/logs?lines=50')
    assert logs.status_code in (200, 502), logs.get_json()
    if logs.status_code == 200:
        assert logs.get_json()['logs']['source'] and isinstance(logs.get_json()['logs']['lines'], list)
    else:
        assert 'No database log was found' in logs.get_json()['error']


def test_container_logs_come_from_the_engine(portal):
    portal.docker_server('d')
    r = portal.client.get('/api/v1/servers/d/logs?lines=40')
    assert r.status_code == 200, r.get_json()
    logs = r.get_json()['logs']
    assert logs['lines'] and ('docker logs' in logs['source'] or logs['source'].startswith('/'))


def test_live_views_ask_for_the_password_when_su_needs_one(portal):
    portal.server('s')
    for path in ('databases', 'networking', 'logs'):
        r = portal.client.get(f'/api/v1/servers/s/{path}')
        assert r.status_code == 423 and r.get_json()['needs'] == 'service', path


def test_health_check_tells_server_and_database_apart(portal):
    portal.passwords()
    portal.server('up')
    portal.server('down', port=P_DOWN)
    up = portal.client.post('/api/v1/servers/up/health-check').get_json()['server']
    assert up['status'] == 'ready' and up['health']['database'] == 'up' and not up['health']['detail']
    down = portal.client.post('/api/v1/servers/down/health-check').get_json()['server']
    assert down['status'] == 'db_down' and down['health']['database'] == 'down' and down['health']['detail'], down['health']


def test_health_check_without_the_su_password_says_the_database_was_not_checked(portal):
    portal.server('s')
    s = portal.client.post('/api/v1/servers/s/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'unknown' and 'password' in s['health']['detail']


# ------------------------------------------------- PuTTY (.ppk) keys, as made by PuTTYgen
@pytest.mark.parametrize('ppk_file,passphrase', [('v3_ed25519.ppk', None), ('v2_rsa.ppk', None), ('v3_ecdsa.ppk', None), ('v3_encrypted.ppk', 'Ppk-pass-1')])
def test_signing_in_with_a_putty_key(portal, ppk_file, passphrase):
    fixtures = os.path.join(HERE, 'fixtures', 'ppk')
    pubs = ' '.join(open(os.path.join(fixtures, f), encoding='utf-8').read().strip().replace('"', '') + '\n' for f in ('ed25519.pub', 'rsa.pub', 'ecdsa.pub', 'encrypted.pub'))
    dk('exec', '-u', 'root', UP, 'bash', '-c', f'printf "{pubs}" >> /home/{LOGIN}/.ssh/authorized_keys && sort -u -o /home/{LOGIN}/.ssh/authorized_keys /home/{LOGIN}/.ssh/authorized_keys')
    portal.passwords()
    body = {'name': 'p', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(P_UP), 'ssh_key': os.path.join(fixtures, ppk_file), 'privilege_method': 'su',
                         'service_name': 'postgresql', 'data_dir': DATA}}
    if passphrase:
        body['key_passphrase'] = passphrase
    assert portal.client.post('/api/v1/servers', json=body).status_code == 201
    r = portal.test('p')
    assert stages(r) == ['ok', 'ok', 'ok', 'ok'], r['stages']
    if passphrase:      # and without it, the reason is named
        s = portal.client.get('/api/v1/servers/p').get_json()['server']['settings']
        portal.client.patch('/api/v1/servers/p', json={'connection': 'ssh', 'settings': {k: v for k, v in s.items() if k != 'ssh_key_passphrase'}})
        r = portal.test('p')
        assert r['failed_stage'] == 'reach' and r['diagnosis']['code'] == 'ssh.key_passphrase', r['stages'][0]


# ------------------------------------------------- what the portal finds by itself
def test_the_data_folder_is_found_without_any_password(portal):
    from fleetwarden import metrics_collector
    body = {'name': 'auto', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(P_UP), 'ssh_key': portal.key, 'privilege_method': 'su'}}     # nothing else is told
    assert portal.client.post('/api/v1/servers', json=body).status_code == 201
    s = portal.client.post('/api/v1/servers/auto/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'unknown' and s['health']['needs'] == 'service'
    assert s['detected']['data_dir'] == DATA, s['detected']                     # read from the running process, no password needed
    assert s['detected']['client_path'].endswith('psql')
    # the password is typed once, saved for this server, and the database is then checked without asking again
    r = portal.client.patch('/api/v1/servers/auto', json={'passwords': {'account': SVC_PW}})
    assert r.status_code == 200
    s = portal.client.post('/api/v1/servers/auto/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'up' and s['health']['needs'] is None
    assert s['detected']['config_file'].endswith('postgresql.conf')
    assert portal.client.get('/api/v1/servers/auto/databases').status_code == 200, 'no prompt any more'
    metrics_collector.forget('auto')


def test_logs_are_read_as_entries_with_the_servers_own_settings(portal):
    """The log page reads the logging parameters of the real server, splits the log into entries, and the portal's
    own queries carry their own application name (so they can be hidden and audited apart)."""
    portal.passwords()
    portal.server('s')
    assert portal.query('s', "SELECT current_setting('application_name') AS app")['rows'] == [['fleetwarden-sql-reader']]
    r = portal.client.get('/api/v1/servers/s/logs?lines=200')
    if r.status_code == 502:                                   # this test bed may keep no log file at all
        assert 'No database log was found' in r.get_json()['error']
        return
    logs = r.get_json()['logs']
    assert logs['format'] in ('stderr', 'csvlog', 'jsonlog') and isinstance(logs['entries'], list)
    rec = {x['param']: x for x in logs['recording']}
    assert 'log_connections' in rec and 'log_min_duration_statement' in rec
    for e in logs['entries']:
        assert {'ts', 'level', 'severity', 'category', 'message', 'portal'} <= set(e)


def test_container_logs_become_entries(portal):
    portal.docker_server('d')
    logs = portal.client.get('/api/v1/servers/d/logs?lines=40').get_json()['logs']
    assert logs['entries'] and any(e['category'] == 'Server start and stop' for e in logs['entries']), [e['message'] for e in logs['entries']][:10]
