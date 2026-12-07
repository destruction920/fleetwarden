"""
Start / stop / restart / reload against a server whose database REALLY starts and stops (testbed v3).

Two disposable servers on this machine only:
  * "unit":   PostgreSQL run by the system service postgresql-16;
  * "manual": PostgreSQL started by hand with pg_ctl, while a postgresql-16 unit file exists but does not run it
              (the case where a portal that trusts the unit would claim "stopped" and stop nothing).
Every test checks the database process inside the container, not what the portal or a tool reported.

Opt-in:  FLEETWARDEN_NATIVE_TESTS=1   (needs the Docker engine running)
"""
import os
import re
import socket
import subprocess
import time

import paramiko
import pytest

pytestmark = pytest.mark.native

if os.environ.get('FLEETWARDEN_NATIVE_TESTS') != '1':
    pytest.skip('set FLEETWARDEN_NATIVE_TESTS=1 to run the start/stop tests', allow_module_level=True)

IMAGE = 'fleetwarden-testbed-ssh:3'
HERE = os.path.dirname(os.path.abspath(__file__))
BEDS = {'unit': ('fleetwarden-tb-ctl-unit', 22321), 'manual': ('fleetwarden-tb-ctl-manual', 22322), 'hidden': ('fleetwarden-tb-ctl-hidden', 22323)}
LOGIN, SVC_PW, ROOT_PW = 'dbfleet_t_login', 'Svc-pass-1', 'Root-pass-1'
DATA = '/var/lib/postgresql/data'
PG_CTL = '/usr/lib/postgresql/16/bin/pg_ctl'


def dk(*args, timeout=300):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace')


def pg_running(container):
    """The truth, read inside the container: is a PostgreSQL main process running?"""
    return dk('exec', '-u', 'postgres', container, PG_CTL, '-D', DATA, 'status').returncode == 0


def main_pid(container):
    return dk('exec', container, 'sh', '-c', f'head -n 1 {DATA}/postmaster.pid 2>/dev/null').stdout.strip()


def unit_calls(container):
    return dk('exec', container, 'sh', '-c', 'cat /run/shim/calls.log 2>/dev/null').stdout


@pytest.fixture(scope='module')
def beds(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    if dk('image', 'inspect', IMAGE).returncode != 0:
        assert dk('build', '-q', '-t', IMAGE, os.path.join(HERE, 'testbed', 'ssh-postgres-v3'), timeout=900).returncode == 0
    k = paramiko.RSAKey.generate(2048)
    path = str(tmp_path_factory.mktemp('keys') / 'id')
    k.write_private_key_file(path)
    pub = f'{k.get_name()} {k.get_base64()} test'
    for mode, (name, port) in BEDS.items():
        dk('rm', '-f', name)
        assert dk('run', '-d', '--init', '--name', name, '--label', 'fleetwarden-test=1', '-e', f'TB_MODE={"unit" if mode == "hidden" else mode}', '-e', f'TB_HIDEPID={1 if mode == "hidden" else 0}', '-p', f'127.0.0.1:{port}:22', IMAGE).returncode == 0
    end = time.time() + 120
    for mode, (name, port) in BEDS.items():
        while 'init process complete' not in dk('logs', name).stdout:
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
        assert pg_running(name), f'{name}: PostgreSQL is not running at the start'
    yield {'key': path}
    for name, _ in BEDS.values():
        dk('rm', '-f', name)


@pytest.fixture()
def portal(beds, home, monkeypatch):
    from fleetwarden import metrics_collector, secrets_vault
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    monkeypatch.setattr(secrets_vault, '_password', None, raising=False)
    monkeypatch.setattr(secrets_vault, '_root_password', None, raising=False)
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)

    class P:
        client = c
        key = beds['key']

        def server(self, mode, **settings):
            name, port = BEDS[mode]
            body = {'name': mode, 'engine': 'postgresql', 'version': '16', 'connection': 'ssh', 'address': '127.0.0.1',
                    'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': beds['key'], 'privilege_method': 'su', **settings}}
            r = c.post('/api/v1/servers', json=body)
            assert r.status_code == 201, r.get_json()
            return name

        def passwords(self, mode, account=SVC_PW, root=ROOT_PW):
            pw = {k: v for k, v in (('account', account), ('root', root)) if v}
            assert c.patch(f'/api/v1/servers/{mode}', json={'passwords': pw}).status_code == 200

        def wait(self, op_id, timeout=180):
            end = time.time() + timeout
            while time.time() < end:
                o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
                if o['status'] != 'running':
                    return o
                time.sleep(1)
            raise AssertionError('operation did not finish')

        def action(self, mode, action):
            r = c.post(f'/api/v1/servers/{mode}/actions/{action}')
            assert r.status_code == 202, r.get_json()
            return self.wait(r.get_json()['operation']['id'])

    yield P()
    for mode in BEDS:
        metrics_collector.forget(mode)
    for name, _ in BEDS.values():          # leave every database running for the next test
        if not pg_running(name):
            dk('exec', '-u', 'postgres', name, PG_CTL, '-D', DATA, '-l', '/dev/null', '-w', 'start')


def started_by_hand(container):
    """Puts the database back in the "started by hand" state: running, and not under the unit."""
    dk('exec', container, 'systemctl', 'stop', 'postgresql-16')
    if not pg_running(container):
        dk('exec', '-u', 'postgres', container, PG_CTL, '-D', DATA, '-l', '/dev/null', '-w', 'start')
    assert pg_running(container) and not dk('exec', container, 'test', '-f', '/run/shim/postgresql-16.managed').returncode == 0
    dk('exec', container, 'rm', '-f', '/run/shim/calls.log')      # only what the portal does from here on counts


def out(op):
    return '\n'.join(op['output'])


def test_a_database_run_by_its_system_service_is_stopped_through_it(portal):
    name = portal.server('unit')
    portal.passwords('unit')
    op = portal.action('unit', 'stop')
    assert op['status'] == 'success', out(op)
    assert not pg_running(name), 'the database must really be stopped'
    assert 'system service postgresql-16' in out(op) and 'stop postgresql-16' in unit_calls(name)
    op = portal.action('unit', 'start')
    assert op['status'] == 'success' and pg_running(name), out(op)
    assert 'Status refreshed: database running' in out(op)


def test_a_database_started_by_hand_is_stopped_with_pg_ctl_even_with_a_root_password(portal):
    name = portal.server('manual')
    portal.passwords('manual')                              # root password given, and a postgresql-16 unit exists
    started_by_hand(name)
    before = main_pid(name)
    op = portal.action('manual', 'stop')
    assert op['status'] == 'success', out(op)
    assert not pg_running(name), 'the database must really be stopped'
    assert 'started by hand' in out(op) and 'pg_ctl' in out(op)
    assert 'stop postgresql-16' not in unit_calls(name), 'the unit that does not run it must not be used'
    op = portal.action('manual', 'start')
    assert op['status'] == 'success' and pg_running(name) and main_pid(name) != before, out(op)


def test_restart_proves_a_new_process_and_reload_keeps_it(portal):
    for mode in BEDS:
        name = portal.server(mode)
        portal.passwords(mode)
        before = main_pid(name)
        op = portal.action(mode, 'restart')
        assert op['status'] == 'success' and pg_running(name) and main_pid(name) != before, (mode, out(op))
        pid = main_pid(name)
        op = portal.action(mode, 'reload')
        assert op['status'] == 'success' and main_pid(name) == pid, (mode, out(op))


def test_without_root_a_service_run_database_falls_back_to_pg_ctl(portal):
    name = portal.server('unit')
    portal.passwords('unit', root=None)                    # only the postgres password
    op = portal.action('unit', 'stop')                     # no root password must not block start and stop
    assert op['status'] == 'success' and not pg_running(name), out(op)
    assert 'Run by the system service postgresql-16, but the portal has no root or sudo rights: using pg_ctl' in out(op)


def test_forcing_the_wrong_method_fails_truthfully_and_stopping_twice_is_harmless(portal):
    name = portal.server('manual', control_method='systemctl')     # forced, but no unit runs this database
    started_by_hand(name)
    portal.passwords('manual')
    op = portal.action('manual', 'stop')
    assert op['status'] == 'failed' and pg_running(name), out(op)
    assert 'No system service runs' in (op['error'] or out(op))
    settings = portal.client.get('/api/v1/servers/manual').get_json()['server']['settings']
    portal.client.patch('/api/v1/servers/manual', json={'connection': 'ssh', 'settings': {**settings, 'control_method': 'auto'}})
    assert portal.action('manual', 'stop')['status'] == 'success' and not pg_running(name)
    again = portal.action('manual', 'stop')
    assert again['status'] == 'success' and 'already stopped' in out(again)


def test_the_status_on_the_page_follows_the_real_state(portal):
    portal.server('unit')
    portal.passwords('unit')
    portal.action('unit', 'stop')
    s = portal.client.get('/api/v1/servers/unit').get_json()['server']
    # stopped on purpose from the portal: shown as Stopped, without any error, and who did it
    assert s['status'] == 'stopped' and s['health']['database'] == 'stopped', s['health']
    assert s['health']['detail'] is None and s['health']['diagnosis'] is None and s['health']['intent']['by'] == 'admin'
    s = portal.client.post('/api/v1/servers/unit/health-check').get_json()['server']          # later checks keep it so
    assert s['status'] == 'stopped', s['health']
    portal.action('unit', 'start')
    s = portal.client.get('/api/v1/servers/unit').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']


# --------------------------------------------- nothing typed: port, socket, programs, data found on the server
def test_a_non_default_port_and_socket_folder_are_found_without_being_told(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    assert dk('exec', '-u', 'postgres', name, PG_CTL, '-D', DATA, '-o', '-p 5433 -k /tmp', '-l', '/dev/null', '-w', 'restart').returncode == 0
    try:
        port = BEDS['manual'][1]
        body = {'name': 'bare', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',     # no version, port or folders
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': portal.key, 'privilege_method': 'su'}, 'passwords': {'account': SVC_PW}}
        assert portal.client.post('/api/v1/servers', json=body).status_code == 201
        s = portal.client.post('/api/v1/servers/bare/health-check').get_json()['server']
        found = s['detected']
        assert found['port'] == '5433' and found['socket_dir'] == '/tmp', found
        assert found['bin_dir'] == '/usr/lib/postgresql/16/bin' and found['data_dir'] == DATA and found['version'] == '16', found
        assert s['version'] == '16' and s['health']['database'] == 'up', s['health']
        dbs = portal.client.get('/api/v1/servers/bare/databases')
        assert dbs.status_code == 200 and any(d['name'] == 'postgres' for d in dbs.get_json()['databases'])
        params = portal.client.get('/api/v1/servers/bare/parameters').get_json()
        assert {p['name']: p['value'] for p in params['parameters']}['port'] == '5433' and params['from_file'] is False
    finally:
        dk('exec', '-u', 'postgres', name, PG_CTL, '-D', DATA, '-o', '-p 5432 -k /var/run/postgresql', '-l', '/dev/null', '-w', 'restart')


# ------------------------------------------------------- several instances on one server
def test_several_instances_are_listed_never_guessed_and_only_the_chosen_one_is_touched(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    second = '/var/lib/postgresql/data2'
    setup = (f'rm -rf {second} && /usr/lib/postgresql/16/bin/initdb -D {second} --auth-local=trust >/dev/null '
             f'&& {PG_CTL} -D {second} -o "-p 5433" -l /dev/null -w start')
    assert dk('exec', '-u', 'postgres', name, 'bash', '-c', setup).returncode == 0
    two = lambda: (pg_running(name), dk('exec', '-u', 'postgres', name, PG_CTL, '-D', second, 'status').returncode == 0)  # noqa: E731
    try:
        port = BEDS['manual'][1]
        body = {'name': 'multi', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': portal.key, 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW, 'root': ROOT_PW}}
        assert portal.client.post('/api/v1/servers', json=body).status_code == 201
        s = portal.client.post('/api/v1/servers/multi/health-check').get_json()['server']
        assert s['health']['needs'] == 'instance' and s['detected']['ambiguous'] is True, s['health']
        listed = {(i['port'], i['data_dir']) for i in s['detected']['instances']}
        assert listed == {('5432', DATA), ('5433', second)}, listed
        op = portal.action('multi', 'stop')
        assert op['status'] == 'failed' and 'instances run on this server' in (op['error'] or ''), op['output']
        assert two() == (True, True), 'nothing may be stopped while it is unclear which instance is meant'
        settings = s['settings']
        chosen = next(i for i in s['detected']['instances'] if i['port'] == '5433')        # what "Use this one" saves
        assert portal.client.patch('/api/v1/servers/multi', json={'connection': 'ssh', 'settings': {**settings, 'port': chosen['port'], 'data_dir': chosen['data_dir']}}).status_code == 200
        op = portal.action('multi', 'stop')
        assert op['status'] == 'success', op['output']
        assert two() == (True, False), 'only the chosen instance stops'
        op = portal.action('multi', 'start')
        assert op['status'] == 'success' and two() == (True, True), op['output']
        s = portal.client.post('/api/v1/servers/multi/health-check').get_json()['server']
        assert s['health']['database'] == 'up' and s['detected']['port'] == '5433' and s['health']['needs'] is None, s['health']
    finally:
        dk('exec', '-u', 'postgres', name, 'bash', '-c', f'{PG_CTL} -D {second} stop -m fast -w >/dev/null 2>&1; rm -rf {second}')


def test_a_database_started_with_pgdata_in_the_environment_is_found_and_stopped(portal):
    """No -D on the command line (PGDATA in the environment, common on RHEL): the folder is read from the process."""
    name = BEDS['manual'][0]
    started_by_hand(name)
    assert dk('exec', '-u', 'postgres', name, PG_CTL, '-D', DATA, 'stop', '-m', 'fast', '-w').returncode == 0
    assert dk('exec', '-u', 'postgres', '-e', f'PGDATA={DATA}', name, PG_CTL, '-l', '/dev/null', '-w', 'start').returncode == 0
    args = dk('exec', name, 'sh', '-c', 'ps -eo args | grep "[b]in/postgres"').stdout
    assert '-D' not in args, f'the test needs a process without -D: {args}'
    portal.server('manual')
    portal.passwords('manual')
    op = portal.action('manual', 'stop')
    assert op['status'] == 'success' and not pg_running(name), out(op)
    assert f'data folder {DATA}' in out(op)
    op = portal.action('manual', 'start')
    assert op['status'] == 'success' and pg_running(name), out(op)


# ------------------------------------------- the Database step: check before saving, against a real server
def _draft(mode, **extra):
    return {'name': 'draft', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS[mode][1]), 'privilege_method': 'su'}, **extra}


def test_the_check_before_saving_finds_the_database_without_saving_anything(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    body = _draft('manual', passwords={'account': SVC_PW})
    body['settings']['ssh_key'] = portal.key
    p = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']
    assert p['reach']['ok'] and p['privilege']['ok'], p
    d = p['detected']
    assert d['port'] == '5432' and d['data_dir'] == DATA and d['client_path'].endswith('/psql') and d['version'] == '16', d
    assert p['plan'] == {'unit': None, 'running': True}, 'started by hand: pg_ctl will be used'
    assert portal.client.get('/api/v1/servers').get_json()['servers'] == []
    assert portal.client.get('/api/v1/secrets').get_json()['credentials'] == [], 'the typed password was used, not stored'
    # without the account password the machine is still reached and the data folder still found from the process
    p = portal.client.post('/api/v1/servers/probe', json={**body, 'passwords': {}}).get_json()['probe']
    assert p['reach']['ok'] and p['privilege'] is None and p['detected']['data_dir'] == DATA


def test_the_check_before_saving_lists_several_instances(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    second = '/var/lib/postgresql/data3'
    assert dk('exec', '-u', 'postgres', name, 'bash', '-c',
              f'rm -rf {second} && /usr/lib/postgresql/16/bin/initdb -D {second} --auth-local=trust >/dev/null && {PG_CTL} -D {second} -o "-p 5434" -l /dev/null -w start').returncode == 0
    try:
        body = _draft('manual', passwords={'account': SVC_PW})
        body['settings']['ssh_key'] = portal.key
        p = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['detected']['ambiguous'] is True and p['plan'] is None
        assert {(i['port'], i['data_dir']) for i in p['detected']['instances']} == {('5432', DATA), ('5434', second)}
        body['settings'].update(port='5434', data_dir=second)            # what "Use this one" fills in
        p = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['detected']['ambiguous'] is False and p['detected']['port'] == '5434' and p['plan']['running'] is True
    finally:
        dk('exec', '-u', 'postgres', name, 'bash', '-c', f'{PG_CTL} -D {second} stop -m fast -w >/dev/null 2>&1; rm -rf {second}')


def test_with_sudo_from_an_unreadable_home_the_database_is_checked_and_a_failure_is_explained_truthfully(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    dk('exec', name, 'chmod', '700', '/home/dbfleet_t_nopw')            # postgres cannot enter the login user's home
    portal.client.post('/api/v1/secrets', json={'name': 'nopw', 'kind': 'ssh_password', 'username': 'dbfleet_t_nopw', 'password': 'Nopw-pass-1'})
    body = {'name': 'viasudo', 'engine': 'postgresql', 'connection': 'ssh_password', 'address': '127.0.0.1',
            'settings': {'ssh_port': str(BEDS['manual'][1]), 'ssh_credential': 'nopw', 'privilege_method': 'sudo'}}
    assert portal.client.post('/api/v1/servers', json=body).status_code == 201
    s = portal.client.post('/api/v1/servers/viasudo/health-check').get_json()['server']
    assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']
    assert dk('exec', '-u', 'postgres', name, PG_CTL, '-D', DATA, 'stop', '-m', 'fast', '-w').returncode == 0
    s = portal.client.post('/api/v1/servers/viasudo/health-check').get_json()['server']
    assert s['status'] == 'db_down' and s['health']['detail'], s['health']
    assert 'could not change directory' not in s['health']['detail']
    d = s['health']['diagnosis']
    assert d is None or not d['code'].startswith('ssh.'), f'a database failure must not be explained as an SSH login problem: {d}'


# ------------------------------------------------------------- SQL reader against real databases
def test_the_sql_reader_runs_on_many_databases_across_servers(portal):
    manual, unit = BEDS['manual'][0], BEDS['unit'][0]
    started_by_hand(manual)
    for c, names in ((manual, ['orders_prod', 'billing_prod', 'scratch_test']), (unit, ['crm_prod'])):
        for db in names:
            dk('exec', '-u', 'postgres', c, 'psql', '-q', '-c', f'DROP DATABASE IF EXISTS {db}', '-c', f'CREATE DATABASE {db}')
    try:
        for mode in ('manual', 'unit'):
            portal.server(mode)
            portal.passwords(mode)
        c = portal.client
        groups = c.get('/api/v1/sql/targets').get_json()['groups']
        assert [g['name'] for g in groups] == ['PostgreSQL'] and len(groups[0]['servers']) == 2
        dbs = {s['name']: s for s in c.post('/api/v1/sql/databases', json={'servers': ['manual', 'unit'], 'filter': '%_prod'}).get_json()['servers']}
        assert dbs['manual']['databases'] == ['billing_prod', 'orders_prod'] and dbs['unit']['databases'] == ['crm_prod'], dbs
        r = c.post('/api/v1/sql/runs', json={'sql': 'SELECT current_database() AS db, 41 + 1 AS answer', 'servers': ['manual', 'unit'], 'filter': '%_prod'})
        assert r.status_code == 202, r.get_json()
        run_id, end = r.get_json()['run']['id'], time.time() + 120
        while time.time() < end:
            run = c.get(f'/api/v1/sql/runs/{run_id}').get_json()['run']
            if run['status'] != 'running':
                break
            time.sleep(0.5)
        assert run['status'] == 'done' and run['errors'] == 0 and run['done'] == 3 == run['total'], run['log']
        assert run['columns'] == ['db', 'answer']
        assert [(t['server'], t['database'], t['status'], t['rows']) for t in run['targets']] == [
            ('manual', 'billing_prod', 'ok', 1), ('manual', 'orders_prod', 'ok', 1), ('unit', 'crm_prod', 'ok', 1)]
        got = sorted((p['server'], p['database'], p['row']['db'], p['row']['answer']) for p in run['preview'])
        assert got == [('manual', 'billing_prod', 'billing_prod', '42'), ('manual', 'orders_prod', 'orders_prod', '42'), ('unit', 'crm_prod', 'crm_prod', '42')]
        csv_text = c.get(f'/api/v1/sql/runs/{run_id}/csv?name=report').get_data(as_text=True).lstrip('﻿').splitlines()
        assert csv_text[0] == 'Server,Database,db,answer' and len(csv_text) == 4
        # picked databases only, and a write is refused before anything runs
        r = c.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': ['manual'], 'databases': {'manual': ['scratch_test']}})
        rid = r.get_json()['run']['id']
        while c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['status'] == 'running':
            time.sleep(0.3)
        assert c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['done'] == 1
        assert c.post('/api/v1/sql/runs', json={'sql': 'DROP DATABASE orders_prod', 'servers': ['manual']}).status_code == 422
        assert dk('exec', '-u', 'postgres', manual, 'psql', '-tAc', "SELECT count(*) FROM pg_database WHERE datname='orders_prod'").stdout.strip() == '1'
        # the session is read only even for a statement the checker lets through
        r = c.post('/api/v1/sql/runs', json={'sql': "SELECT pg_catalog.set_config('default_transaction_read_only', 'off', false), nextval('x')", 'servers': ['manual'], 'databases': {'manual': ['orders_prod']}})
        if r.status_code == 202:
            rid = r.get_json()['run']['id']
            while c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['status'] == 'running':
                time.sleep(0.3)
            assert c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['errors'] == 1
    finally:
        for cn, names in ((manual, ['orders_prod', 'billing_prod', 'scratch_test']), (unit, ['crm_prod'])):
            for db in names:
                dk('exec', '-u', 'postgres', cn, 'psql', '-q', '-c', f'DROP DATABASE IF EXISTS {db}')


# ------------------------------------------------- look-alikes and hardened servers
def test_a_monitoring_exporter_is_never_taken_for_the_database_service(portal):
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    body = {'name': 'probe-unit', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['unit'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'}, 'passwords': {'account': SVC_PW}}
    p = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']
    assert [x['name'] for x in p['services']] == ['postgresql-16'], p['services']          # not postgres_exporter, not the umbrella unit
    assert p['services'][0]['data_dir'] == DATA and p['plan']['unit'] == 'postgresql-16'
    assert portal.action('unit', 'stop')['status'] == 'success' and not pg_running(name)
    dk('exec', name, 'rm', '-f', '/run/shim/calls.log')
    op = portal.action('unit', 'start')                      # not running: the enabled DATABASE service starts it
    assert op['status'] == 'success' and pg_running(name), out(op)
    assert 'start postgresql-16' in unit_calls(name) and 'postgres_exporter' not in unit_calls(name)


def test_a_server_that_hides_other_users_processes(portal):
    name = BEDS['hidden'][0]
    assert dk('exec', '-u', LOGIN, name, 'sh', '-c', 'ps -eo pid=,ppid=,stat=,comm=,args= | grep -c "[b]in/postgres" || true').stdout.strip() == '0', 'the login user must not see postgres'
    body = {'name': 'probe-hidden', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['hidden'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'}}
    p = portal.client.post('/api/v1/servers/probe', json={**body, 'passwords': {'account': SVC_PW}}).get_json()['probe']
    d = p['detected']
    assert len(d['instances']) == 1 and d['port'] == '5432' and d['data_dir'] == DATA, d
    assert p['plan'] == {'unit': 'postgresql-16', 'running': True}
    portal.server('hidden')
    portal.passwords('hidden')
    op = portal.action('hidden', 'restart')
    assert op['status'] == 'success' and pg_running(name), out(op)


def test_opening_a_page_always_shows_what_is_on_the_server_now(portal, monkeypatch):
    monkeypatch.delenv('FLEETWARDEN_NO_BACKGROUND_CHECKS')
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    c = portal.client
    first = c.get('/api/v1/servers/unit/databases').get_json()
    assert first['refreshing'] is False and 'added_later' not in [d['name'] for d in first['databases']]
    dk('exec', '-u', 'postgres', name, 'psql', '-q', '-c', 'DROP DATABASE IF EXISTS added_later', '-c', 'CREATE DATABASE added_later')
    try:
        again = c.get('/api/v1/servers/unit/databases').get_json()
        assert again['refreshing'] is True, 'every open reads the server again'
        end = time.time() + 30
        while time.time() < end and again['refreshing']:
            time.sleep(0.5)
            again = c.get('/api/v1/servers/unit/databases?peek=1').get_json()
        assert 'added_later' in [d['name'] for d in again['databases']] and not again['refresh_error'], again
        # a change made outside the portal shows up the same way for parameters
        p1 = {p['name']: p['value'] for p in c.get('/api/v1/servers/unit/parameters').get_json()['parameters']}
        dk('exec', '-u', 'postgres', name, 'psql', '-q', '-c', "ALTER SYSTEM SET work_mem = '7MB'", '-c', 'SELECT pg_reload_conf()')
        p2 = c.get('/api/v1/servers/unit/parameters').get_json()
        end = time.time() + 30
        while time.time() < end and p2['refreshing']:
            time.sleep(0.5)
            p2 = c.get('/api/v1/servers/unit/parameters?peek=1').get_json()
        assert {p['name']: p['value'] for p in p2['parameters']}['work_mem'] == '7168' != p1['work_mem']
    finally:
        dk('exec', '-u', 'postgres', name, 'psql', '-q', '-c', 'DROP DATABASE IF EXISTS added_later', '-c', 'ALTER SYSTEM RESET work_mem', '-c', 'SELECT pg_reload_conf()')


# ------------------------------------------- database sign-in: read-only reader user, and a blocked local socket
def _psql_root(container, sql):
    return dk('exec', '-u', 'postgres', container, 'psql', '-qtA', '-c', sql)


def test_the_sql_reader_signs_in_as_its_own_read_only_user(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS reader")
    _psql_root(name, "CREATE ROLE reader LOGIN PASSWORD 'Reader-pass-1'")
    _psql_root(name, "GRANT pg_read_all_data, pg_monitor TO reader")
    try:
        c = portal.client
        c.post('/api/v1/secrets', json={'name': 'reader-login', 'kind': 'database_login', 'username': 'reader', 'password': 'Reader-pass-1'})
        c.post('/api/v1/secrets', json={'name': 'reader-wrong', 'kind': 'database_login', 'username': 'reader', 'password': 'wrong-pass'})
        portal.server('manual', reader_credential='reader-login')
        portal.passwords('manual')
        r = c.post('/api/v1/sql/runs', json={'sql': 'SELECT current_user AS who', 'servers': ['manual'], 'databases': {'manual': ['postgres']}})
        rid = r.get_json()['run']['id']
        while c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['status'] == 'running':
            time.sleep(0.3)
        run = c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']
        assert run['errors'] == 0 and run['preview'][0]['row']['who'] == 'reader', run['log']
        # everything else still uses the portal's own access
        s = c.post('/api/v1/servers/manual/health-check').get_json()['server']
        assert s['health']['database'] == 'up'
        body = {'name': 'probe-r', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['manual'][1]), 'ssh_key': portal.key, 'privilege_method': 'su', 'reader_credential': 'reader-wrong'},
                'passwords': {'account': SVC_PW}, 'db_logins': {'admin': {'username': 'reader', 'password': 'Reader-pass-1'}}}
        p = c.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['signin']['ok'] is True and p['reader']['ok'] is False and 'password authentication failed' in p['reader']['detail'], p
    finally:
        _psql_root(name, "DROP ROLE IF EXISTS reader")


def test_a_blocked_local_socket_is_explained_and_a_password_login_works_instead(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    hba = f'{DATA}/pg_hba.conf'
    _psql_root(name, "DROP ROLE IF EXISTS portal_ops")
    _psql_root(name, "CREATE ROLE portal_ops LOGIN PASSWORD 'Ops-pass-1'")
    _psql_root(name, "GRANT pg_read_all_data, pg_monitor TO portal_ops")
    dk('exec', '-u', 'postgres', name, 'sh', '-c', rf"cp {hba} {hba}.orig && sed -i 's/^local\s\+all\s\+all\s\+trust$/local all all reject/' {hba} && {PG_CTL} -D {DATA} reload")
    try:
        assert 'reject' in dk('exec', name, 'grep', '^local', hba).stdout
        c = portal.client
        body = {'name': 'probe-h', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['manual'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW}}
        p = c.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['signin']['ok'] is None and 'database user and password' in p['signin']['detail'], p['signin']   # asks, never tries the socket
        body['db_logins'] = {'admin': {'username': 'portal_ops', 'password': 'Wrong-pass'}}
        p = c.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['signin']['ok'] is False and 'password authentication failed' in p['signin']['detail'], p['signin']
        body['db_logins'] = {'admin': {'username': 'portal_ops', 'password': 'Ops-pass-1'}}
        p = c.post('/api/v1/servers/probe', json=body).get_json()['probe']
        assert p['signin']['ok'] is True, p['signin']                   # via 127.0.0.1 with the password, socket blocked
        assert c.post('/api/v1/servers', json={**body, 'name': 'hba-server'}).status_code == 201
        s = c.get('/api/v1/servers/hba-server').get_json()['server']
        assert s['settings']['db_credential'] == 'hba-server database login'   # saved encrypted, for this server
        s = c.post('/api/v1/servers/hba-server/health-check').get_json()['server']
        assert s['health']['database'] == 'up', s['health']
        assert any(d['name'] == 'postgres' for d in c.get('/api/v1/servers/hba-server/databases?refresh=1').get_json()['databases'])
    finally:
        dk('exec', '-u', 'postgres', name, 'sh', '-c', f'mv {hba}.orig {hba} && {PG_CTL} -D {DATA} reload')
        _psql_root(name, "DROP ROLE IF EXISTS portal_ops")


def test_the_portal_creates_a_read_only_user_for_the_sql_reader(portal):
    name = BEDS['manual'][0]
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS portal_reader")
    try:
        c = portal.client
        portal.server('manual')
        portal.passwords('manual')
        r = c.post('/api/v1/servers/manual/reader-user', json={'username': 'portal_reader'})
        body = r.get_json()
        assert r.status_code == 201 and body['check']['ok'] is True, body
        assert body['server']['settings']['reader_credential'] == body['credential']
        # what the server got: a read-only, unprivileged login whose stored password is a SCRAM verifier
        row = _psql_root(name, "SELECT rolsuper, rolcreaterole, rolcreatedb, rolcanlogin, left(rolpassword, 14) FROM pg_authid WHERE rolname = 'portal_reader'").stdout.strip()
        assert row == 'f|f|f|t|SCRAM-SHA-256$', row
        roles = _psql_root(name, "SELECT string_agg(b.rolname, ',' ORDER BY b.rolname) FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = 'portal_reader'").stdout.strip()
        assert roles == 'pg_monitor,pg_read_all_data', roles
        # the SQL reader signs in as it, and it cannot write
        r = c.post('/api/v1/sql/runs', json={'sql': 'SELECT current_user AS who', 'servers': ['manual'], 'databases': {'manual': ['postgres']}})
        rid = r.get_json()['run']['id']
        while c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']['status'] == 'running':
            time.sleep(0.3)
        run = c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']
        assert run['errors'] == 0 and run['preview'][0]['row']['who'] == 'portal_reader', run['log']
        w = dk('exec', name, 'sh', '-c', "PGPASSWORD=x psql -h 127.0.0.1 -U portal_reader -d postgres -c 'select 1'")
        assert w.returncode != 0                                          # the password is not something a person knows
        # an existing user is never touched
        again = c.post('/api/v1/servers/manual/reader-user', json={'username': 'postgres'})
        assert again.status_code == 502 and 'already exists' in again.get_json()['error']
        assert _psql_root(name, "SELECT rolsuper FROM pg_roles WHERE rolname = 'postgres'").stdout.strip() == 't'
    finally:
        _psql_root(name, "DROP ROLE IF EXISTS portal_reader")



def test_a_read_only_user_that_cannot_sign_in_is_rolled_back(portal):
    """The user is created, but the server will not let it sign in: the user is dropped again, its saved password
    deleted, and the SQL reader keeps what it had."""
    name = BEDS['manual'][0]
    started_by_hand(name)
    hba = f'{DATA}/pg_hba.conf'
    dk('exec', '-u', 'postgres', name, 'cp', hba, hba + '.before_test')
    _psql_root(name, "DROP ROLE IF EXISTS portal_blocked")
    try:
        dk('exec', '-u', 'postgres', name, 'sh', '-c',
           f'(echo "local all portal_blocked reject"; echo "host all portal_blocked all reject"; cat {hba}.before_test) > {hba}')
        _psql_root(name, 'SELECT pg_reload_conf()')
        c = portal.client
        portal.server('manual')
        portal.passwords('manual')
        before = c.get('/api/v1/servers/manual').get_json()['server']['settings'].get('reader_credential')
        creds = len(c.get('/api/v1/credentials').get_json().get('credentials', []))
        r = c.post('/api/v1/servers/manual/reader-user', json={'username': 'portal_blocked'})
        body = r.get_json()
        assert r.status_code == 502 and body.get('rolled_back') is True and 'Rolled back' in body['error'], body
        assert _psql_root(name, "SELECT count(*) FROM pg_roles WHERE rolname = 'portal_blocked'").stdout.strip() == '0'
        assert c.get('/api/v1/servers/manual').get_json()['server']['settings'].get('reader_credential') == before
        assert len(c.get('/api/v1/credentials').get_json().get('credentials', [])) == creds
    finally:
        dk('exec', '-u', 'postgres', name, 'cp', hba + '.before_test', hba)
        _psql_root(name, 'SELECT pg_reload_conf()')
        _psql_root(name, "DROP ROLE IF EXISTS portal_blocked")

# ------------------------------------------- a database password never shows in the server's process list
PROBE_PW = 'Probe-Secret-4f1c9e'
PROBE_LOGINS = {
    # method: (server settings, secrets to create first)
    'su': ({'ssh_user': LOGIN, 'privilege_method': 'su'}, []),
    'sudo': ({'ssh_credential': 'sudopw-login', 'privilege_method': 'sudo'},
             [{'name': 'sudopw-login', 'kind': 'ssh_password', 'username': 'dbfleet_t_sudopw', 'password': 'Sudo-pass-1'}]),
    # sudo that does not ask (NOPASSWD) while the portal still has the login password: sudo leaves that line unread
    'sudo-nopasswd': ({'ssh_credential': 'nopw-login', 'privilege_method': 'sudo'},
                      [{'name': 'nopw-login', 'kind': 'ssh_password', 'username': 'dbfleet_t_nopw', 'password': 'Nopw-pass-1'}]),
}


@pytest.mark.parametrize('method', list(PROBE_LOGINS))
def test_a_database_password_never_appears_in_the_process_list(portal, method):
    import threading
    name, port = BEDS['manual']
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS ps_probe")
    _psql_root(name, f"CREATE ROLE ps_probe LOGIN PASSWORD '{PROBE_PW}'")
    _psql_root(name, "GRANT pg_read_all_data, pg_monitor TO ps_probe")
    seen, stop = [], threading.Event()

    def watch():                          # every command line on the server, as root (the real ps, not the hidepid stand-in)
        while not stop.is_set():
            seen.append(dk('exec', name, '/bin/ps', '-eww', '-o', 'args=').stdout)
    try:
        c = portal.client
        settings, creds = PROBE_LOGINS[method]
        for cred in creds + [{'name': 'probe-login', 'kind': 'database_login', 'username': 'ps_probe', 'password': PROBE_PW}]:
            assert c.post('/api/v1/secrets', json=cred).status_code in (200, 201)
        connection = 'ssh' if method == 'su' else 'ssh_password'
        extra = {'ssh_key': portal.key} if method == 'su' else {}
        body = {'name': 'probe', 'engine': 'postgresql', 'version': '16', 'connection': connection, 'address': '127.0.0.1',
                'settings': {'ssh_port': str(port), **extra, **settings, 'db_credential': 'probe-login'}}
        assert c.post('/api/v1/servers', json=body).status_code == 201
        if method == 'su':
            portal.passwords('probe', root=None)
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        r = c.post('/api/v1/sql/runs', json={'sql': 'SELECT current_user AS who, pg_sleep(4) IS NULL AS slept, 7 AS n',
                                             'servers': ['probe'], 'databases': {'probe': ['postgres']}})
        assert r.status_code == 202, r.get_json()
        rid, end = r.get_json()['run']['id'], time.time() + 120
        while time.time() < end:
            run = c.get(f'/api/v1/sql/runs/{rid}').get_json()['run']
            if run['status'] != 'running':
                break
            time.sleep(0.3)
        s = c.post('/api/v1/servers/probe/health-check').get_json()['server']   # health check and metrics use it too
        stop.set()
        t.join(30)
        # the password really was used: the query ran as ps_probe over 127.0.0.1, which needs it
        assert run['errors'] == 0 and run['preview'][0]['row']['who'] == 'ps_probe' and run['preview'][0]['row']['n'] == '7', run['log']
        assert s['health']['database'] == 'up', s['health']
        # the sampling caught the query while it ran, and the password was never on any command line
        assert any('pg_sleep(4)' in snap for snap in seen), f'{len(seen)} samples, none caught the query'
        # ...including the su / sudo command line wrapping the client, where the password used to be written
        assert any(re.search(r'^(su|sudo) .*read -r PGPASSWORD', snap, re.M) for snap in seen), 'the su/sudo command line was never sampled'
        leaked = [line for snap in seen for line in snap.splitlines() if PROBE_PW in line]
        assert not leaked, leaked
        # nor in what came back (su types it on a terminal: echo must be off)
        assert PROBE_PW not in repr(run) and PROBE_PW not in repr(s)
    finally:
        stop.set()
        _psql_root(name, "DROP ROLE IF EXISTS ps_probe")


def test_saving_parameters_applies_them_like_a_managed_database(portal):
    """Save on the Server parameters page: a dynamic change is applied by a reload at once, a static one by a restart
    when asked for; the page tells which is which."""
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    if not pg_running(name):
        assert portal.action('unit', 'start')['status'] == 'success'
    conf = f'{DATA}/postgresql.conf'
    dk('exec', '-u', 'postgres', name, 'cp', conf, conf + '.before_test')
    c = portal.client
    try:
        rows = {r['name']: r for r in c.get('/api/v1/servers/unit/parameters?refresh=1').get_json()['parameters']}
        assert rows['work_mem']['apply'] == 'dynamic' and rows['max_connections']['apply'] == 'static'
        assert rows['server_version']['apply'] == 'readonly' and rows['work_mem']['default'] is not None
        # dynamic: saved and applied right away
        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'work_mem': '8MB'}, 'apply': 'reload'})
        assert r.status_code == 202, r.get_json()
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-8:]
        assert _psql_root(name, 'SHOW work_mem').stdout.strip() == '8MB'
        assert c.get('/api/v1/servers/unit').get_json()['server']['pending'] is None
        # static: saved and the database restarted to use it
        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'max_connections': '150'}, 'apply': 'restart'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-8:]
        assert _psql_root(name, 'SHOW max_connections').stdout.strip() == '150'
        s = c.get('/api/v1/servers/unit').get_json()['server']
        assert s['pending'] is None and s['health']['database'] == 'up', s
        entry = c.get('/api/v1/servers/unit/activity').get_json()['entries'][0]
        assert entry['type'] == 'set_params' and entry['applied'] == 'restart'
    finally:
        dk('exec', '-u', 'postgres', name, 'cp', conf + '.before_test', conf)
        portal.action('unit', 'restart')


def test_a_change_saved_for_a_later_restart_is_remembered_until_the_restart(portal):
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    if not pg_running(name):
        assert portal.action('unit', 'start')['status'] == 'success'
    conf = f'{DATA}/postgresql.conf'
    dk('exec', '-u', 'postgres', name, 'cp', conf, conf + '.before_test')
    c = portal.client
    try:
        before = _psql_root(name, 'SHOW max_connections').stdout.strip()
        new = str(int(before) + 1)
        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'max_connections': new}, 'old_values': {'max_connections': before}, 'apply': 'reload'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-10:]
        pend = c.get('/api/v1/servers/unit').get_json()['server']['pending']
        assert pend['pending'] == 'restart' and pend['params']['max_connections']['old'] == before and pend['params']['max_connections']['new'] == new
        entry = c.get('/api/v1/servers/unit/activity').get_json()['entries'][0]
        assert entry['waits_for_restart'] == ['max_connections']
        rows = {r['name']: r for r in c.get('/api/v1/servers/unit/parameters?refresh=1').get_json()['parameters']}
        assert rows['max_connections']['pending_restart'] is True                      # the server agrees
        assert c.get('/api/v1/servers/unit').get_json()['server']['pending']['pending'] == 'restart'
        assert portal.action('unit', 'restart')['status'] == 'success'
        assert c.get('/api/v1/servers/unit').get_json()['server']['pending'] is None
        assert _psql_root(name, 'SHOW max_connections').stdout.strip() == new
    finally:
        dk('exec', '-u', 'postgres', name, 'cp', conf + '.before_test', conf)
        portal.action('unit', 'restart')


def test_a_change_waiting_for_a_restart_is_found_in_the_file_even_without_a_reload(portal):
    """A static change saved but never re-read (or made outside the portal) is still found, from pg_file_settings,
    with the value in the file."""
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    if not pg_running(name):
        assert portal.action('unit', 'start')['status'] == 'success'
    conf = f'{DATA}/postgresql.conf'
    dk('exec', '-u', 'postgres', name, 'cp', conf, conf + '.before_test')
    c = portal.client
    try:
        before = _psql_root(name, 'SHOW max_connections').stdout.strip()
        new = str(int(before) + 7)
        dk('exec', '-u', 'postgres', name, 'sh', '-c', f"echo 'max_connections = {new}' >> {conf}")       # by hand, no reload
        rows = {r['name']: r for r in c.get('/api/v1/servers/unit/parameters?refresh=1').get_json()['parameters']}
        assert rows['max_connections']['pending_restart'] is True and rows['max_connections']['file_value'] == new
        pend = c.get('/api/v1/servers/unit').get_json()['server']['pending']
        p = pend['params']['max_connections']
        assert pend['pending'] == 'restart' and p['outside'] and p['old'] == before and p['new'] == new
    finally:
        dk('exec', '-u', 'postgres', name, 'cp', conf + '.before_test', conf)
        portal.action('unit', 'restart')


def test_the_check_says_whether_backups_can_run(portal):
    """Before a server is created: backups use the server's OWN pg_dump (so always the right version), run as the
    SSH login user and sign in with the database user over 127.0.0.1. The check does exactly that."""
    name = BEDS['manual'][0]
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS portal_ops")
    _psql_root(name, "CREATE ROLE portal_ops LOGIN PASSWORD 'Ops-pass-1'")
    try:
        body = {'name': 'bk-check', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['manual'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW}, 'db_logins': {'admin': {'username': 'portal_ops', 'password': 'Ops-pass-1'}}}
        b = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']['backups']
        assert b['tool']['ok'] and b['tool']['path'].endswith('/pg_dump') and b['tool']['version'].startswith('16'), b
        assert b['signin']['ok'] and 'portal_ops' in b['signin']['detail'], b
        body['db_logins'] = {'admin': {'username': 'portal_ops', 'password': 'wrong'}}
        b = portal.client.post('/api/v1/servers/probe', json=body).get_json()['probe']['backups']
        assert b['signin']['ok'] is False and 'password authentication failed' in b['signin']['detail']
    finally:
        _psql_root(name, "DROP ROLE IF EXISTS portal_ops")


def test_backups_use_the_servers_own_tools_and_land_on_the_portal_machine(portal, tmp_path):
    """Every kind of backup, with the server's own pg_dump / pg_dumpall / pg_basebackup, streamed here over SSH."""
    import os as _os
    name = BEDS['manual'][0]
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS bk_admin")
    _psql_root(name, "CREATE ROLE bk_admin SUPERUSER LOGIN PASSWORD 'Bk-pass-1'")
    _psql_root(name, "DROP DATABASE IF EXISTS shop")
    _psql_root(name, "CREATE DATABASE shop")
    dk('exec', '-u', 'postgres', name, 'psql', '-q', '-d', 'shop', '-c', "CREATE TABLE orders(id int, note text); INSERT INTO orders SELECT g, 'x' FROM generate_series(1,5000) g;")
    c = portal.client
    try:
        assert c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}}).status_code == 200
        body = {'name': 'bk', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['manual'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW}, 'db_logins': {'admin': {'username': 'bk_admin', 'password': 'Bk-pass-1'}}}
        assert c.post('/api/v1/servers', json=body).status_code == 201

        def take(**spec):
            r = c.post('/api/v1/servers/bk/backups', json=spec)
            assert r.status_code == 202, r.get_json()
            op = portal.wait(r.get_json()['operation']['id'])
            assert op['status'] == 'success', op['output'][-12:]
            return c.get('/api/v1/servers/bk/backups').get_json()['backups'][0]

        one = take(kind='database', database='shop', format='custom', compression='gzip', level=6)
        f = one['files'][0]
        assert f['name'] == 'shop.dump' and f['size'] > 1000 and _os.path.isfile(_os.path.join(tmp_path, 'bk', one['id'], 'shop.dump'))
        assert '/pg_dump' in one['command'] and 'Bk-pass-1' not in one['command'] and one['restore']
        dirb = take(kind='database', database='shop', format='directory', compression='gzip', level=1, jobs=2)
        assert dirb['files'][0]['name'] == 'shop.dir.tar'
        assert dk('exec', name, 'sh', '-c', 'ls -d /tmp/fleetwarden_backup.* 2>/dev/null | wc -l').stdout.strip() == '0'   # nothing left on the server
        allb = take(kind='all', format='plain', compression='none')
        names = {x['name'] for x in allb['files']}
        assert 'globals.sql' in names and 'shop.sql' in names and 'postgres.sql' in names
        clus = take(kind='cluster', compression='gzip', level=6)
        assert clus['files'][0]['name'] == 'base.tar.gz' and clus['files'][0]['size'] > 100000
        for b in (one, dirb, clus):                                             # the server's own tools can read them
            r = c.post(f'/api/v1/servers/bk/backups/{b["id"]}/verify')
            assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
        checked = {b['id']: b for b in c.get('/api/v1/servers/bk/backups').get_json()['backups']}
        assert checked[one['id']]['verified']['ok'] and 'objects' in checked[one['id']]['verified']['results'][0]['detail']
        assert c.delete(f'/api/v1/servers/bk/backups/{dirb["id"]}').status_code == 204
        assert not _os.path.exists(_os.path.join(tmp_path, 'bk', dirb['id']))
        bad = c.post('/api/v1/servers/bk/backups', json={'kind': 'database', 'database': 'shop', 'format': 'tar', 'compression': 'gzip'})
        assert bad.status_code == 422 and 'cannot be compressed' in bad.get_json()['error']
    finally:
        _psql_root(name, "DROP DATABASE IF EXISTS shop")
        _psql_root(name, "DROP ROLE IF EXISTS bk_admin")


def test_the_backup_log_has_the_tools_own_output_table_by_table(portal, tmp_path):
    name = BEDS['manual'][0]
    started_by_hand(name)
    _psql_root(name, "DROP ROLE IF EXISTS bk_admin")
    _psql_root(name, "CREATE ROLE bk_admin SUPERUSER LOGIN PASSWORD 'Bk-pass-1'")
    _psql_root(name, "DROP DATABASE IF EXISTS shop")
    _psql_root(name, "CREATE DATABASE shop")
    dk('exec', '-u', 'postgres', name, 'psql', '-q', '-d', 'shop', '-c', "CREATE TABLE orders(id int); CREATE TABLE customers(id int);")
    c = portal.client
    try:
        c.put('/api/settings', json={'settings': {'backup_dir': str(tmp_path)}})
        body = {'name': 'bk', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(BEDS['manual'][1]), 'ssh_key': portal.key, 'privilege_method': 'su'},
                'passwords': {'account': SVC_PW}, 'db_logins': {'admin': {'username': 'bk_admin', 'password': 'Bk-pass-1'}}}
        assert c.post('/api/v1/servers', json=body).status_code == 201
        r = c.post('/api/v1/servers/bk/backups', json={'kind': 'database', 'database': 'shop', 'format': 'custom', 'compression': 'none'})
        assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
        b = c.get('/api/v1/servers/bk/backups').get_json()['backups'][0]
        lines = [x[1] for x in c.get(f'/api/v1/servers/bk/backups/{b["id"]}/log').get_json()['lines']]
        text = '\n'.join(lines)
        assert 'dumping contents of table "public.orders"' in text and 'dumping contents of table "public.customers"' in text, text[-1500:]
        assert any(x.startswith('Done:') for x in lines) and 'Bk-pass-1' not in text
        on_disk = open(os.path.join(tmp_path, 'bk', b['id'], 'backup.log'), encoding='utf-8').read()
        assert 'dumping contents of table "public.orders"' in on_disk
    finally:
        _psql_root(name, "DROP DATABASE IF EXISTS shop")
        _psql_root(name, "DROP ROLE IF EXISTS bk_admin")


def test_the_upgrade_advisor_reads_versions_and_repositories_postgresql(portal):
    portal.server('unit')
    portal.passwords('unit')
    c = portal.client
    u = c.get('/api/v1/servers/unit/upgrades').get_json()['upgrades']
    assert u['manager'] == 'apt' and u['server_package']['name'] == 'postgresql-16', u
    r = c.post('/api/v1/servers/unit/upgrades/refresh')
    op = portal.wait(r.get_json()['operation']['id'])
    if op['status'] != 'success':
        pytest.skip('the package repositories could not be reached from the test container: ' + (op['error'] or '')[:200])
    u = c.get('/api/v1/servers/unit/upgrades').get_json()['upgrades']
    assert u['candidate'] and 17 in u['majors_available'], u


def test_a_parameter_change_the_database_refuses_is_rolled_back(portal):
    """A wrong value: PostgreSQL itself refuses the file (postgres -C) and it is put back before anything is applied.
    A value it reads but cannot start with: the restart fails, the old file comes back and the database runs again.
    Changes that went through are listed with the values before them (for Undo)."""
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    if not pg_running(name):
        assert portal.action('unit', 'start')['status'] == 'success'
    conf = f'{DATA}/postgresql.conf'
    dk('exec', '-u', 'postgres', name, 'cp', conf, conf + '.before_test')
    c = portal.client
    try:
        text = dk('exec', name, 'cat', conf).stdout
        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'work_mem': 'lots'}, 'apply': 'reload'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back') and 'work_mem' in op['error'], op['error']
        assert dk('exec', name, 'cat', conf).stdout == text
        assert c.get('/api/v1/servers/unit').get_json()['server']['pending'] is None

        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'shared_preload_libraries': 'fleetwarden_no_such_library'}, 'apply': 'restart'})
        op = portal.wait(r.get_json()['operation']['id'])
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-12:])
        assert pg_running(name), op['output'][-12:]
        assert dk('exec', name, 'cat', conf).stdout == text
        assert _psql_root(name, 'SHOW shared_preload_libraries').stdout.strip() == ''
        assert c.get('/api/v1/servers/unit').get_json()['server']['pending'] is None

        before = _psql_root(name, 'SHOW work_mem').stdout.strip()
        r = c.post('/api/v1/servers/unit/parameters/changes', json={'params': {'work_mem': '6MB'}, 'old_values': {'work_mem': before}, 'apply': 'reload'})
        assert portal.wait(r.get_json()['operation']['id'])['status'] == 'success'
        last = c.get('/api/v1/servers/unit/parameters/history').get_json()['changes'][0]
        assert last['changes'] == [{'name': 'work_mem', 'new': '6MB', 'old': before}] and last['applied'] == 'reload'
    finally:
        dk('exec', '-u', 'postgres', name, 'cp', conf + '.before_test', conf)
        portal.action('unit', 'restart')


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


def test_a_minor_update_rolls_back_on_failure_and_then_updates(portal, monkeypatch):
    name = BEDS['unit'][0]
    portal.server('unit')
    portal.passwords('unit')
    if not pg_running(name):
        assert portal.action('unit', 'start')['status'] == 'success'
    _minor_update_rolls_back_then_succeeds(
        portal.client, portal.wait, 'unit',
        lambda: _psql_root(name, 'SHOW server_version').stdout.strip().split()[0],
        lambda: dk('exec', name, 'dpkg-query', '-W', '-f=${Version}', 'postgresql-16').stdout.strip(), monkeypatch)
