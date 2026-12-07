"""
The portal against REAL MySQL and MariaDB servers (disposable containers on this machine only), so every feature
is proven on every engine, not only on PostgreSQL.

Beds (each engine): "unit" - run by the service manager (mysqld / mariadb); "manual" - started by hand.
Every test checks the truth inside the container (is the server process there, what the server answers).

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
    pytest.skip('set FLEETWARDEN_NATIVE_TESTS=1 to run the MySQL / MariaDB tests', allow_module_level=True)

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINES = {
    'mysql': {'image': 'fleetwarden-testbed-mysql:1', 'base': 'mysql:8.4', 'unit': 'mysqld', 'cli': 'mysql', 'daemon': 'mysqld', 'major': '8'},
    'mariadb': {'image': 'fleetwarden-testbed-mariadb:1', 'base': 'mariadb:11', 'unit': 'mariadb', 'cli': 'mariadb', 'daemon': 'mariadbd', 'major': '11'},
}
BEDS = {('mysql', 'unit'): ('fleetwarden-tb-my-unit', 22331), ('mysql', 'manual'): ('fleetwarden-tb-my-manual', 22332),
        ('mariadb', 'unit'): ('fleetwarden-tb-ma-unit', 22341), ('mariadb', 'manual'): ('fleetwarden-tb-ma-manual', 22342)}
LOGIN, SVC_PW, ROOT_PW = 'dbfleet_t_login', 'Svc-pass-1', 'Root-pass-1'
ADMIN, ADMIN_PW = 'dbadmin', 'Db-pass-1'


def dk(*args, timeout=300):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace')


def running(engine, mode):
    """The truth inside the container: is the database server process there?"""
    name = BEDS[(engine, mode)][0]
    return dk('exec', name, 'sh', '-c', f'pgrep -x {ENGINES[engine]["daemon"]}').returncode == 0


def sql(engine, mode, statement):
    name = BEDS[(engine, mode)][0]
    return dk('exec', name, 'sh', '-c', f'MYSQL_PWD={ADMIN_PW} {ENGINES[engine]["cli"]} -h 127.0.0.1 -u{ADMIN} -N -e "{statement}"').stdout.strip()


def start_by_hand(engine, mode):
    name = BEDS[(engine, mode)][0]
    if not running(engine, mode):
        d = ENGINES[engine]['daemon']
        dk('exec', name, 'sh', '-c', f'su mysql -s /bin/bash -c "nohup /usr/sbin/{d} >/dev/null 2>&1 &"; for i in $(seq 30); do [ -S /var/run/mysqld/mysqld.sock ] && break; sleep 1; done')


@pytest.fixture(scope='module')
def beds(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    for engine, e in ENGINES.items():
        if dk('image', 'inspect', e['image']).returncode != 0:
            r = dk('build', '-q', '--build-arg', f'BASE={e["base"]}', '--build-arg', f'ENGINE={engine}', '-t', e['image'],
                   os.path.join(HERE, 'testbed', 'ssh-mysql'), timeout=1200)
            assert r.returncode == 0, r.stderr[-800:]
    k = paramiko.RSAKey.generate(2048)
    path = str(tmp_path_factory.mktemp('keys') / 'id')
    k.write_private_key_file(path)
    pub = f'{k.get_name()} {k.get_base64()} test'
    for (engine, mode), (name, port) in BEDS.items():
        dk('rm', '-f', name)
        assert dk('run', '-d', '--init', '--name', name, '--label', 'fleetwarden-test=1', '-e', f'TB_MODE={mode}',
                  '-p', f'127.0.0.1:{port}:22', ENGINES[engine]['image']).returncode == 0
    end = time.time() + 180
    for (engine, mode), (name, port) in BEDS.items():
        while 'ready for start up' not in dk('logs', name).stdout:
            assert time.time() < end, f'{name} did not start: {dk("logs", name).stdout[-500:]}'
            time.sleep(1)
        dk('exec', '-u', 'root', name, 'bash', '-c',
           f'mkdir -p /home/{LOGIN}/.ssh && echo "{pub}" > /home/{LOGIN}/.ssh/authorized_keys && chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh '
           f'&& chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
        while True:
            try:
                socket.create_connection(('127.0.0.1', port), 2).close()
                break
            except OSError:
                assert time.time() < end
                time.sleep(1)
        assert running(engine, mode), f'{name}: the database is not running at the start'
    yield {'key': path}
    for name, _ in BEDS.values():
        dk('rm', '-f', name)


@pytest.fixture()
def portal(beds, home, monkeypatch):
    from fleetwarden import metrics_collector
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)

    class P:
        client = c
        key = beds['key']

        def server(self, engine, mode, **settings):
            name, port = BEDS[(engine, mode)]
            sid = f'{engine}-{mode}'
            body = {'name': sid, 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                    'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': beds['key'], 'privilege_method': 'su', **settings},
                    'passwords': {'account': SVC_PW, 'root': ROOT_PW},
                    'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}
            r = c.post('/api/v1/servers', json=body)
            assert r.status_code == 201, r.get_json()
            return sid

        def wait(self, op_id, timeout=240):
            end = time.time() + timeout
            while time.time() < end:
                o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
                if o['status'] != 'running':
                    return o
                time.sleep(1)
            raise AssertionError('operation did not finish')

        def action(self, sid, action):
            r = c.post(f'/api/v1/servers/{sid}/actions/{action}')
            assert r.status_code == 202, r.get_json()
            return self.wait(r.get_json()['operation']['id'])

    yield P()
    for engine, mode in BEDS:
        metrics_collector.forget(f'{engine}-{mode}')
        start_by_hand(engine, mode) if mode == 'manual' else (None if running(engine, mode) else dk('exec', BEDS[(engine, mode)][0], 'systemctl', 'start', ENGINES[engine]['unit']))


ALL = [(e, m) for e in ENGINES for m in ('unit', 'manual')]


@pytest.mark.parametrize('engine,mode', ALL)
def test_the_check_before_saving_finds_the_database(portal, engine, mode):
    body = {'name': 'probe', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS[(engine, mode)][1]), 'ssh_key': portal.key, 'privilege_method': 'su'},
            'passwords': {'account': SVC_PW}, 'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}
    p = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']
    assert p['reach']['ok'] and p['privilege']['ok'], p
    d = p['detected']
    assert d.get('data_dir') == '/var/lib/mysql' and str(d.get('port')) == '3306', d
    assert d.get('version', '').startswith(ENGINES[engine]['major']), d
    assert p['signin']['ok'], p['signin']


@pytest.mark.parametrize('engine,mode', ALL)
def test_health_views_and_sql_work(portal, engine, mode):
    sid = portal.server(engine, mode)
    c = portal.client
    s = c.post(f'/api/v1/servers/{sid}/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']
    dbs = c.get(f'/api/v1/servers/{sid}/databases?refresh=1').get_json()['databases']
    assert any(x['name'] == 'shop' for x in dbs), dbs
    net = c.get(f'/api/v1/servers/{sid}/networking?refresh=1').get_json()['networking']
    assert any(x['name'] in ('port', 'bind_address') for x in net['settings']), net
    params = c.get(f'/api/v1/servers/{sid}/parameters?refresh=1').get_json()
    names = {r['name'] for r in params['parameters']}
    assert 'max_connections' in names and not params['from_file'], len(names)
    logs = c.get(f'/api/v1/servers/{sid}/logs?lines=100').get_json()
    assert logs['logs']['entries'], logs
    q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': 'SELECT count(*) AS n FROM orders', 'database': 'shop'}).get_json()['result']
    assert q['ok'] and q['rows'] == [['3']], q
    w = c.post(f'/api/v1/servers/{sid}/query', json={'sql': 'SELECT 1', 'database': 'shop'}).get_json()['result']
    assert w['ok']


@pytest.mark.parametrize('engine,mode', ALL)
def test_stop_and_start_really_stop_and_start_the_database(portal, engine, mode):
    sid = portal.server(engine, mode)
    op = portal.action(sid, 'stop')
    assert op['status'] == 'success', op['output'][-10:]
    assert not running(engine, mode)
    s = portal.client.get(f'/api/v1/servers/{sid}').get_json()['server']
    assert s['status'] == 'stopped', s['health']
    op = portal.action(sid, 'start')
    assert op['status'] == 'success', op['output'][-10:]
    assert running(engine, mode)
    assert sql(engine, mode, 'SELECT count(*) FROM shop.orders') == '3'
    op = portal.action(sid, 'restart')
    assert op['status'] == 'success', op['output'][-10:]
    assert running(engine, mode)


@pytest.mark.parametrize('engine', list(ENGINES))
def test_parameters_are_changed_and_kept_like_a_managed_database(portal, engine):
    """A dynamic change is applied at once and kept across restarts; a static one waits for a restart, is shown as
    waiting, and is in effect after the portal restarts the database."""
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    name = BEDS[(engine, mode)][0]
    conf = '/etc/mysql/my.cnf' if engine == 'mariadb' else '/etc/my.cnf'
    dk('exec', name, 'cp', conf, conf + '.before_test')
    try:
        rows = {r['name']: r for r in c.get(f'/api/v1/servers/{sid}/parameters?refresh=1').get_json()['parameters']}
        assert 'max_connections' in rows and 'back_log' in rows
        assert rows['version']['apply'] == 'readonly'
        if engine == 'mariadb':
            assert rows['max_connections']['apply'] == 'dynamic' and rows['back_log']['apply'] == 'static'
            assert rows['max_connections']['description'] and rows['max_connections']['default']
        old_mc, old_bl = rows['max_connections']['value'], rows['back_log']['value']
        new_mc, new_bl = str(int(old_mc) + 7), str(int(old_bl) + 3)
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {'max_connections': new_mc, 'back_log': new_bl},
                                                                      'old_values': {'max_connections': old_mc, 'back_log': old_bl}, 'apply': 'reload'})
        assert r.status_code == 202, r.get_json()
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-12:]
        assert sql(engine, mode, 'SELECT @@max_connections') == new_mc                 # dynamic: in effect at once
        assert sql(engine, mode, 'SELECT @@back_log') == old_bl                        # static: not yet
        pend = c.get(f'/api/v1/servers/{sid}').get_json()['server']['pending']
        assert pend and pend['pending'] == 'restart' and pend['restart_required_params'] == ['back_log'], pend
        if engine == 'mariadb':
            text = dk('exec', name, 'cat', conf).stdout
            assert f'max_connections = {new_mc}' in text and f'back_log = {new_bl}' in text and '[mysqld]' in text
            assert dk('exec', name, 'sh', '-c', f'ls {conf}.fleetwarden_bkp_* | wc -l').stdout.strip() != '0'
        else:
            persisted = sql(engine, mode, "SELECT VARIABLE_VALUE FROM performance_schema.persisted_variables WHERE VARIABLE_NAME='back_log'")
            assert persisted == new_bl
            rows = {r['name']: r for r in c.get(f'/api/v1/servers/{sid}/parameters?refresh=1').get_json()['parameters']}
            assert rows['back_log']['pending_restart'] and rows['back_log']['file_value'] == new_bl
        op = portal.action(sid, 'restart')
        assert op['status'] == 'success', op['output'][-10:]
        assert sql(engine, mode, 'SELECT @@back_log') == new_bl                         # static: in effect after the restart
        assert sql(engine, mode, 'SELECT @@max_connections') == new_mc                 # dynamic: kept across the restart
        assert c.get(f'/api/v1/servers/{sid}').get_json()['server']['pending'] is None
    finally:
        if engine == 'mysql':
            sql(engine, mode, 'RESET PERSIST')
        dk('exec', name, 'cp', conf + '.before_test', conf)
        dk('exec', name, 'systemctl', 'restart', ENGINES[engine]['unit'])



@pytest.mark.parametrize('engine', list(ENGINES))
def test_a_failed_parameter_change_is_rolled_back(portal, engine):
    """Part way: a value is refused after another one was already set - the one set is put back.
    A restart that fails with the new settings - the old ones are put back and the database runs again."""
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    name = BEDS[(engine, mode)][0]
    conf = '/etc/mysql/my.cnf' if engine == 'mariadb' else '/etc/my.cnf'
    dk('exec', name, 'cp', conf, conf + '.before_test')
    try:
        if engine == 'mysql':
            sql(engine, mode, 'RESET PERSIST')
        text = dk('exec', name, 'cat', conf).stdout
        old_mc = sql(engine, mode, 'SELECT @@max_connections')
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {'max_connections': str(int(old_mc) + 5), 'wait_timeout': 'not-a-number'},
                                                                      'apply': 'reload'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back') and 'wait_timeout' in op['error'], op['error']
        assert sql(engine, mode, 'SELECT @@max_connections') == old_mc
        assert dk('exec', name, 'cat', conf).stdout == text
        if engine == 'mysql':
            assert sql(engine, mode, "SELECT COUNT(*) FROM performance_schema.persisted_variables WHERE VARIABLE_NAME = 'max_connections'") == '0'

        bad = {'lower_case_table_names': '1'} if engine == 'mysql' else {'back_log': 'abc'}     # accepted, but the server cannot start with it
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': bad, 'apply': 'restart'})
        op = portal.wait(r.get_json()['operation']['id'], timeout=400)
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-12:])
        assert running(engine, mode), op['output'][-12:]
        assert dk('exec', name, 'cat', conf).stdout == text
        if engine == 'mysql':
            assert sql(engine, mode, 'SELECT @@lower_case_table_names') == '0'
        assert c.get(f'/api/v1/servers/{sid}').get_json()['server']['pending'] is None
    finally:
        if engine == 'mysql' and running(engine, mode):
            sql(engine, mode, 'RESET PERSIST')
        dk('exec', name, 'cp', conf + '.before_test', conf)
        dk('exec', name, 'systemctl', 'restart', ENGINES[engine]['unit'])

@pytest.mark.parametrize('engine', list(ENGINES))
def test_backups_with_the_servers_own_tools(portal, engine, tmp_path):
    """mysqldump / mariadb-dump of one database and of everything (users too), compressed on this machine; a full
    instance backup needs sudo (mariadb-backup on MariaDB; on MySQL only when xtrabackup is installed)."""
    import gzip as _gzip
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    assert c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}}).status_code == 200

    def take(server, **spec):
        r = c.post(f'/api/v1/servers/{server}/backups', json=spec)
        assert r.status_code == 202, r.get_json()
        op = portal.wait(r.get_json()['operation']['id'])
        return op, c.get(f'/api/v1/servers/{server}/backups').get_json()['backups'][0]

    op, one = take(sid, kind='database', database='shop', compression='gzip', level=6)
    assert op['status'] == 'success', op['output'][-10:]
    path = os.path.join(tmp_path, sid, one['id'], 'shop.sql.gz')
    text = _gzip.open(path).read().decode('utf-8', 'replace')
    assert 'CREATE TABLE `orders`' in text and 'Dump completed' in text and 'Db-pass-1' not in one['command']
    assert ('mariadb-dump' if engine == 'mariadb' else 'mysqldump') in one['command']
    op, allb = take(sid, kind='all', compression='none')
    assert op['status'] == 'success', op['output'][-10:]
    names = {f['name'] for f in allb['files']}
    assert 'users.sql' in names and 'shop.sql' in names and 'mysql.sql' not in names
    users = open(os.path.join(tmp_path, sid, allb['id'], 'users.sql'), encoding='utf-8').read()
    assert "CREATE USER IF NOT EXISTS `dbadmin`@`127.0.0.1`" in users.replace("'", '`') and 'GRANT' in users
    r = c.post(f'/api/v1/servers/{sid}/backups/{one["id"]}/verify')
    assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
    checked = next(b for b in c.get(f'/api/v1/servers/{sid}/backups').get_json()['backups'] if b['id'] == one['id'])
    assert checked['verified']['ok'] and 'complete' in checked['verified']['results'][0]['detail']
    assert one['restore'] and ('mariadb' if engine == 'mariadb' else 'mysql') in one['restore'][0]
    op, _ = take(sid, kind='cluster', compression='none')                            # su: refused, with the reason
    assert op['status'] == 'failed' and 'needs sudo' in (op['error'] or '')
    # with a login that may use sudo: the physical backup
    body = {'name': f'{sid}-sudo', 'engine': engine, 'connection': 'ssh_password', 'address': '127.0.0.1',
            'settings': {'ssh_port': str(BEDS[(engine, mode)][1]), 'privilege_method': 'sudo'},
            'login': {'username': 'dbfleet_t_nopw', 'password': 'Nopw-pass-1'},
            'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}
    assert c.post('/api/v1/servers', json=body).status_code == 201
    op, phys = take(f'{sid}-sudo', kind='cluster', compression='gzip', level=1)
    if engine == 'mariadb':
        assert op['status'] == 'success', op['output'][-12:]
        assert phys['files'][0]['name'] == 'instance.xbstream.gz' and phys['files'][0]['size'] > 100000
        r = c.post(f'/api/v1/servers/{sid}-sudo/backups/{phys["id"]}/verify')
        assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
    else:
        assert op['status'] == 'failed' and 'xtrabackup is not installed' in (op['error'] or '')


@pytest.mark.parametrize('engine', list(ENGINES))
def test_the_portal_creates_a_read_only_user_for_the_sql_reader(portal, engine):
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    sql(engine, mode, "DROP USER IF EXISTS 'portal_reader'@'localhost', 'portal_reader'@'127.0.0.1'")
    try:
        r = c.post(f'/api/v1/servers/{sid}/reader-user', json={'username': 'portal_reader'})
        body = r.get_json()
        assert r.status_code == 201 and body['check']['ok'] is True, body
        grants = sql(engine, mode, "SHOW GRANTS FOR 'portal_reader'@'127.0.0.1'")
        assert 'SELECT' in grants and 'INSERT' not in grants and 'ALL PRIVILEGES' not in grants, grants
        q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': 'SELECT current_user() AS who', 'database': 'shop'}).get_json()['result']
        assert q['ok'] and q['rows'][0][0].startswith('portal_reader@'), q                      # the SQL reader signs in as it
        again = c.post(f'/api/v1/servers/{sid}/reader-user', json={'username': 'portal_reader'})
        assert again.status_code == 502 and 'already exists' in again.get_json()['error']
    finally:
        sql(engine, mode, "DROP USER IF EXISTS 'portal_reader'@'localhost', 'portal_reader'@'127.0.0.1'")



@pytest.mark.parametrize('engine', list(ENGINES))
def test_a_read_only_user_that_cannot_sign_in_is_rolled_back(portal, engine, monkeypatch):
    """The sign-in check of the new user fails: the user is dropped on the server and its saved password deleted."""
    from fleetwarden import ops
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    sql(engine, mode, "DROP USER IF EXISTS 'portal_blocked'@'localhost', 'portal_blocked'@'127.0.0.1'")
    monkeypatch.setattr(ops, 'sign_in_check', lambda t, ctx, as_reader=False: (False, 'Access denied (made to fail by the test)'))
    try:
        creds = len(c.get('/api/v1/credentials').get_json().get('credentials', []))
        r = c.post(f'/api/v1/servers/{sid}/reader-user', json={'username': 'portal_blocked'})
        body = r.get_json()
        assert r.status_code == 502 and body.get('rolled_back') is True and 'was removed' in body['error'], body
        assert sql(engine, mode, "SELECT COUNT(*) FROM mysql.user WHERE User = 'portal_blocked'") == '0'
        assert len(c.get('/api/v1/credentials').get_json().get('credentials', [])) == creds
        assert not c.get(f'/api/v1/servers/{sid}').get_json()['server']['settings'].get('reader_credential')
    finally:
        sql(engine, mode, "DROP USER IF EXISTS 'portal_blocked'@'localhost', 'portal_blocked'@'127.0.0.1'")

@pytest.mark.parametrize('engine', list(ENGINES))
def test_metrics_and_logs_are_read_from_the_server(portal, engine):
    mode = 'unit'
    sid = portal.server(engine, mode)
    c = portal.client
    assert c.post(f'/api/v1/servers/{sid}/metrics/collect').get_json()['status']['ok']
    time.sleep(2)
    assert c.post(f'/api/v1/servers/{sid}/metrics/collect').get_json()['status']['ok']
    m = c.get(f'/api/v1/servers/{sid}/metrics?range=1h').get_json()
    latest = {k: v[1] for k, v in (m['latest'] or {}).items()}
    assert latest.get('db_up') == 1 and latest.get('connections', 0) >= 1, latest
    assert 'qps' in {x['key'] for x in m['catalog']}
    logs = c.get(f'/api/v1/servers/{sid}/logs?lines=300').get_json()['logs']
    cats = {e['category'] for e in logs['entries']}
    assert 'Server start and stop' in cats, sorted(cats)
    assert all(e['severity'] in ('error', 'warning', 'info', 'debug') for e in logs['entries'])


@pytest.mark.parametrize('engine', list(ENGINES))
def test_the_backup_log_has_the_tools_own_output(portal, engine, tmp_path):
    sid = portal.server(engine, 'unit')
    c = portal.client
    c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}})
    r = c.post(f'/api/v1/servers/{sid}/backups', json={'kind': 'database', 'database': 'shop', 'compression': 'none'})
    assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
    b = c.get(f'/api/v1/servers/{sid}/backups').get_json()['backups'][0]
    text = '\n'.join(x[1] for x in c.get(f'/api/v1/servers/{sid}/backups/{b["id"]}/log').get_json()['lines'])
    assert 'Retrieving table structure for table `orders`' in text or 'Sending SELECT query' in text, text[-1500:]
    assert ADMIN_PW not in text


@pytest.mark.parametrize('engine', list(ENGINES))
def test_the_upgrade_advisor_reads_versions_and_repositories(portal, engine):
    sid = portal.server(engine, 'unit')
    c = portal.client
    u = c.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    assert u['manager'] in ('apt', 'microdnf') and u['server_package'], u
    assert u['server_package']['version'].split(':')[-1].startswith(ENGINES[engine]['major'] if engine == 'mysql' else '11'), u
    r = c.post(f'/api/v1/servers/{sid}/upgrades/refresh')                 # needs the internet, like a real server
    op = portal.wait(r.get_json()['operation']['id'], timeout=600)
    if op['status'] != 'success':
        pytest.skip('the package repositories could not be reached from the test container: ' + (op['error'] or '')[:200])
    u = c.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    assert u['candidate'], u


def _minor_update_rolls_back_then_succeeds(client, wait, sid, version_now, package_version, monkeypatch):
    """Shared by every engine: refresh the lists, validate, a forced failure right after the packages are installed
    (the previous packages must come back and the database run them), then the update for real."""
    from fleetwarden import ops
    r = client.post(f'/api/v1/servers/{sid}/upgrades/refresh')
    op = wait(r.get_json()['operation']['id'])
    if op['status'] != 'success':
        pytest.skip('the package repositories could not be reached from the test container: ' + (op['error'] or '')[:200])
    u = client.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    if not u['minor']:
        pytest.skip(f'the repositories offer no newer build than {u["server_package"]}')
    pre = client.post(f'/api/v1/servers/{sid}/upgrades/precheck', json={'kind': 'minor'}).get_json()['precheck']
    assert pre['ok'], pre['checks']
    before, pkg_before = version_now(), package_version()
    if pre['plan']['rollback'] == 'packages':
        real = ops.control
        state = {'failed': False}

        def fail_once(t, ctx, action, log):
            if action == 'restart' and not state['failed']:
                state['failed'] = True
                raise ops.OpError('made to fail by the test, after the packages were installed')
            return real(t, ctx, action, log)
        monkeypatch.setattr(ops, 'control', fail_once)
        r = client.post(f'/api/v1/servers/{sid}/upgrades', json={'kind': 'minor'})
        assert r.status_code == 202, r.get_json()
        op = wait(r.get_json()['operation']['id'], 1200)
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-15:])
        assert package_version() == pkg_before and version_now() == before, op['output'][-15:]
        monkeypatch.setattr(ops, 'control', real)
    r = client.post(f'/api/v1/servers/{sid}/upgrades', json={'kind': 'minor'})
    op = _follow(client, r.get_json()['operation']['id'])
    assert op['status'] == 'success', op['output'][-15:]
    assert version_now() != before and package_version() != pkg_before
    entry = client.get(f'/api/v1/servers/{sid}/activity').get_json()['entries'][0]
    assert entry['type'] == 'upgrade' and entry['from'] == before and entry['to'] == version_now(), entry
    # going back by choice: the earlier build is offered (the pre-check found it), so a downgrade puts it back
    u = client.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    assert any(v.split(':')[-1] == pkg_before.split(':')[-1] for v in u['older']), (u['older'], pkg_before)
    target = next(v for v in u['older'] if v.split(':')[-1] == pkg_before.split(':')[-1])
    pre = client.post(f'/api/v1/servers/{sid}/upgrades/precheck', json={'kind': 'downgrade', 'target': target}).get_json()['precheck']
    assert pre['ok'], pre['checks']
    r = client.post(f'/api/v1/servers/{sid}/upgrades', json={'kind': 'downgrade', 'target': target})
    op = _follow(client, r.get_json()['operation']['id'])
    assert op['status'] == 'success', op['output'][-15:]
    assert version_now() == before and package_version() == pkg_before, op['output'][-15:]
    entry = client.get(f'/api/v1/servers/{sid}/activity').get_json()['entries'][0]
    assert entry['kind'] == 'downgrade' and entry['to'] == before, entry


def _follow(client, op_id, timeout=1200):
    """Waits for an operation while reading its log, and proves the package manager's lines arrived while it ran."""
    end, live = time.time() + timeout, False
    while time.time() < end:
        o = client.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if o['status'] != 'running':
            assert live, 'no package-manager line was in the log while the operation ran: ' + repr(o['output'][-10:])
            return o
        out = o['output']
        i = next((n for n, line in enumerate(out) if line.startswith('Running: ')), None)
        live = live or (i is not None and any(line.startswith('  ') for line in out[i + 1:]))
        time.sleep(0.5)
    raise AssertionError('operation did not finish')


@pytest.mark.parametrize('engine', list(ENGINES))
def test_a_minor_update_rolls_back_on_failure_and_then_updates(portal, engine, monkeypatch):
    mode = 'unit'
    sid = portal.server(engine, mode)
    name = BEDS[(engine, mode)][0]
    query = "rpm -q --qf '%{VERSION}-%{RELEASE}' mysql-community-server-minimal mysql-community-server 2>/dev/null | grep -v 'not installed' | head -n 1" \
        if engine == 'mysql' else "dpkg-query -W -f='${Version}' mariadb-server"
    _minor_update_rolls_back_then_succeeds(
        portal.client, portal.wait, sid, lambda: sql(engine, mode, 'SELECT VERSION()').split('-')[0],
        lambda: dk('exec', name, 'sh', '-c', query).stdout.strip(), monkeypatch)


def test_a_minor_update_on_rpm_packages_rolls_back_and_then_updates(portal, beds, monkeypatch):
    """MySQL 8.4.11 from MySQL's own repository (which keeps every build), updated to the newest 8.4 build with
    microdnf: a forced failure must put 8.4.11 back (microdnf installs the exact older build), then the real update."""
    image, name, port = 'fleetwarden-testbed-mysql-old:1', 'fleetwarden-tb-my-old', 22334
    if dk('image', 'inspect', image).returncode != 0:
        r = dk('build', '-q', '--build-arg', 'BASE=mysql:8.4', '--build-arg', 'ENGINE=mysql', '--build-arg', 'PIN=8.4.11-1.el9', '-t', image,
               os.path.join(HERE, 'testbed', 'ssh-mysql'), timeout=1200)
        assert r.returncode == 0, r.stderr[-800:]
    dk('rm', '-f', name)
    assert dk('run', '-d', '--init', '--name', name, '--label', 'fleetwarden-test=1', '-e', 'TB_MODE=unit', '-p', f'127.0.0.1:{port}:22', image).returncode == 0
    try:
        end = time.time() + 180
        while 'ready for start up' not in dk('logs', name).stdout:
            assert time.time() < end
            time.sleep(1)
        pub = open(beds['key'] + '.pub').read() if os.path.exists(beds['key'] + '.pub') else None
        if pub is None:
            k = paramiko.RSAKey.from_private_key_file(beds['key'])
            pub = f'{k.get_name()} {k.get_base64()} test'
        dk('exec', '-u', 'root', name, 'bash', '-c', f'mkdir -p /home/{LOGIN}/.ssh && echo "{pub}" > /home/{LOGIN}/.ssh/authorized_keys && '
                                                    f'chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh && chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
        time.sleep(2)
        c = portal.client
        body = {'name': 'mysql-old', 'engine': 'mysql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': beds['key'], 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW, 'root': ROOT_PW}, 'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}
        assert c.post('/api/v1/servers', json=body).status_code == 201
        version = lambda: dk('exec', name, 'sh', '-c', f'MYSQL_PWD={ADMIN_PW} mysql -h 127.0.0.1 -u{ADMIN} -N -e "SELECT VERSION()"').stdout.strip()   # noqa: E731
        package = lambda: dk('exec', name, 'rpm', '-q', '--qf', '%{VERSION}-%{RELEASE}', 'mysql-community-server-minimal').stdout.strip()   # noqa: E731
        assert version() == '8.4.11' and package() == '8.4.11-1.el9'
        _minor_update_rolls_back_then_succeeds(c, portal.wait, 'mysql-old', version, package, monkeypatch)
        assert version() == '8.4.11' and package() == '8.4.11-1.el9'                      # and back down by choice
    finally:
        dk('rm', '-f', name)
