"""
Performance tuning review on every engine (disposable containers of test_distros.py): planted problems are found -
a table full of dead rows (PostgreSQL), duplicate indexes, a table without a primary key, a session idle in a
transaction - and every area of the review answers with findings, settings compared with the machine, and data for
the charts. Read-only: the review changes nothing on the server.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import subprocess
import time

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PICK = [b for b in BEDS if b[0] in ('debian12-postgresql-pgdg', 'debian12-mysql-oracle', 'debian12-mariadb')]

PG_SETUP = """
CREATE TABLE tb_bloat (id int PRIMARY KEY, v text) WITH (autovacuum_enabled = off);
INSERT INTO tb_bloat SELECT g, md5(g::text) FROM generate_series(1, 50000) g;
DELETE FROM tb_bloat WHERE id > 5000;
CREATE INDEX tb_dup_a ON tb_bloat (v);
CREATE INDEX tb_dup_b ON tb_bloat (v);
CREATE TABLE tb_nopk (a int);
INSERT INTO tb_nopk SELECT g FROM generate_series(1, 3000) g;
ANALYZE tb_nopk;
"""
MY_SETUP = """
CREATE TABLE tb_dup (id INT PRIMARY KEY, v VARCHAR(40), KEY tb_dup_a (v), KEY tb_dup_b (v)) ENGINE=InnoDB;
CREATE TABLE tb_nopk (a INT) ENGINE=InnoDB;
INSERT INTO tb_nopk VALUES (1),(2),(3);
"""


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_tuning_review_finds_planted_problems(bed, key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22500 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    pg = engine == 'postgresql'
    cli = (f'PGPASSWORD=Db-pass-1 {env["PGBIN"]}/psql -h 127.0.0.1 -U dbadmin -d shop -v ON_ERROR_STOP=1' if pg
           else 'MYSQL_PWD=Db-pass-1 $(command -v mariadb || command -v mysql) -h 127.0.0.1 -udbadmin shop')
    procs = []
    try:
        r = subprocess.run(['docker', 'exec', '-i', name, 'sh', '-c', cli], input=PG_SETUP if pg else MY_SETUP, capture_output=True, text=True, timeout=180)
        assert r.returncode == 0, r.stdout + r.stderr
        # a session that opens a transaction and then does nothing
        idle = ("BEGIN; SELECT count(*) FROM orders;" if pg else "BEGIN; SELECT * FROM orders WHERE id = 1 FOR UPDATE;")
        procs.append(subprocess.Popen(['docker', 'exec', name, 'sh', '-c', f'(echo "{idle}"; sleep 40) | {cli}'],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(5)
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        res = c.get('/api/v1/servers/s/tuning')
        assert res.status_code == 200, res.get_json()
        out = res.get_json()
        assert [a['id'] for a in out['areas']] == ['now', 'vacuum', 'indexes', 'config', 'writes', 'memory', 'tools']
        assert out['machine']['memory'] and out['machine']['cores'] >= 1
        by_area = {a['id']: [f for f in out['findings'] if f['area'] == a['id']] for a in out['areas']}
        assert all(by_area.values()), 'every area says something (at least that it is fine)'
        text = '\n'.join(f'{f["title"]} | {" ".join(f.get("objects") or [])}' for f in out['findings'])
        assert 'duplicate' in text and 'tb_dup_a' in text and 'tb_dup_b' in text, text
        assert 'no primary key' in text and 'tb_nopk' in text, text
        data = out['data']
        assert data['pool']['oldest_idle_txn'] >= 3, data['pool']
        names = {x['name'] for x in data['settings']}
        if pg:
            assert {'shared_buffers', 'work_mem', 'max_wal_size', 'autovacuum_vacuum_scale_factor'} <= names, names
            bloat = next(x for x in data['dead_tables'] if x['table'].endswith('tb_bloat'))
            assert bloat['dead'] >= 40000 and bloat['dead_percent'] > 80, bloat
            assert 'dead rows' in text and 'tb_bloat' in text, text
            assert data['databases'] and all('wraparound_percent' in d for d in data['databases'])
            assert 'checkpoints_timed' in data['writes']
        else:
            assert {'innodb_buffer_pool_size', 'innodb_flush_method', 'slow_query_log', 'performance_schema'} <= names, names
            assert data['history_list_length'] is not None and data['cache'][0]['hit_percent'] is not None
            assert any(t['table'] == 'shop.tb_dup' for t in data['tables']), data['tables']
        assert data['waits'], 'what the sessions are doing'
    finally:
        for p in procs:
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                p.kill()
        dk('rm', '-f', name)
