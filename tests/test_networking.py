"""
Changing who may connect, from the Networking page, on every engine (disposable containers of test_distros.py).

PostgreSQL (pg_hba.conf): a new rule is written, checked by the server, reloaded and in force; a rule the server
cannot use and a set of rules that would lock the portal out are both rolled back (the file is exactly as before);
an edit based on an old read is refused; an impossible address is refused before anything is written.
MySQL / MariaDB (account hosts): an account's host is changed and it keeps working; changing the portal's own
account so it cannot sign in any more is undone.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import time

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PG_BED = next(b for b in BEDS if b[0] == 'debian12-postgresql-pgdg')
MY_BEDS = [next(b for b in BEDS if b[0] == i) for i in ('debian12-mysql-oracle', 'debian12-mariadb')]


def _portal(engine, port, keypath):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    body = {'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
            'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': keypath, 'privilege_method': 'su'},
            'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'}, 'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}
    assert c.post('/api/v1/servers', json=body).status_code == 201
    assert c.post('/api/v1/servers/s/health-check').get_json()['server']['status'] == 'ready'
    return c


def _wait(c, r):
    assert r.status_code == 202, r.get_json()
    op_id = r.get_json()['operation']['id']
    end = time.time() + 300
    while time.time() < end:
        o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if o['status'] != 'running':
            return o
        time.sleep(0.5)
    raise AssertionError('operation did not finish')


def test_postgresql_access_rules(key, home):  # noqa: F811
    bed_id, base, engine, source, _ = PG_BED
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    hba = '/etc/postgresql/16/main/pg_hba.conf'
    try:
        c = _portal('postgresql', port, key[0])
        file_now = lambda: dk('exec', name, 'cat', hba).stdout  # noqa: E731
        r = c.get('/api/v1/servers/s/networking/rules').get_json()
        assert r['path'] == hba and r['rules'] and not r['errors'], r
        rules, based_on = r['rules'], r['based_on']

        # 1. a new rule: written, checked, reloaded, in force; the activity log says what was added
        new = rules + [{'type': 'host', 'database': 'shop', 'user': 'all', 'address': '10.1.0.0/16', 'method': 'scram-sha-256', 'options': ''}]
        op = _wait(c, c.put('/api/v1/servers/s/networking/rules', json={'rules': new, 'based_on': based_on}))
        assert op['status'] == 'success', (op['error'], op['output'][-6:])
        assert 'host\tshop\tall\t10.1.0.0/16\tscram-sha-256' in file_now()
        live = dk('exec', '-u', 'postgres', name, 'psql', '-Atc', "SELECT count(*) FROM pg_hba_file_rules WHERE address = '10.1.0.0' AND error IS NULL").stdout.strip()
        assert live == '1'
        audit = c.get('/api/v1/servers/s/activity').get_json()
        entry = next(e for e in audit.get('entries', audit.get('activity', [])) if e.get('type') == 'network_access')
        assert any('10.1.0.0/16' in x for x in entry['added']), entry
        r = c.get('/api/v1/servers/s/networking/rules').get_json()
        rules, based_on = r['rules'], r['based_on']
        before = file_now()

        # 2. an impossible address: refused before anything is written
        bad = rules + [{'type': 'host', 'database': 'all', 'user': 'all', 'address': '10.0.0.0/99', 'method': 'md5'}]
        assert c.put('/api/v1/servers/s/networking/rules', json={'rules': bad, 'based_on': based_on}).status_code == 422
        assert file_now() == before

        # 3. a rule the server cannot use (ldap without a server): rolled back, the file exactly as before
        bad = rules + [{'type': 'host', 'database': 'all', 'user': 'all', 'address': '10.2.0.0/16', 'method': 'ldap'}]
        op = _wait(c, c.put('/api/v1/servers/s/networking/rules', json={'rules': bad, 'based_on': based_on}))
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-8:])
        assert file_now() == before

        # 4. rules that would lock the portal out: rolled back, and the portal still signs in
        lockout = [{'type': 'local', 'database': 'all', 'user': 'postgres', 'address': '', 'method': 'peer'},
                   {'type': 'host', 'database': 'all', 'user': 'all', 'address': '0.0.0.0/0', 'method': 'reject'}]
        op = _wait(c, c.put('/api/v1/servers/s/networking/rules', json={'rules': lockout, 'based_on': based_on}))
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back') and 'could not sign in' in op['error'], op['error']
        assert file_now() == before
        assert c.post('/api/v1/servers/s/health-check').get_json()['server']['status'] == 'ready'

        # 5. an edit based on an old read: nothing is written
        op = _wait(c, c.put('/api/v1/servers/s/networking/rules', json={'rules': rules, 'based_on': based_on[:-1]}))
        assert op['status'] == 'failed' and 'changed since' in op['error'], op['error']
        assert file_now() == before
    finally:
        dk('rm', '-f', name)


@pytest.mark.parametrize('bed', MY_BEDS, ids=[b[0] for b in MY_BEDS])
def test_mysql_family_account_hosts(bed, key, home):  # noqa: F811
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    sql = lambda q: dk('exec', name, 'sh', '-c', f'$(command -v mariadb || command -v mysql) -uroot -N -e "{q}"').stdout.strip()  # noqa: E731
    try:
        sql("CREATE USER 'app'@'localhost' IDENTIFIED BY 'App-pass-1'; GRANT SELECT ON shop.* TO 'app'@'localhost'")
        c = _portal(engine, port, key[0])

        # 1. an application account may now connect from a network: password and rights kept
        op = _wait(c, c.put('/api/v1/servers/s/networking/account-host', json={'user': 'app', 'old_host': 'localhost', 'new_host': '10.0.0.%'}))
        assert op['status'] == 'success', op['output'][-8:]
        assert sql("SELECT host FROM mysql.user WHERE user = 'app'") == '10.0.0.%'
        assert 'SELECT' in sql("SHOW GRANTS FOR 'app'@'10.0.0.%'")

        # 2. the portal's own account moved where the portal cannot sign in: undone
        op = _wait(c, c.put('/api/v1/servers/s/networking/account-host', json={'user': 'dbadmin', 'old_host': '127.0.0.1', 'new_host': '10.9.9.9'}))
        if op['status'] == 'failed':
            assert op['error'].startswith('Rolled back'), op['error']
            assert sql("SELECT count(*) FROM mysql.user WHERE user = 'dbadmin' AND host = '127.0.0.1'") == '1'
        else:          # it signs in another way (e.g. 'dbadmin'@'localhost'): then the change may stay
            assert c.post('/api/v1/servers/s/health-check').get_json()['server']['status'] == 'ready'
        assert c.post('/api/v1/servers/s/health-check').get_json()['server']['status'] == 'ready'

        # 3. an account that is not there any more
        op = _wait(c, c.put('/api/v1/servers/s/networking/account-host', json={'user': 'app', 'old_host': 'localhost', 'new_host': '%'}))
        assert op['status'] == 'failed' and 'does not exist' in op['error'], op['error']
    finally:
        dk('rm', '-f', name)
