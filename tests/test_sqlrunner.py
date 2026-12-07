"""SQL reader: filters, validation, runs that cannot reach their servers, and the CSV built from a run."""
import json
import time

import pytest

from fleetwarden import sqlrunner


def test_filter_patterns_work_like_sql_like_and_ignore_case():
    p = sqlrunner.patterns('%-PROD, INTERNAL-%')
    assert sqlrunner.matches('aesthetic-prod', p) and sqlrunner.matches('INTERNAL-tools', p)
    assert not sqlrunner.matches('aesthetic-test', p) and not sqlrunner.matches('my-internal-x', p)
    assert sqlrunner.matches('anything', sqlrunner.patterns('')), 'no filter: every database'
    one = sqlrunner.patterns('db_')
    assert sqlrunner.matches('db1', one) and not sqlrunner.matches('db12', one)
    assert sqlrunner.matches('a.b', sqlrunner.patterns('a.b')) and not sqlrunner.matches('axb', sqlrunner.patterns('a.b')), 'dots are literal'


@pytest.fixture()
def client(home, monkeypatch):
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    return c


def _server(client, name, engine='postgresql', **settings):
    r = client.post('/api/v1/servers', json={'name': name, 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                                            'settings': {'ssh_port': '1', 'privilege_method': 'sudo', **settings}})
    assert r.status_code == 201, r.get_json()


def test_targets_are_grouped_by_engine_and_excluded_servers_are_shown_but_not_usable(client):
    _server(client, 'pg-a')
    _server(client, 'pg-b')
    _server(client, 'my-a', engine='mysql')
    client.patch('/api/v1/servers/pg-b', json={'enabled': False})
    groups = {g['name']: g for g in client.get('/api/v1/sql/targets').get_json()['groups']}
    assert set(groups) == {'PostgreSQL', 'MySQL'}
    pg = {s['name']: s['available'] for s in groups['PostgreSQL']['servers']}
    assert pg == {'pg-a': True, 'pg-b': False}
    r = client.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': ['pg-b']})
    assert r.status_code == 422 and 'excluded' in r.get_json()['error']


def test_only_read_statements_are_accepted_for_every_engine_involved(client):
    _server(client, 'pg-a')
    _server(client, 'my-a', engine='mysql')
    for sql in ('DELETE FROM t', 'DROP TABLE t', 'SELECT 1; SELECT 2', 'UPDATE t SET a=1'):
        r = client.post('/api/v1/sql/runs', json={'sql': sql, 'servers': ['pg-a', 'my-a']})
        assert r.status_code == 422 and r.get_json()['field'] == 'sql', sql
    assert client.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': []}).get_json()['field'] == 'servers'
    assert client.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': ['nope']}).status_code == 422
    r = client.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': ['pg-a'], 'databases': {'pg-a': ['bad name;']}})
    assert r.status_code == 422 and r.get_json()['field'] == 'databases'


def test_a_run_on_an_unreachable_server_finishes_with_the_reason(client):
    _server(client, 'pg-a')
    r = client.post('/api/v1/sql/runs', json={'sql': 'SELECT 1', 'servers': ['pg-a'], 'databases': {'pg-a': ['app1', 'app2']}})
    assert r.status_code == 202, r.get_json()
    run_id = r.get_json()['run']['id']
    end = time.time() + 30
    while time.time() < end:
        run = client.get(f'/api/v1/sql/runs/{run_id}').get_json()['run']
        if run['status'] != 'running':
            break
        time.sleep(0.3)
    assert run['status'] == 'done' and run['errors'] >= 1 and run['rows'] == 0
    assert any('pg-a' in line['text'] and line['level'] == 'error' for line in run['log'])
    assert {(t['database'], t['status']) for t in run['targets']} == {('app1', 'error'), ('app2', 'error')}
    assert all(t['error'] for t in run['targets']), 'each database says why it failed'
    log = client.get('/api/v1/activity?limit=5').get_data(as_text=True)
    assert 'sql_reader' in log


def test_a_missing_su_password_is_reported_per_server_not_as_a_crash(client):
    _server(client, 'pg-su', privilege_method='su')
    r = client.post('/api/v1/sql/databases', json={'servers': ['pg-su']})
    assert 'password' in r.get_json()['servers'][0]['error']


def test_csv_has_extra_columns_first_and_every_column_seen(home):
    run = sqlrunner.Run('admin', {'postgresql': 'SELECT 1'}, [], {'max_rows': 10, 'timeout_s': 5, 'filter': ''})
    run.add('s1', 'db1', ['a', 'b'], [['1', 'x'], ['2', 'y']], False)
    run.add('s2', 'db2', ['a', 'c'], [['3', 'z,with comma']], False)
    text = ''.join(sqlrunner.csv_chunks(run)).lstrip('﻿').splitlines()
    assert text[0] == 'Server,Database,a,b,c'
    assert text[1] == 's1,db1,1,x,' and text[3] == 's2,db2,3,,"z,with comma"'
    bare = ''.join(sqlrunner.csv_chunks(run, with_server=False, with_database=False)).lstrip('﻿').splitlines()
    assert bare[0] == 'a,b,c' and bare[1] == '1,x,'
    assert run.rows == 3 and len(run.preview) == 3 and json.loads(open(run.file, encoding='utf-8').readline())['s'] == 's1'
