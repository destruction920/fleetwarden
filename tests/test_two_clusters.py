"""
Two PostgreSQL clusters on one machine (16 and 17, both set to port 5432, so only one runs at a time) and an entry
registered as the 16 cluster (version 16, port 5432, its data folder). While 17 holds the port, the portal must say
that this entry's database is not running, and show nothing of 17 as if it were 16 (no status "running", no SQL,
no "16.16 available" measured against 17). When 16 runs again, everything is about 16.
An entry with no data folder saved that reaches 17 is told apart by its version.

Disposable container (the Debian 12 + PGDG image of test_distros.py). Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
BED = next(b for b in BEDS if b[0] == 'debian12-postgresql-pgdg')
PG16 = "su postgres -c '/usr/lib/postgresql/16/bin/pg_ctl -D /var/lib/postgresql/16/main -o \"-c config_file=/etc/postgresql/16/main/postgresql.conf\" -l /tmp/pg16.log -w {}' >/dev/null"
PG17 = "su postgres -c '/usr/lib/postgresql/17/bin/pg_ctl -D /var/lib/postgresql/17/main -o \"-c config_file=/etc/postgresql/17/main/postgresql.conf\" -l /tmp/pg17.log -w {}' >/dev/null"


def blocked(c):
    """Nothing that changes the server runs while the entry is in conflict."""
    for method, url, body in [('post', '/api/v1/servers/s/actions/start', None), ('post', '/api/v1/servers/s/actions/stop', None),
                              ('post', '/api/v1/servers/s/actions/restart', None),
                              ('post', '/api/v1/servers/s/parameters/changes', {'params': {'work_mem': '8MB'}, 'apply': 'reload'}),
                              ('post', '/api/v1/servers/s/upgrades', {'kind': 'minor'}),
                              ('post', '/api/v1/servers/s/reader-user', {'username': 'portal_reader'})]:
        r = getattr(c, method)(url, json=body)
        assert r.status_code == 409, (url, r.status_code, r.get_json())



def _notes(u):
    """The notes that matter here: the age of the test image's package lists depends on when it was built."""
    return [n for n in u['notes'] if 'package lists on this server are' not in n]

def test_an_entry_for_16_while_17_holds_the_port(key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = BED
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])

    def sh(cmd, timeout=600):
        r = dk('exec', name, 'bash', '-c', cmd, timeout=timeout)
        assert r.returncode == 0, (cmd, r.stdout + r.stderr)

    try:
        # 17 installed next to 16, set to the same port 5432; 16 stopped, 17 started (what the admin did)
        sh("apt-get install -y -qq postgresql-17 >/dev/null 2>&1; ls /etc/postgresql/17/main >/dev/null 2>&1 || su postgres -c 'pg_createcluster 17 main' >/dev/null; "
           "sed -i 's/^port = .*/port = 5432/' /etc/postgresql/17/main/postgresql.conf", timeout=900)
        sh('systemctl stop postgresql@16-main && ' + PG17.format('start')
           + " && su postgres -c \"psql -p 5432 -qc \\\"CREATE ROLE dbadmin LOGIN SUPERUSER PASSWORD 'Db-pass-1'\\\"\" >/dev/null")
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        settings = {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su',
                    'port': '5432', 'data_dir': '/var/lib/postgresql/16/main/'}
        body = {'name': 's', 'engine': 'postgresql', 'version': '16', 'connection': 'ssh', 'address': '127.0.0.1', 'settings': settings,
                'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}
        assert c.post('/api/v1/servers', json=body).status_code == 201

        # 1. 17 holds the port: this entry (16) is NOT running, and nothing of 17 is shown as its own
        s = c.post('/api/v1/servers/s/health-check').get_json()['server']
        assert s['status'] == 'conflict', (s['status'], s['health'])
        assert 'is answered by another cluster' in s['conflict'] and '/var/lib/postgresql/17/main' in s['conflict'], s['conflict']
        blocked(c)
        assert s['detected']['version'] == '16', s['detected']
        r = c.post('/api/v1/servers/s/query', json={'sql': 'SELECT 1 AS one', 'database': 'postgres'})
        assert r.status_code == 409 and 'another cluster' in r.get_json()['error'], r.get_json()
        assert c.get('/api/v1/servers/s/databases?refresh=1').status_code == 409
        assert c.get('/api/v1/servers/s/parameters?refresh=1').status_code == 409
        u = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert u['running'] == '16' and u['server_package']['name'] == 'postgresql-16', u
        assert not u['minor'] or u['minor']['to'].startswith('16.'), u['minor']
        assert any('answered by another cluster' in n for n in u['notes']), u['notes']
        pre = c.post('/api/v1/servers/s/upgrades/precheck', json={'kind': 'minor'}).get_json()['precheck']
        assert not next(x for x in pre['checks'] if x['name'] == 'Database running')['ok'], pre['checks']

        # 2. 16 runs again (17 stopped): everything is about 16
        sh(PG17.format('stop') + ' && systemctl start postgresql@16-main')
        s = c.post('/api/v1/servers/s/health-check').get_json()['server']
        assert s['status'] == 'ready' and s['detected']['version'] == '16', (s['status'], s['health'], s['detected'])
        q = c.post('/api/v1/servers/s/query', json={'sql': 'SHOW server_version', 'database': 'postgres'}).get_json()['result']
        assert q['ok'] and q['rows'][0][0].startswith('16.'), q
        u = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert u['running'].startswith('16.') and not _notes(u), u

        # 3. an entry WITHOUT a data folder, saved as 16, that reaches 17: told apart by its version
        sh('systemctl stop postgresql@16-main && ' + PG17.format('start'))
        assert c.patch('/api/v1/servers/s', json={'settings': {k: v for k, v in settings.items() if k != 'data_dir'},
                                                     'passwords': body['passwords']}).status_code == 200
        s = c.post('/api/v1/servers/s/health-check').get_json()['server']
        assert s['status'] == 'conflict' and s['version'] == '16' and s['detected']['version'] == '17', (s['health'], s['detected'])
        assert 'saved as PostgreSQL 16' in s['conflict'], s['conflict']
        blocked(c)
        j = c.get('/api/v1/servers/s/upgrades').get_json()
        assert 'upgrades' in j, j
        u = j['upgrades']
        assert u['running'] == '16' and u['server_package']['name'] == 'postgresql-16' and u['other_running'].startswith('17.'), u
        assert not u['minor'] or u['minor']['to'].startswith('16.'), u['minor']
        pre = c.post('/api/v1/servers/s/upgrades/precheck', json={'kind': 'minor'}).get_json()['precheck']
        assert not next(x for x in pre['checks'] if x['name'] == 'Database running')['ok'], pre['checks']

        # 4. resolved: the entry is saved as 17 (only the portal's record changes): no conflict, nothing blocked
        assert c.patch('/api/v1/servers/s', json={'version': '17'}).status_code == 200
        s = c.post('/api/v1/servers/s/health-check').get_json()['server']
        assert s['status'] == 'ready' and not s['conflict'], (s['status'], s['conflict'])
        r = c.post('/api/v1/servers/s/actions/reload')
        assert r.status_code == 202, r.get_json()
        u = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert u['running'].startswith('17.') and u['server_package']['name'] == 'postgresql-17' and not _notes(u), u
    finally:
        dk('rm', '-f', name)
