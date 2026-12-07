"""Metrics: parsing what a server prints, turning counters into rates, and keeping samples on the portal's disk."""
import os
import time

import pytest

from fleetwarden import metrics, metrics_collector, metrics_store

OS_1 = '''now=1000
cpu_total=10000
cpu_idle=8000
mem_total=8000000000
mem_available=6000000000
swap_total=0
swap_free=0
load1=0.50
net_rx=1000000
net_tx=2000000
disk_read=5000000
disk_write=7000000
fs_total=100000000000
fs_used=25000000000
fs_avail=75000000000
'''
OS_2 = OS_1.replace('cpu_total=10000', 'cpu_total=11000').replace('cpu_idle=8000', 'cpu_idle=8500') \
    .replace('net_rx=1000000', 'net_rx=1600000').replace('disk_write=7000000', 'disk_write=7120000')
PG_1 = 'connections,12\nactive_connections,3\nmax_connections,100\nxacts,5000\ndeadlocks_total,2\nblks_read,100\nblks_hit,900\ndb_size,123456789\ndb_uptime,3600\nlongest_query,1.5\nreplication_lag,0\n'
PG_2 = PG_1.replace('xacts,5000', 'xacts,5600').replace('deadlocks_total,2', 'deadlocks_total,3').replace('blks_read,100', 'blks_read,110').replace('blks_hit,900', 'blks_hit,1090')
MY = 'Threads_connected\t7\nThreads_running\t2\nQuestions\t9000\nCom_commit\t100\nCom_rollback\t5\nUptime\t777\nSlow_queries\t4\nmax_connections\t151\ndb_size\t5555\n'


def _sample(os_text, db_text, prev, family='postgresql', at=None):
    os_raw = metrics.parse_pairs(os_text)
    if at is not None:
        os_raw['now'] = at
    return metrics.derive(os_raw, metrics.parse_db(db_text, family) if db_text is not None else None, prev, family)


def test_the_first_sample_has_levels_but_no_rates():
    m, _ = _sample(OS_1, PG_1, None)
    assert m['server_up'] == 1 and m['db_up'] == 1
    assert m['memory_percent'] == 25.0 and m['memory_used'] == 2000000000 and m['storage_percent'] == 25.0
    assert m['connections'] == 12 and m['connections_percent'] == 12.0 and m['db_size'] == 123456789
    assert 'cpu_percent' not in m and m['tps'] is None and m['net_in_bps'] is None, 'a rate needs two samples'
    assert 'swap_percent' not in m, 'no swap configured: nothing to report'


def test_the_second_sample_turns_counters_into_rates():
    _, raw = _sample(OS_1, PG_1, None, at=1000)
    m, _ = _sample(OS_2, PG_2, raw, at=1060)
    assert m['cpu_percent'] == 50.0                       # 1000 ticks passed, 500 of them idle
    assert m['net_in_bps'] == 10000.0 and m['net_out_bps'] == 0.0
    assert m['disk_write_bps'] == 2000.0 and m['tps'] == 10.0
    assert m['deadlocks'] == 1 and m['cache_hit_percent'] == 95.0


def test_a_counter_that_went_backwards_is_not_reported_as_a_rate():
    _, raw = _sample(OS_2, PG_2, None, at=1000)
    m, _ = _sample(OS_1, PG_1, raw, at=1060)              # the server restarted: every counter is smaller
    assert m['tps'] is None and m['net_in_bps'] is None and 'cpu_percent' not in m and 'deadlocks' not in m


def test_a_database_that_does_not_answer_is_down_and_no_database_part_means_unknown():
    m, _ = _sample(OS_1, '', None)
    assert m['db_up'] == 0 and 'connections' not in m and m['memory_percent'] == 25.0
    m, _ = _sample(OS_1, None, None)
    assert 'db_up' not in m


def test_mysql_family_numbers():
    _, raw = _sample(OS_1, MY, None, family='mysql', at=1000)
    m, _ = _sample(OS_1, MY.replace('Questions\t9000', 'Questions\t9600').replace('Com_commit\t100', 'Com_commit\t160').replace('Slow_queries\t4', 'Slow_queries\t6'),
                   raw, family='mysql', at=1060)
    assert m['connections'] == 7 and m['active_connections'] == 2 and m['connections_percent'] == round(700 / 151, 2)
    assert m['qps'] == 10.0 and m['tps'] == 1.0 and m['slow_queries'] == 2 and m['db_size'] == 5555 and m['db_uptime'] == 777


def test_mysql_sessions_transactions_and_redo():
    extra = ('longest_query\t12\nsessions_idle\t5\nlongest_trx\t400\ntrx_lock_wait\t2\nidle_in_trx\t1\nidle_in_trx_age\t90\n'
             'Innodb_buffer_pool_pages_dirty\t50\nInnodb_buffer_pool_pages_total\t1000\n')
    _, raw = _sample(OS_1, MY + extra + 'Innodb_os_log_written\t1000\nInnodb_log_waits\t3\n', None, family='mysql', at=1000)
    m, _ = _sample(OS_1, MY + extra + 'Innodb_os_log_written\t7000\nInnodb_log_waits\t5\n', raw, family='mysql', at=1060)
    assert m['longest_query_seconds'] == 12 and m['sessions_idle'] == 5 and m['longest_transaction_seconds'] == 400
    assert m['sessions_waiting_lock'] == 2 and m['sessions_idle_in_transaction'] == 1 and m['idle_in_transaction_seconds'] == 90
    assert m['wal_bytes_per_sec'] == 100.0 and m['log_waits'] == 2 and m['dirty_pages_percent'] == 5.0


def test_catalog_is_engine_aware_and_complete():
    pg, my = {m['key'] for m in metrics.catalog_for('postgresql')}, {m['key'] for m in metrics.catalog_for('mysql')}
    assert 'cache_hit_percent' in pg and 'cache_hit_percent' in my and 'qps' in my and 'qps' not in pg
    assert 'wal_bytes_per_sec' in pg and 'wal_bytes_per_sec' in my and 'failed_connections' in my and 'failed_connections' not in pg
    # the book's leading indicators exist on every engine
    for k in ('idle_in_transaction_seconds', 'longest_transaction_seconds', 'sessions_waiting_lock', 'longest_query_seconds'):
        assert k in pg and k in my, k
    assert 'checkpoints_requested_percent' in pg and 'dirty_pages_percent' in my
    assert all(m['label'] and m['unit'] and m['group'] and m['description'] for m in metrics.CATALOG)
    produced, _ = _sample(OS_2, PG_2, _sample(OS_1, PG_1, None, at=1000)[1], at=1060)
    assert set(produced) <= {m['key'] for m in metrics.CATALOG}, 'every produced metric is described in the catalogue'


def test_samples_are_kept_on_the_portal_disk_and_averaged_into_points(home):
    now = int(time.time())
    for i in range(120):
        metrics_store.write('s1', now - 7200 + i * 60, {'cpu_percent': float(i % 10), 'load1': None})
    info = metrics_store.info()
    assert info['path'].startswith(home) and os.path.exists(info['path']) and info['samples'] == 120
    data, step = metrics_store.series('s1', ['cpu_percent', 'load1'], now - 7200, now, points=12)
    assert step == 600 and 12 <= len(data['cpu_percent']) <= 13 and data['load1'] == []
    assert all(0 <= v <= 9 for _, v in data['cpu_percent'])
    assert metrics_store.latest('s1')['cpu_percent'][1] == 9.0
    assert metrics_store.purge(now - 3600) == 60 and metrics_store.info()['samples'] == 60
    metrics_store.rename_server('s1', 's2')
    assert metrics_store.latest('s1') == {} and 'cpu_percent' in metrics_store.latest('s2')
    metrics_store.delete_server('s2')
    assert metrics_store.info()['samples'] == 0


@pytest.fixture()
def client(home, monkeypatch):
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    return c


def test_metrics_api_serves_the_catalogue_and_stored_points(client):
    client.post('/api/v1/servers', json={'name': 'm1', 'engine': 'postgresql', 'connection': 'docker', 'address': 'no-such-container'})
    now = int(time.time())
    metrics_store.write('m1', now - 120, {'cpu_percent': 10, 'connections': 4})
    metrics_store.write('m1', now - 60, {'cpu_percent': 30, 'connections': 6})
    r = client.get('/api/v1/servers/m1/metrics?range=1h&metrics=cpu_percent,connections').get_json()
    assert [v for _, v in r['series']['cpu_percent']] == [10.0, 30.0] and r['latest']['connections'][1] == 6.0
    assert {m['key'] for m in r['catalog']} >= {'cpu_percent', 'storage_percent', 'tps'} and r['collection']['interval'] == 60
    assert client.get('/api/v1/servers/m1/metrics?range=99y').status_code == 422
    assert client.get('/api/v1/servers/m1/metrics?metrics=nope').status_code == 422
    s = client.get('/api/v1/metrics/settings').get_json()
    assert s['settings'] == {'enabled': True, 'health': True, 'interval': 60, 'retention_days': 30} and s['storage']['samples'] == 4


def test_a_server_that_cannot_be_reached_is_recorded_as_down_not_dropped(client):
    client.post('/api/v1/servers', json={'name': 'm1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1', 'settings': {'ssh_port': '1'}})
    r = client.post('/api/v1/servers/m1/metrics/collect').get_json()['status']
    assert r['ok'] is False and r['error']
    assert metrics_store.latest('m1')['server_up'][1] == 0.0
    assert client.get('/api/v1/servers/m1').get_json()['server']['status'] == 'unreachable'
    assert client.get('/api/v1/servers/m1/metrics').get_json()['collection']['status']['error'] == r['error']


def test_metrics_follow_a_rename_and_go_with_a_deleted_server(client):
    client.post('/api/v1/servers', json={'name': 'm1', 'engine': 'postgresql', 'connection': 'docker', 'address': 'x'})
    metrics_store.write('m1', int(time.time()), {'cpu_percent': 5})
    client.patch('/api/v1/servers/m1', json={'name': 'm2'})
    assert 'cpu_percent' in metrics_store.latest('m2') and metrics_store.latest('m1') == {}
    client.delete('/api/v1/servers/m2')
    assert metrics_store.latest('m2') == {}


def test_collection_settings_are_validated(client):
    assert client.put('/api/settings', json={'settings': {'metrics_interval_seconds': '5'}}).status_code == 400
    assert client.put('/api/settings', json={'settings': {'metrics_collection': 'maybe'}}).status_code == 400
    assert client.put('/api/settings', json={'settings': {'metrics_interval_seconds': '120', 'metrics_retention_days': '7', 'metrics_collection': 'off'}}).status_code == 200
    assert metrics_collector.settings() == {'enabled': False, 'health': True, 'interval': 120, 'retention_days': 7}


def test_connect_page_gives_commands_without_any_secret(client):
    client.post('/api/v1/secrets', json={'name': 'l', 'kind': 'ssh_password', 'username': 'dbadmin', 'password': 'S3cret-value-1'})
    client.post('/api/v1/servers', json={'name': 'c1', 'engine': 'postgresql', 'connection': 'ssh_password', 'address': '10.0.0.7',
                                        'settings': {'ssh_credential': 'l', 'ssh_port': '2222'}})
    r = client.get('/api/v1/servers/c1/connect')
    text = r.get_data(as_text=True)
    items = {i['title']: i['value'] for i in r.get_json()['connect']['items']}
    assert items['Open a terminal on the server'] == 'ssh -p 2222 dbadmin@10.0.0.7'
    assert items['Open the database client on the server'] == 'sudo -u postgres psql'
    assert items['Connection URI'] == 'postgresql://<user>:<password>@10.0.0.7:5432/postgres' and 'S3cret-value-1' not in text


def test_a_failed_check_records_which_part_failed_and_why(client):
    client.post('/api/v1/servers', json={'name': 'h1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1', 'settings': {'ssh_port': '1'}})
    s = client.post('/api/v1/servers/h1/health-check').get_json()['server']
    assert s['status'] == 'unreachable' and s['health']['database'] == 'unknown'
    assert s['health']['detail'] and s['health']['diagnosis']['title'] and s['health']['diagnosis']['fixes']
    assert metrics_store.latest('h1')['server_up'][1] == 0.0, 'a health check is also a sample'
    client.delete('/api/v1/servers/h1')
    client.post('/api/v1/servers', json={'name': 'h1', 'engine': 'postgresql', 'connection': 'docker', 'address': 'x'})
    assert client.get('/api/v1/servers/h1').get_json()['server']['status'] == 'unknown', 'a new server does not inherit an old result'


# ------------------------------------------------------------ detection
class FakeTransport:
    """Answers commands from a table, so parsing can be tested without a server."""
    name = 'ssh'

    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def run(self, command, *, timeout=60, stdin=None):
        from fleetwarden.transport.base import Result
        self.seen.append(command)
        for key, out in self.answers.items():
            if key in command:
                return Result(0, out, '')
        return Result(1, '', 'not found')


def test_the_storage_numbers_follow_the_data_folder_even_when_it_cannot_be_opened():
    """The script finds the mount point from the system's mount table, so it needs no access to the folder itself."""
    script = metrics._OS_SCRIPT
    assert '/proc/mounts' in script and 'df -Pk "${MNT:-/}"' in script


def test_port_programs_and_data_are_read_from_what_is_running():
    from fleetwarden import ops
    assert ops._port_in('/usr/pgsql-16/bin/postgres -D /pgdata/16 -p 5433') == '5433'
    assert ops._port_in('postgres -c port=6432 -D /x') == '6432' and ops._port_in('/usr/sbin/mysqld --port=3307') == '3307'
    assert ops._port_in('/usr/pgsql-16/bin/postgres -D /pgdata/16') == ''
    t = FakeTransport({'ls -a': '/var/run/postgresql/.\n/var/run/postgresql/.s.PGSQL.5433\n/var/run/postgresql/.s.PGSQL.5433.lock\n/tmp/.s.PGSQL.6000\n'})
    assert ops._sockets(t) == {'5433': '/var/run/postgresql', '6000': '/tmp'}
    unit = ('[Service]\nEnvironment=PGDATA=/data/pg16/\nEnvironment=PGPORT=5544\n'
            'ExecStart=/opt/pgsql-16.4/bin/postmaster -D ${PGDATA}\n')
    hints = ops._unit_hints(FakeTransport({'systemctl cat': unit}), 'postgresql-16')
    assert hints == {'data_dir': '/data/pg16', 'port': '5544', 'bin_dir': '/opt/pgsql-16.4/bin'}
    assert ops._version_in('/opt/pgsql-16.4/bin') == '16.4' and ops._version_in('/usr/lib/postgresql/15/bin') == '15' and ops._version_in('/data') == ''


def test_with_several_instances_nothing_is_guessed():
    from fleetwarden import ops
    a = {'pid': 10, 'port': '5432', 'data_dir': '/pg/a', 'socket_dir': '', 'bin_dir': '', 'args': ''}
    b = {'pid': 20, 'port': '5433', 'data_dir': '/pg/b', 'socket_dir': '', 'bin_dir': '', 'args': ''}
    assert ops.choose_instance([a]) is a and ops.choose_instance([]) is None
    with pytest.raises(ops.Ambiguous) as exc:
        ops.choose_instance([a, b])
    assert '5432, 5433' in exc.value.text and 'Nothing was changed' in exc.value.text
    assert ops.choose_instance([a, b], port='5433') is b and ops.choose_instance([a, b], data_dir='/pg/a/') is a
    assert ops.choose_instance([a, b], port='6000') is None, 'the chosen instance is not running: never fall back to another one'
    unknown = dict(b, port='')
    with pytest.raises(ops.Ambiguous):
        ops.choose_instance([a, unknown], port='5433')          # cannot be sure: b's port is unknown


def test_a_new_server_is_checked_in_the_background_without_anyone_asking(client, monkeypatch):
    import time as _t
    monkeypatch.delenv('FLEETWARDEN_NO_BACKGROUND_CHECKS')
    client.post('/api/v1/servers', json={'name': 'auto1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1', 'settings': {'ssh_port': '1'}})
    end = _t.time() + 20
    while _t.time() < end and client.get('/api/v1/servers/auto1').get_json()['server']['status'] == 'unknown':
        _t.sleep(0.3)
    s = client.get('/api/v1/servers/auto1').get_json()['server']
    assert s['status'] == 'unreachable' and s['health']['detail'] and s['checking'] is False, 'checked without any click'
    # changing the connection checks again by itself
    client.patch('/api/v1/servers/auto1', json={'connection': 'ssh', 'settings': {'ssh_port': '2'}})
    end = _t.time() + 20
    while _t.time() < end and 'port 2' not in (client.get('/api/v1/servers/auto1').get_json()['server']['health']['detail'] or ''):
        _t.sleep(0.3)
    assert 'port 2' in client.get('/api/v1/servers/auto1').get_json()['server']['health']['detail']


# ------------------------------------------------- kept views: never shown as current without a fresh read
def test_every_open_reads_again_and_a_failed_read_is_said_plainly(client, monkeypatch):
    import time as _t
    from fleetwarden import snapshots
    client.post('/api/v1/servers', json={'name': 'k1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                                        'settings': {'ssh_port': '1', 'privilege_method': 'sudo'}})
    snapshots.put('k1', 'databases', [{'name': 'old_db', 'size': 1, 'connections': 0}])
    monkeypatch.delenv('FLEETWARDEN_NO_BACKGROUND_CHECKS')
    r = client.get('/api/v1/servers/k1/databases').get_json()
    assert r['databases'][0]['name'] == 'old_db' and r['refreshing'] is True, 'shown at once, and read again straight away'
    end = _t.time() + 20
    while _t.time() < end:
        r = client.get('/api/v1/servers/k1/databases?peek=1').get_json()
        if not r['refreshing']:
            break
        _t.sleep(0.2)
    assert r['refreshing'] is False and r['refresh_error'], 'the failed read is reported, the old values stay marked'
    assert client.get('/api/v1/servers/k1/databases?refresh=1').status_code == 502
    snapshots.put('k1', 'parameters', {'parameters': [], 'from_file': False})
    snapshots.drop('k1', 'parameters')
    assert snapshots.get('k1', 'parameters') is None
    client.delete('/api/v1/servers/k1')
    assert snapshots.get('k1', 'databases') is None


def test_the_cloud_style_metrics_postgresql():
    """Sessions by state, row traffic, commits / rollbacks, temp files, WAL, wraparound, replication, checkpoints."""
    extra1 = ('sessions_idle,5\nsessions_idle_in_transaction,1\nsessions_waiting_lock,2\noldest_backend,300\nlongest_transaction,12\n'
              'autovacuum_workers,1\nxact_commit,4000\nxact_rollback,10\ntup_returned,1000\ntup_fetched,500\ntup_inserted,60\n'
              'tup_updated,30\ntup_deleted,6\ntemp_files,2\ntemp_bytes,1000\nconflicts,0\nblk_read_time,100\nblk_write_time,50\n'
              'max_xid_age,214748364\ndead_tuples,77\nlive_tuples,1000\nwal_position,1000000\nreplicas,1\nreplication_lag_bytes,2048\n'
              'inactive_slots,0\nslot_retained_wal,4096\nwal_storage,16777216\ncheckpoints,10\ncheckpoint_buffers,100\n'
              'sessions_total,50\nsessions_bad,1\nserver_version_num,170004\n')
    extra2 = (extra1.replace('xact_commit,4000', 'xact_commit,4600').replace('tup_inserted,60', 'tup_inserted,180')
              .replace('temp_files,2', 'temp_files,5').replace('wal_position,1000000', 'wal_position,1600000')
              .replace('checkpoints,10', 'checkpoints,11').replace('sessions_total,50', 'sessions_total,62'))
    os1 = OS_1 + 'disk_read_ops=1000\ndisk_write_ops=2000\nio_ticks_sda=10000\ncpu_iowait=100\ndisk_inflight=3\n'
    os2 = os1.replace('disk_read_ops=1000', 'disk_read_ops=1600').replace('disk_write_ops=2000', 'disk_write_ops=3200') \
        .replace('io_ticks_sda=10000', 'io_ticks_sda=40000').replace('cpu_iowait=100', 'cpu_iowait=150').replace('cpu_total=10000', 'cpu_total=11000')
    _, raw = _sample(os1, PG_1 + extra1, None, at=1000)
    m, _ = _sample(os2, PG_2 + extra2, raw, at=1060)
    assert m['sessions_idle'] == 5 and m['sessions_idle_in_transaction'] == 1 and m['sessions_waiting_lock'] == 2
    assert m['commits_per_sec'] == 10.0 and m['rows_inserted_per_sec'] == 2.0 and m['temp_files'] == 3
    assert m['wal_bytes_per_sec'] == 10000.0 and m['checkpoints'] == 1 and m['connections_opened'] == 12
    assert m['xid_wraparound_percent'] == 10.0 and m['replication_lag_bytes'] == 2048 and m['wal_storage'] == 16777216
    assert m['read_iops'] == 10.0 and m['write_iops'] == 20.0 and m['iops'] == 30.0 and m['io_percent'] == 50.0
    assert m['cpu_iowait_percent'] == 5.0 and m['disk_queue_depth'] == 3 and m['max_connections'] == 100
    assert set(m) <= {x['key'] for x in metrics.CATALOG}


def test_the_cloud_style_metrics_mysql_family():
    """Failed connections, statements by kind, buffer pool hit, row locks, temp tables on disk, history list."""
    more = ('Aborted_connects\t3\nAborted_clients\t1\nConnections\t100\nCom_select\t1000\nCom_insert\t100\nCom_update\t50\n'
            'Com_delete\t5\nInnodb_buffer_pool_read_requests\t10000\nInnodb_buffer_pool_reads\t100\nInnodb_row_lock_waits\t2\n'
            'Innodb_row_lock_time\t40\nCreated_tmp_disk_tables\t1\nCreated_tmp_tables\t9\nTable_locks_waited\t0\nOpen_tables\t64\n'
            'Innodb_deadlocks\t1\ntrx_rseg_history_len\t25\n')
    _, raw = _sample(OS_1, MY + more, None, family='mysql', at=1000)
    more2 = (more.replace('Aborted_connects\t3', 'Aborted_connects\t5').replace('Com_select\t1000', 'Com_select\t1600')
             .replace('Innodb_buffer_pool_read_requests\t10000', 'Innodb_buffer_pool_read_requests\t20000')
             .replace('Innodb_buffer_pool_reads\t100', 'Innodb_buffer_pool_reads\t200').replace('Innodb_deadlocks\t1', 'Innodb_deadlocks\t2'))
    m, _ = _sample(OS_1, MY + more2, raw, family='mysql', at=1060)
    assert m['failed_connections'] == 2 and m['selects_per_sec'] == 10.0 and m['cache_hit_percent'] == 99.0
    assert m['deadlocks'] == 1 and m['history_list_length'] == 25 and m['open_tables'] == 64 and m['threads_running'] == 2
    assert set(m) <= {x['key'] for x in metrics.CATALOG}
