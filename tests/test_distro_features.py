"""
Everything the portal does (not only upgrades), on every Linux distribution family, for every engine, installed the
way each distribution ships it - the same disposable containers as test_distros.py.

Each bed runs every step and the report says, per step, OK or what went wrong (one failing step does not hide the
others); the test fails if any step failed. Every step checks the truth inside the container.

Opt-in:  FLEETWARDEN_DISTRO_TESTS=1                 (Docker; builds the images on first use)
Report:  FLEETWARDEN_FEATURE_REPORT=<file.json>
Subset:  FLEETWARDEN_DISTRO_ONLY=<bed id>,<bed id>
"""
import gzip
import json
import os
import time

import pytest

from test_distros import BEDS, LOGIN, ONLY, _bed, dk

pytestmark = pytest.mark.native

ADMIN, ADMIN_PW = 'dbadmin', 'Db-pass-1'
REPORT = {}
BAD_VALUE = {'postgresql': {'work_mem': 'lots'}, 'mysql': {'max_connections': '157', 'wait_timeout': 'not-a-number'},
             'mariadb': {'max_connections': '157', 'wait_timeout': 'not-a-number'}}
CANNOT_START = {'postgresql': {'shared_preload_libraries': 'fleetwarden_no_such_library'}, 'mysql': {'lower_case_table_names': '1'},
                'mariadb': {'back_log': 'abc'}}
CONFIG_FILES = ('/etc/my.cnf /etc/my.cnf.d/* /etc/mysql/my.cnf /etc/mysql/*.cnf /etc/mysql/conf.d/* /etc/mysql/mysql.conf.d/* '
                '/etc/mysql/mariadb.conf.d/* /etc/postgresql/*/main/postgresql.conf')


@pytest.fixture(scope='module')
def key(tmp_path_factory):
    import paramiko
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    k = paramiko.RSAKey.generate(2048)
    path = str(tmp_path_factory.mktemp('keys') / 'id')
    k.write_private_key_file(path)
    yield path, f'{k.get_name()} {k.get_base64()} test'
    out = os.environ.get('FLEETWARDEN_FEATURE_REPORT')
    if out:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(REPORT, f, indent=1)


@pytest.mark.parametrize('bed', [b for b in BEDS if not ONLY or b[0] in ONLY], ids=[b[0] for b in BEDS if not ONLY or b[0] in ONLY])
def test_every_feature_on_this_distribution(bed, key, home, tmp_path):
    from fleetwarden.app import create_app
    bed_id, base, engine, source, manager = bed
    rep = REPORT.setdefault(bed_id, {'engine': engine, 'base': base, 'source': source})
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    pg = engine == 'postgresql'
    # like many real servers: logging in prints something (a greeting, "Last login"). The portal works through
    # su - (a login), so nothing it reads may pick those words up - for the database account and for root.
    for acct in ('postgres' if pg else 'mysql', 'root'):
        dk('exec', '-u', 'root', name, 'sh', '-c',
           f'h=$(getent passwd {acct} | cut -d: -f6); [ -n "$h" ] && [ -d "$h" ] && '
           'printf "echo Welcome to the database server\\necho Last login: Thu Nov 20 10:00:00 2026 from 10.0.0.5\\n" >> "$h/.bash_profile" && '
           f'chown {acct} "$h/.bash_profile"; true')
    daemon = 'postgres' if pg else os.path.basename(env['DAEMON'])
    data = env['DATA']
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    body = {'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
            'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
            'db_logins': {'admin': {'username': ADMIN, 'password': ADMIN_PW}}}
    sid = 's'

    def sql(statement, database='shop'):
        """The truth, asked inside the container."""
        if pg:
            cmd = f'PGPASSWORD={ADMIN_PW} {env["PGBIN"]}/psql -h 127.0.0.1 -U {ADMIN} -d {database} -Atc "{statement}"'
        else:
            cmd = f'MYSQL_PWD={ADMIN_PW} $(command -v mariadb || command -v mysql) -h 127.0.0.1 -u{ADMIN} -N -e "{statement}"'
        return dk('exec', name, 'sh', '-c', cmd).stdout.strip()

    def show(param):
        return sql(f'SHOW {param}' if pg else f'SELECT @@{param}')

    def running():
        return dk('exec', name, 'pgrep', '-x', daemon).returncode == 0

    def wait(op_id, timeout=400):
        end = time.time() + timeout
        while time.time() < end:
            o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
            if o['status'] != 'running':
                return o
            time.sleep(1)
        raise AssertionError('the operation did not finish')

    def action(what):
        r = c.post(f'/api/v1/servers/{sid}/actions/{what}')
        assert r.status_code == 202, r.get_json()
        return wait(r.get_json()['operation']['id'])

    def config_sums():
        files = f'{CONFIG_FILES} {data}/postgresql.conf {data}/postgresql.auto.conf'
        return dk('exec', name, 'sh', '-c', f'for f in {files}; do [ -f "$f" ] && md5sum "$f"; done; true').stdout

    def ensure_running():
        if not running():
            dk('exec', name, 'systemctl', 'start', env['UNIT'])

    failed = []

    def step(title, fn):
        try:
            rep[title] = fn() or 'OK'
        except BaseException as exc:          # noqa: BLE001 - every step is reported, the next one still runs
            rep[title] = f'FAILED: {str(exc)[:500]}'
            failed.append(title)
            ensure_running()

    # ---------------------------------------------------------------------------------------------------------
    def probe():
        p = c.post('/api/v1/servers/probe', json={**body, 'name': 'probe'}).get_json()['probe']
        assert p['reach']['ok'] and p['privilege']['ok'] and p['signin']['ok'], p
        d = p['detected']
        assert d.get('data_dir', '').rstrip('/') == data, d
        assert str(d.get('port')) == ('5432' if pg else '3306'), d
        assert d.get('version'), d
        r = c.post('/api/v1/servers', json=body)
        assert r.status_code == 201, r.get_json()
        s = c.post(f'/api/v1/servers/{sid}/health-check').get_json()['server']
        assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']
        return f"OK: version {d['version']}, data {data}, port {d['port']}"
    step('found and added', probe)
    if failed:
        dk('rm', '-f', name)
        pytest.fail('the server could not be added: ' + rep['found and added'])

    def views():
        dbs = c.get(f'/api/v1/servers/{sid}/databases?refresh=1').get_json()['databases']
        assert any(x['name'] == 'shop' for x in dbs), dbs
        params = c.get(f'/api/v1/servers/{sid}/parameters?refresh=1').get_json()
        assert 'max_connections' in {r['name'] for r in params['parameters']} and not params['from_file'], params.get('from_file')
        q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': 'SELECT count(*) AS n FROM orders', 'database': 'shop'}).get_json()['result']
        assert q['ok'] and q['rows'] == [['3']], q
        r = c.get(f'/api/v1/servers/{sid}/networking?refresh=1')
        assert r.status_code == 200 and r.get_json()['networking'], r.get_json()
    step('databases, parameters, SQL, networking', views)

    def metrics():
        st = c.post(f'/api/v1/servers/{sid}/metrics/collect').get_json()['status']
        assert st['ok'], st
    step('metrics', metrics)

    def logs():
        lg = c.get(f'/api/v1/servers/{sid}/logs?lines=200').get_json()['logs']
        assert lg['entries'], lg
        return f"OK: read from {lg['source']}"
    step('logs', logs)

    def stop_start_restart():
        op = action('stop')
        assert op['status'] == 'success', op['output'][-10:]
        assert not running(), 'still running after Stop'
        assert c.get(f'/api/v1/servers/{sid}').get_json()['server']['status'] == 'stopped'
        op = action('start')
        assert op['status'] == 'success', op['output'][-10:]
        assert running(), 'not running after Start'
        op = action('restart')
        assert op['status'] == 'success', op['output'][-10:]
        assert running() and sql('SELECT 1') == '1'
    step('stop, start, restart', stop_start_restart)

    def parameters():
        if engine == 'mysql':
            sql('RESET PERSIST')
        old_mc = show('max_connections')
        pname, new = ('work_mem', '6MB') if pg else ('max_connections', str(int(old_mc) + 3))
        before = show(pname)
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {pname: new}, 'old_values': {pname: before}, 'apply': 'reload'})
        op = wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-10:]
        assert show(pname) == new, 'the change did not take effect'
        assert not [x for x in op['output'] if x.startswith('WARNING')], op['output']
        op = action('restart')
        assert op['status'] == 'success', op['output'][-10:]
        assert show(pname) == new, 'the change was lost at the restart (not kept where the server reads its settings)'
        hist = c.get(f'/api/v1/servers/{sid}/parameters/history').get_json()['changes'][0]
        assert hist['changes'] == [{'name': pname, 'new': new, 'old': before}], hist
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': {pname: before}, 'apply': 'reload'})     # Undo
        assert wait(r.get_json()['operation']['id'])['status'] == 'success'
        assert show(pname) == before, 'Undo did not put the value back'

        sums = config_sums()
        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': BAD_VALUE[engine], 'apply': 'reload'})
        op = wait(r.get_json()['operation']['id'])
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), ('refused value', op['error'], op['output'][-12:])
        assert config_sums() == sums, 'a refused value left the configuration files changed'
        assert show('max_connections') == old_mc, 'a refused value left max_connections changed'

        r = c.post(f'/api/v1/servers/{sid}/parameters/changes', json={'params': CANNOT_START[engine], 'apply': 'restart'})
        op = wait(r.get_json()['operation']['id'], timeout=500)
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), ('cannot start', op['error'], op['output'][-14:])
        assert running() and sql('SELECT 1') == '1', ('not running after the rollback', op['output'][-14:])
        assert config_sums() == sums, 'a value the database cannot start with left the configuration files changed'
        assert c.get(f'/api/v1/servers/{sid}').get_json()['server']['pending'] is None
        said = 'the database\'s own reason shown' if 'did not start with the new settings:' in op['error'] else 'NO reason from the database'
        return f'OK: change + Undo; refused value rolled back; cannot-start value rolled back ({said})'
    step('parameter change, Undo, rollback', parameters)
    if engine == 'mysql' and running():
        sql('RESET PERSIST')

    def backup():
        assert c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}}).status_code == 200
        r = c.post(f'/api/v1/servers/{sid}/backups', json={'kind': 'database', 'database': 'shop', 'compression': 'gzip', 'level': 6,
                                                          **({'format': 'plain'} if pg else {})})
        assert r.status_code == 202, r.get_json()
        op = wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-12:]
        one = c.get(f'/api/v1/servers/{sid}/backups').get_json()['backups'][0]
        files = [f['name'] for f in one['files']]
        text = gzip.open(os.path.join(tmp_path, sid, one['id'], files[0])).read().decode('utf-8', 'replace')
        assert 'orders' in text and ADMIN_PW not in one['command'], (files, one['command'])
        r = c.post(f'/api/v1/servers/{sid}/backups/{one["id"]}/verify')
        assert wait(r.get_json()['operation']['id'])['status'] == 'success', 'verify failed'
        return f"OK: {one['command'].split()[0]}"
    step('database backup and verify', backup)

    def cluster_backup_check():
        r = c.get(f'/api/v1/servers/{sid}/backups/requirements').get_json()['requirements']
        assert r['checks'], r
        bad = [x['name'] for x in r['checks'] if x['blocking'] and not x['ok']]
        return 'OK: all met' if r['ok'] else 'OK (checked): not met here - ' + ', '.join(bad)
    step('full cluster backup requirements', cluster_backup_check)

    def reader():
        drop = 'DROP ROLE IF EXISTS portal_reader' if pg else "DROP USER IF EXISTS 'portal_reader'@'localhost', 'portal_reader'@'127.0.0.1'"
        sql(drop)
        try:
            r = c.post(f'/api/v1/servers/{sid}/reader-user', json={'username': 'portal_reader'})
            b = r.get_json()
            assert r.status_code == 201 and b['check']['ok'] is True, b
            who = 'SELECT current_user AS who' if pg else 'SELECT current_user() AS who'
            q = c.post(f'/api/v1/servers/{sid}/query', json={'sql': who, 'database': 'shop'}).get_json()['result']
            assert q['ok'] and q['rows'][0][0].startswith('portal_reader'), q
        finally:
            sql(drop)
    step('read-only user for the SQL page', reader)

    dk('rm', '-f', name)
    rep['result'] = 'PASSED' if not failed else 'FAILED: ' + ', '.join(failed)
    assert not failed, {k: rep[k] for k in failed}
