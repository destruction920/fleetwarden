"""
The cloud-style metrics on real servers of every engine and many versions (disposable containers of test_distros.py):
two samples are taken, the database counts as up, and the engine's own metrics come back with values.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1     Subset: FLEETWARDEN_METRIC_BEDS=<bed>,<bed>
"""
import os

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
WANT = ['rocky8-postgresql-pgdg', 'fedora-postgresql', 'opensuse156-postgresql', 'rocky8-mysql', 'debian12-mysql-oracle',
        'opensuse156-mysql-oracle', 'rocky8-mariadb', 'alma9-mariadb', 'debian12-mariadb', 'alma9-mariadb-org', 'fedora-mariadb']
WANT = [x for x in os.environ.get('FLEETWARDEN_METRIC_BEDS', '').split(',') if x] or WANT
PICK = [b for b in BEDS if b[0] in WANT]
PG_KEYS = ['sessions_idle', 'commits_per_sec', 'rows_returned_per_sec', 'wal_bytes_per_sec', 'checkpoints', 'max_xid_age',
           'xid_wraparound_percent', 'replicas', 'dead_tuples', 'longest_transaction_seconds', 'read_iops', 'max_connections']
MY_KEYS = ['failed_connections', 'connections_opened', 'selects_per_sec', 'commits_per_sec', 'cache_hit_percent', 'row_lock_waits',
           'tmp_disk_tables', 'history_list_length', 'threads_running', 'open_tables', 'read_iops', 'max_connections']


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_cloud_metrics_on_a_real_server(bed, key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    try:
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        for _ in range(3):                    # the first sample learns the version; rates need two samples
            st = c.post('/api/v1/servers/s/metrics/collect').get_json()['status']
            assert st['ok'], st
        latest = c.get('/api/v1/servers/s/metrics?range=1h').get_json()['latest']
        assert latest.get('db_up', [0, 0])[1] == 1, (latest.get('db_up'), st)
        want = PG_KEYS if engine == 'postgresql' else MY_KEYS
        missing = [k for k in want if k not in latest]
        assert not missing, (missing, sorted(latest))
    finally:
        dk('rm', '-f', name)
