"""
Every feature on RHEL-family servers (Rocky Linux 9, dnf), for every engine, installed the way RHEL has them:
PostgreSQL 16 from PGDG (/usr/pgsql-16, /var/lib/pgsql/16/data, service postgresql-16), MySQL 8.0 and MariaDB from
AppStream (/usr/libexec/mysqld or mariadbd, /etc/my.cnf.d, services mysqld and mariadb).
Disposable containers on this machine only. Every test checks the truth inside the container.

Opt-in:  FLEETWARDEN_NATIVE_TESTS=1   (needs the Docker engine running; the first run downloads Rocky Linux 9)
"""
import gzip
import os
import socket
import subprocess
import time

import paramiko
import pytest

pytestmark = pytest.mark.native

if os.environ.get('FLEETWARDEN_NATIVE_TESTS') != '1':
    pytest.skip('set FLEETWARDEN_NATIVE_TESTS=1 to run the RHEL-family tests', allow_module_level=True)

HERE = os.path.dirname(os.path.abspath(__file__))
LOGIN, SVC_PW, ROOT_PW = 'dbfleet_t_login', 'Svc-pass-1', 'Root-pass-1'
ADMIN, ADMIN_PW = 'dbadmin', 'Db-pass-1'
BEDS = {
    'postgresql': {'name': 'fleetwarden-tb-rhel-pg', 'port': 22351, 'daemon': 'postgres', 'unit': 'postgresql-16', 'svc': 'postgres',
                   'data': '/var/lib/pgsql/16/data', 'conf': '/var/lib/pgsql/16/data/postgresql.conf', 'db_port': '5432'},
    'mysql': {'name': 'fleetwarden-tb-rhel-my', 'port': 22352, 'daemon': 'mysqld', 'unit': 'mysqld', 'svc': 'mysql',
              'data': '/var/lib/mysql', 'conf': '/etc/my.cnf', 'db_port': '3306'},
    'mariadb': {'name': 'fleetwarden-tb-rhel-ma', 'port': 22353, 'daemon': 'mariadbd', 'unit': 'mariadb', 'svc': 'mysql',
                'data': '/var/lib/mysql', 'conf': '/etc/my.cnf', 'db_port': '3306'},
}
ENGINES = list(BEDS)


def dk(*args, timeout=300):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace')


def running(engine):
    return dk('exec', BEDS[engine]['name'], 'pgrep', '-x', BEDS[engine]['daemon']).returncode == 0


def sql(engine, statement, database='shop'):
    """The truth, asked inside the container as the administrator."""
    b = BEDS[engine]
    if engine == 'postgresql':
        cmd = f'PGPASSWORD={ADMIN_PW} /usr/pgsql-16/bin/psql -h 127.0.0.1 -U {ADMIN} -d {database} -Atc "{statement}"'
    else:
        cmd = f'MYSQL_PWD={ADMIN_PW} {"mariadb" if engine == "mariadb" else "mysql"} -h 127.0.0.1 -u{ADMIN} -N -e "{statement}"'
    return dk('exec', b['name'], 'sh', '-c', cmd).stdout.strip()


@pytest.fixture(scope='module')
def beds(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    for engine in ENGINES:
        image = f'fleetwarden-testbed-rhel-{engine}:1'
        if dk('image', 'inspect', image).returncode != 0:
            r = dk('build', '-q', '--build-arg', f'ENGINE={engine}', '-t', image, os.path.join(HERE, 'testbed', 'ssh-rhel'), timeout=1800)
            assert r.returncode == 0, r.stderr[-800:]
    k = paramiko.RSAKey.generate(2048)
    path = str(tmp_path_factory.mktemp('keys') / 'id')
    k.write_private_key_file(path)
    pub = f'{k.get_name()} {k.get_base64()} test'
    for engine, b in BEDS.items():
        dk('rm', '-f', b['name'])
        # RHEL's mysqld carries the file capability cap_sys_nice; a real server allows it, so does this container
        assert dk('run', '-d', '--init', '--cap-add', 'SYS_NICE', '--name', b['name'], '--label', 'fleetwarden-test=1',
                  '-p', f'127.0.0.1:{b["port"]}:22', f'fleetwarden-testbed-rhel-{engine}:1').returncode == 0
    end = time.time() + 240
    for engine, b in BEDS.items():
        while 'ready for start up' not in dk('logs', b['name']).stdout:
            assert time.time() < end, f'{b["name"]} did not start: {dk("logs", b["name"]).stdout[-500:]}'
            time.sleep(1)
        dk('exec', '-u', 'root', b['name'], 'bash', '-c',
           f'mkdir -p /home/{LOGIN}/.ssh && echo "{pub}" > /home/{LOGIN}/.ssh/authorized_keys && chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh '
           f'&& chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
        while True:
            try:
                socket.create_connection(('127.0.0.1', b['port']), 2).close()
                break
            except OSError:
                assert time.time() < end
                time.sleep(1)
        assert running(engine), f'{b["name"]}: the database is not running at the start'
        assert sql(engine, 'SELECT count(*) FROM shop.orders' if engine != 'postgresql' else 'SELECT count(*) FROM orders') == '3'
    yield {'key': path}
    for b in BEDS.values():
        dk('rm', '-f', b['name'])


@pytest.fixture()
def portal(beds, home):
    from fleetwarden import metrics_collector
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)

    class P:
        client = c
        key = beds['key']

        @staticmethod
        def body(engine, name=None):
            return {'name': name or f'rhel-{engine}', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                    **({'version': '16'} if engine == 'postgresql' else {}),
                    'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS[engine]['port']), 'ssh_key': beds['key'], 'privilege_method': 'su'},
                    'passwords': {'account': SVC_PW, 'root': ROOT_PW},
                    'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}

        def server(self, engine):
            r = c.post('/api/v1/servers', json=self.body(engine))
            assert r.status_code == 201, r.get_json()
            return f'rhel-{engine}'

        def wait(self, op_id, timeout=300):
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
    for engine, b in BEDS.items():
        metrics_collector.forget(f'rhel-{engine}')
        if not running(engine):
            dk('exec', b['name'], 'systemctl', 'start', b['unit'])


@pytest.mark.parametrize('engine', ENGINES)
def test_the_check_before_saving_finds_the_database_where_rhel_keeps_it(portal, engine):
    b = BEDS[engine]
    p = portal.client.post('/api/v1/servers/probe', json=portal.body(engine, 'probe')).get_json()['probe']
    assert p['reach']['ok'] and p['privilege']['ok'], p
    d = p['detected']
    assert d.get('data_dir', '').rstrip('/') == b['data'] and str(d.get('port')) == b['db_port'], d
    assert d.get('version', '').startswith({'postgresql': '16', 'mysql': '8.0', 'mariadb': '10.'}[engine]), d
    assert p['signin']['ok'], p['signin']


@pytest.mark.parametrize('engine', ENGINES)
def test_health_views_sql_metrics_and_logs(portal, engine):
    sid = portal.server(engine)
    c = portal.client
    s = c.post(f'/api/v1/servers/{sid}/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']
    dbs = c.get(f'/api/v1/servers/{sid}/databases?refresh=1').get_json()['databases']
    assert any(x['name'] == 'shop' for x in dbs), dbs
    params = c.get(f'/api/v1/servers/{sid}/parameters?refresh=1').get_json()
    assert 'max_connections' in {r['name'] for r in params['parameters']} and not params['from_file']
    q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': 'SELECT count(*) AS n FROM orders', 'database': 'shop'}).get_json()['result']
    assert q['ok'] and q['rows'] == [['3']], q
    assert c.post(f'/api/v1/servers/{sid}/metrics/collect').get_json()['status']['ok']
    logs = c.get(f'/api/v1/servers/{sid}/logs?lines=200').get_json()['logs']
    assert logs['entries'], logs
    where = {'postgresql': '/var/lib/pgsql/16/data/log/', 'mysql': '/var/log/mysql/mysqld.log', 'mariadb': '/var/log/mariadb/mariadb.log'}[engine]
    assert logs['source'].startswith(where), logs['source']


@pytest.mark.parametrize('engine', ENGINES)
def test_stop_start_and_restart_really_happen(portal, engine):
    sid = portal.server(engine)
    op = portal.action(sid, 'stop')
    assert op['status'] == 'success', op['output'][-10:]
    assert not running(engine)
    assert portal.client.get(f'/api/v1/servers/{sid}').get_json()['server']['status'] == 'stopped'
    op = portal.action(sid, 'start')
    assert op['status'] == 'success', op['output'][-10:]
    assert running(engine)
    op = portal.action(sid, 'restart')
    assert op['status'] == 'success', op['output'][-10:]
    assert running(engine) and sql(engine, 'SELECT 1') == '1'


BAD_VALUE = {'postgresql': {'work_mem': 'lots'}, 'mysql': {'max_connections': '157', 'wait_timeout': 'not-a-number'},
             'mariadb': {'max_connections': '157', 'wait_timeout': 'not-a-number'}}
CANNOT_START = {'postgresql': {'shared_preload_libraries': 'fleetwarden_no_such_library'}, 'mysql': {'lower_case_table_names': '1'},
                'mariadb': {'back_log': 'abc'}}


@pytest.mark.parametrize('engine', ENGINES)
def test_parameter_changes_apply_and_roll_back(portal, engine):
    """A good change is applied and listed for Undo; a refused value and a value the database cannot start with are
    rolled back, and the database runs with the previous settings (its own reason is reported)."""
    b = BEDS[engine]
    sid = portal.server(engine)
    c = portal.client
    dk('exec', b['name'], 'cp', '-p', b['conf'], b['conf'] + '.before_test')
    try:
        if engine == 'mysql':
            sql(engine, 'RESET PERSIST')
        text = dk('exec', b['name'], 'cat', b['conf']).stdout
        old_mc = sql(engine, 'SHOW max_connections' if engine == 'postgresql' else 'SELECT @@max_connections')
        name, new = ('work_mem', '6MB') if engine == 'postgresql' else ('max_connections', str(int(old_mc) + 3))
        before = sql(engine, f'SHOW {name}' if engine == 'postgresql' else f'SELECT @@{name}')
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {name: new}, 'old_values': {name: before}, 'apply': 'reload'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-10:]
        assert sql(engine, f'SHOW {name}' if engine == 'postgresql' else f'SELECT @@{name}') == new
        hist = c.get(f'/api/v1/servers/{sid}/parameters/history').get_json()['changes'][0]
        assert hist['changes'] == [{'name': name, 'new': new, 'old': before}]
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {name: before}, 'apply': 'reload'})    # Undo
        assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
        assert sql(engine, f'SHOW {name}' if engine == 'postgresql' else f'SELECT @@{name}') == before
        if engine == 'mysql':
            sql(engine, 'RESET PERSIST')
        dk('exec', b['name'], 'sh', '-c', f'cat {b["conf"]}.before_test > {b["conf"]}')

        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': BAD_VALUE[engine], 'apply': 'reload'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), op['error']
        assert dk('exec', b['name'], 'cat', b['conf']).stdout == text
        assert sql(engine, 'SHOW max_connections' if engine == 'postgresql' else 'SELECT @@max_connections') == old_mc

        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': CANNOT_START[engine], 'apply': 'restart'})
        op = portal.wait(r.get_json()['operation']['id'], timeout=400)
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-14:])
        assert 'did not start with the new settings:' in op['error'], op['error']            # the database's own reason
        assert running(engine) and sql(engine, 'SELECT 1') == '1', op['output'][-14:]
        assert dk('exec', b['name'], 'cat', b['conf']).stdout == text
        assert c.get(f'/api/v1/servers/{sid}').get_json()['server']['pending'] is None
    finally:
        if engine == 'mysql' and running(engine):
            sql(engine, 'RESET PERSIST')
        dk('exec', b['name'], 'sh', '-c', f'cat {b["conf"]}.before_test > {b["conf"]}')
        dk('exec', b['name'], 'systemctl', 'restart', b['unit'])


@pytest.mark.parametrize('engine', ENGINES)
def test_backups_with_the_servers_own_tools(portal, engine, tmp_path):
    sid = portal.server(engine)
    c = portal.client
    assert c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}}).status_code == 200
    r = c.post(f'/api/v1/servers/{sid}/backups', json={'kind': 'database', 'database': 'shop', 'compression': 'gzip', 'level': 6,
                                                      **({'format': 'plain'} if engine == 'postgresql' else {})})
    assert r.status_code == 202, r.get_json()
    op = portal.wait(r.get_json()['operation']['id'])
    assert op['status'] == 'success', op['output'][-12:]
    one = c.get(f'/api/v1/servers/{sid}/backups').get_json()['backups'][0]
    files = [f['name'] for f in one['files']]
    data = gzip.open(os.path.join(tmp_path, sid, one['id'], files[0])).read().decode('utf-8', 'replace')
    assert 'orders' in data and ADMIN_PW not in one['command'], (files, one['command'])
    assert ('/usr/pgsql-16/bin/pg_dump' if engine == 'postgresql' else 'mariadb-dump' if engine == 'mariadb' else 'mysqldump') in one['command']
    r = c.post(f'/api/v1/servers/{sid}/backups/{one["id"]}/verify')
    assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'


@pytest.mark.parametrize('engine', ENGINES)
def test_read_only_user_for_the_sql_reader(portal, engine):
    sid = portal.server(engine)
    c = portal.client
    drop = 'DROP ROLE IF EXISTS portal_reader' if engine == 'postgresql' else "DROP USER IF EXISTS 'portal_reader'@'localhost', 'portal_reader'@'127.0.0.1'"
    sql(engine, drop)
    try:
        r = c.post(f'/api/v1/servers/{sid}/reader-user', json={'username': 'portal_reader'})
        body = r.get_json()
        assert r.status_code == 201 and body['check']['ok'] is True, body
        who = 'SELECT current_user AS who' if engine == 'postgresql' else 'SELECT current_user() AS who'
        q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': who, 'database': 'shop'}).get_json()['result']
        assert q['ok'] and q['rows'][0][0].startswith('portal_reader'), q
    finally:
        sql(engine, drop)


@pytest.mark.parametrize('engine', ENGINES)
def test_the_upgrade_advisor_uses_dnf(portal, engine):
    sid = portal.server(engine)
    c = portal.client
    u = c.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    assert u['manager'] == 'dnf' and 'Rocky' in u['os'], u
    pkg = u['server_package']
    assert pkg and pkg['name'] == {'postgresql': 'postgresql16-server', 'mysql': 'mysql-server', 'mariadb': 'mariadb-server'}[engine], u
    if engine == 'postgresql':
        assert 16 in u['majors_installed'] or u['majors_installed'] == [16], u
    r = c.post(f'/api/v1/servers/{sid}/upgrades/refresh')                 # needs the internet, like a real server
    op = portal.wait(r.get_json()['operation']['id'], timeout=900)
    if op['status'] != 'success':
        pytest.skip('the package repositories could not be reached from the test container: ' + (op['error'] or '')[:200])
    u = c.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']
    assert u['candidate'], u
    if engine == 'postgresql':
        assert u['majors_available'] and min(u['majors_available']) > 16, u        # PGDG offers 17, 18 ...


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


@pytest.mark.parametrize('engine', ENGINES)
def test_a_minor_update_rolls_back_on_failure_and_then_updates(portal, engine, monkeypatch):
    sid = portal.server(engine)
    pkg = {'postgresql': 'postgresql16-server', 'mysql': 'mysql-server', 'mariadb': 'mariadb-server'}[engine]
    _minor_update_rolls_back_then_succeeds(
        portal.client, portal.wait, sid,
        lambda: sql(engine, 'SHOW server_version' if engine == 'postgresql' else 'SELECT VERSION()').split()[0].split('-')[0],
        lambda: dk('exec', BEDS[engine]['name'], 'rpm', '-q', '--qf', '%{VERSION}-%{RELEASE}', pkg).stdout.strip(), monkeypatch)


@pytest.mark.parametrize('engine', ENGINES)
def test_validate_only_changes_nothing(portal, engine):
    sid = portal.server(engine)
    c = portal.client
    pkg = {'postgresql': 'postgresql16-server', 'mysql': 'mysql-server', 'mariadb': 'mariadb-server'}[engine]
    before = dk('exec', BEDS[engine]['name'], 'rpm', '-qa').stdout
    p = c.post(f'/api/v1/servers/{sid}/upgrades/precheck', json={'kind': 'minor'}).get_json()['precheck']
    names = {x['name']: x for x in p['checks']}
    assert names['Package manager']['ok'] and names['Root rights']['ok'] and names['Database running']['ok'], p['checks']
    assert names['Installed from packages']['detail'].startswith(pkg), p['checks']
    if engine == 'postgresql':
        m = c.post(f'/api/v1/servers/{sid}/upgrades/precheck', json={'kind': 'major', 'target': '99'}).get_json()['precheck']
        assert not m['ok'] and any(x['name'] == 'Target version offered' and not x['ok'] for x in m['checks'])
        assert any(x['name'] == 'Space for the backup' and not x['ok'] and 'No backup folder' in x['detail'] for x in m['checks'])
    assert dk('exec', BEDS[engine]['name'], 'rpm', '-qa').stdout == before                 # nothing was installed
    r = c.post(f'/api/v1/servers/{sid}/upgrades', json={'kind': 'major', 'target': '17'})
    assert r.status_code == 422                                                             # not run yet: validated only


@pytest.mark.parametrize('engine', ENGINES)
def test_what_a_full_cluster_backup_needs_is_checked(portal, engine):
    """pg_basebackup: wal_level, a free WAL sender, REPLICATION, a replication line in pg_hba.conf; archive mode is
    optional (information only). mariadb-backup / xtrabackup: the program, sudo, the backup privileges."""
    b = BEDS[engine]
    sid = portal.server(engine)
    c = portal.client
    r = c.get(f'/api/v1/servers/{sid}/backups/requirements').get_json()['requirements']
    names = {x['name']: x for x in r['checks']}
    if engine == 'postgresql':
        assert r['ok'], r['checks']
        assert names['wal_level']['ok'] and names['WAL sender free']['ok'] and names['Replication right']['ok']
        assert names['pg_hba.conf replication line']['ok'] and 'replication' in names['pg_hba.conf replication line']['detail']
        assert not names['Archive mode (optional)']['blocking'] and 'not needed' in names['Archive mode (optional)']['detail']
        hba = f'{b["data"]}/pg_hba.conf'
        dk('exec', '-u', 'postgres', b['name'], 'sh', '-c', f'cp {hba} {hba}.before_test && grep -v replication {hba}.before_test > {hba} && /usr/pgsql-16/bin/pg_ctl -D {b["data"]} reload')
        try:
            r = c.get(f'/api/v1/servers/{sid}/backups/requirements').get_json()['requirements']
            line = next(x for x in r['checks'] if x['name'] == 'pg_hba.conf replication line')
            assert not r['ok'] and not line['ok'] and 'host replication dbadmin 127.0.0.1/32' in line['detail'], r['checks']
        finally:
            dk('exec', '-u', 'postgres', b['name'], 'sh', '-c', f'cp {hba}.before_test {hba} && /usr/pgsql-16/bin/pg_ctl -D {b["data"]} reload')
    else:
        prog = 'mariadb-backup' if engine == 'mariadb' else 'xtrabackup'
        assert names[prog]['ok'] == (engine == 'mariadb'), names[prog]                  # RHEL ships mariadb-backup, not xtrabackup
        assert not names['sudo']['ok'] and not r['ok']                                   # this entry uses su
        assert names['Backup privileges']['ok'], names['Backup privileges']             # dbadmin has ALL PRIVILEGES


def test_validate_checks_the_backup_space_and_a_refused_upgrade_changes_nothing(portal, tmp_path, monkeypatch):
    """Too little room for the backup taken first: Validate says so, the upgrade does not start (nothing installed,
    nothing backed up), and what the repositories offer is still known afterwards (the marker on Overview)."""
    import collections
    import shutil
    sid = portal.server('postgresql')
    c = portal.client
    tmp_path = tmp_path / 'backups'
    tmp_path.mkdir()
    assert c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}}).status_code == 200
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, 'disk_usage', lambda p: collections.namedtuple('u', 'total used free')(10, 9, 1) if str(tmp_path) in str(p) else real(p))
    p = c.post(f'/api/v1/servers/{sid}/upgrades/precheck', json={'kind': 'minor', 'backup': True}).get_json()['precheck']
    space = next(x for x in p['checks'] if x['name'] == 'Space for the backup')
    assert not p['ok'] and not space['ok'] and 'free in' in space['detail'], p['checks']
    before = dk('exec', BEDS['postgresql']['name'], 'rpm', '-qa').stdout
    assert c.get(f'/api/v1/servers/{sid}/upgrades').get_json()['upgrades']                      # looked once: kept
    r = c.post(f'/api/v1/servers/{sid}/upgrades', json={'kind': 'minor', 'backup': True})
    op = portal.wait(r.get_json()['operation']['id'])
    assert op['status'] == 'failed' and 'did not start; nothing was changed' in op['error'], op['error']
    assert dk('exec', BEDS['postgresql']['name'], 'rpm', '-qa').stdout == before
    assert not any(files for _, _, files in os.walk(tmp_path))                                  # no backup was taken
    kept = c.get(f'/api/v1/servers/{sid}/upgrades?cached=1').get_json()
    assert kept['upgrades'] and kept['upgrades']['running'].startswith('16.'), kept
