"""Database load without a server: statement normalizing, MySQL wait mapping, the average-active-sessions math, the
per-server setting (kept when other monitoring settings are saved), rename and delete."""
import time


def test_normalize_keeps_no_values():
    from fleetwarden.dbload import normalize
    assert normalize("SELECT * FROM t WHERE id IN (1,2, 3) AND name = 'a''b' AND f(10, 2.5) AND t1.c2 = -4") == \
        'SELECT * FROM t WHERE id IN (?, ...) AND name = ? AND f(?, ?) AND t1.c2 = ?'
    assert normalize('select  $1,\n  $2') == 'select $1, $2'


def test_mysql_waits():
    from fleetwarden.dbload import _my_wait
    assert _my_wait('wait/io/table/sql/handler', 'executing') == 'IO:table/sql/handler'
    assert _my_wait('wait/lock/metadata/sql/mdl', '') == 'Lock:metadata/sql/mdl'
    assert _my_wait('wait/io/socket/sql/client_connection', '') == 'Network:socket/sql/client_connection'
    assert _my_wait('', 'User lock') == 'Lock:User lock'
    assert _my_wait('', 'Waiting for table metadata lock') == 'Lock:Waiting for table metadata lock'
    assert _my_wait('', 'executing') == 'CPU' and _my_wait('', '') == 'CPU'


def test_average_active_sessions(home):
    from fleetwarden import dbload
    m = int(time.time()) // 60 * 60 - 600
    # minute 1: 60 samples, 120 CPU + 30 lock -> 2.5 AAS; minute 2: 60 samples, 60 CPU -> 1.0
    dbload.write('s', {m: 60, m + 60: 60}, {(m, 'CPU', 'q1', 'app', '10.0.0.5', 'shop'): 120,
                                            (m, 'Lock:transactionid', 'q2', 'app', '10.0.0.5', 'shop'): 30,
                                            (m + 60, 'CPU', 'q1', 'report', 'local', 'shop'): 60},
                 {'q1': 'SELECT ?', 'q2': 'UPDATE t SET a = ?'}, vcpus=4)
    d = dbload.load('s', m, m + 119, 'wait', points=2)
    assert d['samples'] == 120 and d['vcpus'] == 4 and d['avg_aas'] == 1.75 and d['max_aas'] == 2.5
    assert [g['label'] for g in d['groups']] == ['CPU', 'Lock:transactionid'] and d['groups'][0]['aas'] == 1.5
    top = dbload.top_items('s', m, m + 119, 'sql')
    assert top[0]['label'] == 'SELECT ?' and top[0]['aas'] == 1.5 and top[0]['by_wait'] == {'CPU': 1.5}
    assert top[1]['by_wait'] == {'Lock': 0.25}
    only = dbload.load('s', m, m + 119, 'user', filters={'sql': 'q1'})
    assert {g['label']: g['aas'] for g in only['groups']} == {'app': 1.0, 'report': 0.5}
    dbload.rename_server('s', 't')
    assert dbload.info('t')['minutes'] == 2 and dbload.info('s')['minutes'] == 0
    dbload.delete_server('t')
    assert dbload.info('t')['minutes'] == 0


def test_sampling_setting_is_kept(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                  'settings': {'ssh_user': 'u'}}).status_code == 201
    d = c.put('/api/v1/servers/s/monitoring-settings', json={'recording': 'fleet', 'retention_days': 'fleet', 'load_sampling': 'off'}).get_json()
    assert d['effective']['sampling'] is False and d['effective']['sampling_source'] == 'server'
    d = c.put('/api/v1/servers/s/monitoring-settings', json={'recording': 'on', 'retention_days': 7}).get_json()     # left out: kept
    assert d['effective']['sampling'] is False and d['effective']['recording'] is True
    r = c.get('/api/v1/servers/s/db-load?hours=1').get_json()
    assert r['load']['samples'] == 0 and r['sampling']['sampling'] is False
    assert c.get('/api/v1/servers/s/db-load?group=nope').status_code == 422
