"""
Query performance on every engine (disposable containers of test_distros.py): when statement statistics are off the
portal says what is missing; turning them on (the setting + a restart, through the parameter path, and on PostgreSQL
the extension) works; the top statements then include what was run; a long statement shows under "running now".

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import subprocess
import time

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PICK = [b for b in BEDS if b[0] in ('debian12-postgresql-pgdg', 'debian12-mysql-oracle', 'debian12-mariadb')]


def _wait(c, r):
    assert r.status_code == 202, r.get_json()
    op_id = r.get_json()['operation']['id']
    end = time.time() + 400
    while time.time() < end:
        o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if o['status'] != 'running':
            return o
        time.sleep(0.5)
    raise AssertionError('operation did not finish')


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_query_performance(bed, key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    pg = engine == 'postgresql'
    cli = (f'PGPASSWORD=Db-pass-1 {env["PGBIN"]}/psql -h 127.0.0.1 -U dbadmin -d shop -Atc' if pg
           else 'MYSQL_PWD=Db-pass-1 $(command -v mariadb || command -v mysql) -h 127.0.0.1 -udbadmin shop -N -e')
    sql = lambda q: dk('exec', name, 'sh', '-c', f'{cli} "{q}"').stdout  # noqa: E731
    try:
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        d = c.get('/api/v1/servers/s/query-insight').get_json()
        st = d['status']
        if not st['available']:                             # PostgreSQL by default, MariaDB by default: off
            assert st['steps'], st
            if pg:
                libs = st['libraries']
                op = _wait(c, c.post('/api/v1/servers/s/parameters/changes', json={
                    'params': {'shared_preload_libraries': ','.join(libs + ['pg_stat_statements'])},
                    'old_values': {'shared_preload_libraries': ','.join(libs)}, 'apply': 'restart'}))
                assert op['status'] == 'success', op['output'][-8:]
                assert c.post('/api/v1/servers/s/query-insight/extension').status_code == 200
            else:
                op = _wait(c, c.post('/api/v1/servers/s/parameters/changes', json={
                    'params': {'performance_schema': 'ON'}, 'old_values': {'performance_schema': 'OFF'}, 'apply': 'restart'}))
                assert op['status'] == 'success', op['output'][-8:]
            st = c.get('/api/v1/servers/s/query-insight').get_json()['status']
            assert st['available'], st
        for _ in range(20):
            sql('SELECT count(*) FROM orders WHERE note = \'b\'')
        slow = subprocess.Popen(['docker', 'exec', name, 'sh', '-c', f'{cli} "SELECT {"pg_sleep(25)" if pg else "SLEEP(25)"}"'],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(4)
            for order in ('total', 'mean', 'calls', 'rows'):
                d = c.get(f'/api/v1/servers/s/query-insight?order={order}').get_json()
                assert d['top'], (order, d)
            d = c.get('/api/v1/servers/s/query-insight?order=calls').get_json()
            top = d['top']
            assert any('orders' in (r['query'] or '').lower() and r['calls'] >= 20 for r in top), [(r['query'][:60], r['calls']) for r in top[:8]]
            assert all({'calls', 'total_ms', 'mean_ms', 'rows', 'query'} <= set(r) for r in top)
            assert any('sleep' in (r['query'] or '').lower() and r['seconds'] >= 2 for r in d['running']), d['running']
        finally:
            slow.wait(60)
        assert c.get('/api/v1/servers/s/query-insight?order=bogus').status_code == 422
    finally:
        dk('rm', '-f', name)
