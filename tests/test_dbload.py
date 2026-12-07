"""
Database load ("Performance Insights") on real servers of every engine (disposable containers of test_distros.py):
while one session sleeps and another waits for a lock the first one holds, a sampling window sees both, with the
right wait, the statement (literal values replaced by ?), the user and the database; the API cuts the load by every
dimension and narrows it to one statement. Reads only.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1     Subset: FLEETWARDEN_LOAD_BEDS=<bed>,<bed>
"""
import os

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
WANT = ['debian12-postgresql-pgdg', 'rocky8-postgresql-pgdg', 'alma9-mysql-oracle', 'debian12-mysql-oracle', 'debian12-mariadb', 'rocky8-mariadb']
WANT = [x for x in os.environ.get('FLEETWARDEN_LOAD_BEDS', '').split(',') if x] or WANT
PICK = [b for b in BEDS if b[0] in WANT]

PG = ("P=$(ls /usr/pgsql-*/bin/psql /usr/lib/postgresql/*/bin/psql /usr/bin/psql 2>/dev/null | head -1); "
      "PGPASSWORD=Db-pass-1 $P -h 127.0.0.1 -U dbadmin -d postgres -c \"{sql}\"")
MY = "M=$(command -v mariadb || command -v mysql); $M -udbadmin -pDb-pass-1 -h127.0.0.1 -e \"{sql}\""


def _start(name, engine):
    run = PG if engine == 'postgresql' else MY
    if engine == 'postgresql':
        holder = "SELECT pg_advisory_lock(42), pg_sleep(40)"
        waiter = "SELECT pg_advisory_lock(42)"
    else:
        holder = "SELECT GET_LOCK('dbfleet_t', 60), SLEEP(40)"
        waiter = "SELECT GET_LOCK('dbfleet_t', 60)"
    dk('exec', '-d', name, 'sh', '-c', run.format(sql=holder))
    dk('exec', '-d', name, 'sh', '-c', 'sleep 2; ' + run.format(sql=waiter))


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_database_load_on_a_real_server(bed, key, home):  # noqa: F811
    import time
    from fleetwarden import api_v1, dbload
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    try:
        app = create_app()
        c = app.test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        with app.app_context():
            server = api_v1._find('s')
        _start(name, engine)
        time.sleep(5)
        started = time.time()
        st = dbload.sample_server(server, seconds=12)
        took = time.time() - started
        assert st['ok'] and st['samples'] >= 8, st
        assert 11 <= took <= 40, took                  # one sample a second: the window really lasts its 12 seconds

        d = c.get('/api/v1/servers/s/db-load?hours=1&group=wait&top=sql').get_json()
        load = d['load']
        assert load['samples'] >= 8 and load['vcpus'] and load['avg_aas'] >= 1.5, load        # two sessions active the whole time
        waits = [g['label'] for g in load['groups']]
        assert any(w.startswith('Lock') for w in waits), waits
        sqls = [t['label'] for t in d['top']]
        locker = 'pg_advisory_lock' if engine == 'postgresql' else 'GET_LOCK'
        assert any(locker.lower() in s.lower() and '?' in s for s in sqls), sqls       # literal values replaced
        assert not any('42' in s or 'dbfleet_t' in s for s in sqls), sqls
        assert not any('performance_schema' in s or 'pg_stat_activity' in s for s in sqls), sqls       # not the portal's own
        for dim in ('user', 'database', 'host'):
            d2 = c.get(f'/api/v1/servers/s/db-load?hours=1&group={dim}&top={dim}').get_json()
            labels = [g['label'] for g in d2['load']['groups']]
            assert labels, (dim, d2)
            if dim == 'user':
                assert 'dbadmin' in labels, labels
        # narrowed to the waiting statement: all of its load is a lock wait
        waiter = next(t for t in d['top'] if locker.lower() in t['label'].lower() and 'sleep' not in t['label'].lower())
        d3 = c.get(f'/api/v1/servers/s/db-load?hours=1&group=wait&top=wait&filter_sql={waiter["key"]}').get_json()
        assert [g['label'].split(':')[0] for g in d3['load']['groups']] == ['Lock'], d3['load']['groups']
    finally:
        dk('rm', '-f', name)
