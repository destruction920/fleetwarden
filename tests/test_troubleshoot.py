"""
Troubleshooting guides on every engine (disposable containers of test_distros.py): every live section answers, a real
lock conflict shows up as "who blocks whom", an open transaction as a long transaction (and, on PostgreSQL, as what
holds vacuum back), and the log can be read for a time range with its most frequent messages.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import subprocess
import time

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PICK = [b for b in BEDS if b[0] in ('debian12-postgresql-pgdg', 'debian12-mysql-oracle', 'debian12-mariadb')]


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_troubleshooting_sections(bed, key, home):  # noqa: F811
    from fleetwarden import troubleshoot
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    pg = engine == 'postgresql'
    cli = (f'PGPASSWORD=Db-pass-1 {env["PGBIN"]}/psql -h 127.0.0.1 -U dbadmin -d shop -Atc' if pg
           else 'MYSQL_PWD=Db-pass-1 $(command -v mariadb || command -v mysql) -h 127.0.0.1 -udbadmin shop -N -e')
    procs = []
    try:
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        # a transaction that holds a row lock for 40 s, and a second one that waits for it
        hold = ("BEGIN; UPDATE orders SET note = 'held' WHERE id = 1; SELECT pg_sleep(40); COMMIT;" if pg
                else "BEGIN; UPDATE orders SET note = 'held' WHERE id = 1; SELECT SLEEP(40); COMMIT;")
        wait = "UPDATE orders SET note = 'waited' WHERE id = 1;"
        procs.append(subprocess.Popen(['docker', 'exec', name, 'sh', '-c', f'{cli} "{hold}"'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(3)
        procs.append(subprocess.Popen(['docker', 'exec', name, 'sh', '-c', f'{cli} "{wait}"'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(4)
        got = {}
        for section in troubleshoot.SECTIONS:
            r = c.get(f'/api/v1/servers/s/troubleshoot/{section}')
            assert r.status_code == 200, (section, r.get_json())
            got[section] = r.get_json()['data']
        assert got['blocking'], 'the lock conflict was not seen'
        b = got['blocking'][0]
        assert b['waiting_id'] != b['blocking_id'] and 'waited' in b['waiting_query'], b
        assert any(t['seconds'] and t['seconds'] >= 3 for t in got['long_transactions']), got['long_transactions']
        assert got['waits'] and got['connections'] and got['memory_settings']['settings'], got
        assert got['temp']['settings'], got['temp']
        if pg:
            assert got['autovacuum']['databases'] and got['autovacuum']['settings']
            assert any(s['transaction_seconds'] and s['transaction_seconds'] >= 3 for s in got['vacuum_blockers']['sessions']), got['vacuum_blockers']
        # the log for the last 10 minutes, with its most frequent messages
        now = int(time.time())
        r = c.get(f'/api/v1/servers/s/logs?since={now - 600}&until={now + 60}&templates=1')
        assert r.status_code == 200, r.get_json()
        logs = r.get_json()['logs']
        assert logs['window'] and 'templates' in logs, logs.keys()
        assert c.get(f'/api/v1/servers/s/logs?since={now}&until={now - 10}').status_code == 422
        assert c.get('/api/v1/servers/s/troubleshoot/nope').status_code == 404
        # Diagnose and solve problems sees the same conflict, and the connection test passes
        c.post('/api/v1/servers/s/health-check')
        d = c.post('/api/v1/servers/s/diagnose').get_json()
        areas = {(f['area'], f['status']) for f in d['findings']}
        assert ('Connection', 'ok') in areas and ('Locks', 'warn') in areas, d['findings']
    finally:
        for p in procs:
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                p.kill()
        dk('rm', '-f', name)
