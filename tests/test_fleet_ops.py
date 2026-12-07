"""Fleet operations without real servers: saved groups, who can take part (and why not), parameters compared side by
side from the values kept from the last read, the preview of a change (now -> new, problems), a group run's log."""
import time


def _portal(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    for n, engine in (('pg-a', 'postgresql'), ('pg-b', 'postgresql'), ('my-a', 'mysql')):
        assert c.post('/api/v1/servers', json={'name': n, 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                                               'settings': {'ssh_user': 'u', 'ssh_port': '1'}}).status_code == 201
    return c


def _row(name, value, **kw):
    return {'name': name, 'value': value, 'unit': '', 'category': 'Test', 'description': '', 'vartype': kw.get('vartype', 'integer'),
            'enumvals': kw.get('enumvals', []), 'min_val': kw.get('min_val', ''), 'max_val': kw.get('max_val', ''), 'apply': kw.get('apply', 'restart'),
            'default': '', 'source': 'configuration file', 'pending_restart': False, 'modified': True}


def test_groups(home):
    c = _portal(home)
    r = c.post('/api/v1/fleet/groups', json={'name': 'DR drill', 'servers': ['pg-a', 'pg-b']})
    assert r.status_code == 201, r.get_json()
    gid = r.get_json()['group']['id']
    assert c.post('/api/v1/fleet/groups', json={'name': 'dr drill', 'servers': ['pg-a']}).status_code == 422       # same name
    assert c.post('/api/v1/fleet/groups', json={'name': 'x', 'servers': []}).status_code == 422
    assert c.put(f'/api/v1/fleet/groups/{gid}', json={'name': 'DR', 'servers': ['pg-a', 'my-a']}).status_code == 200
    c.patch('/api/v1/servers/pg-a', json={'name': 'pg-z'})
    g = c.get('/api/v1/fleet/groups').get_json()['groups'][0]
    assert g['name'] == 'DR' and set(g['servers']) <= {'pg-a', 'pg-z', 'my-a'}
    c.delete('/api/v1/servers/my-a')
    assert 'my-a' not in c.get('/api/v1/fleet/groups').get_json()['groups'][0]['servers']
    assert c.delete(f'/api/v1/fleet/groups/{gid}').status_code == 204
    assert c.get('/api/v1/fleet/groups').get_json()['groups'] == []


def test_preview_and_compare(home):
    from fleetwarden import snapshots
    c = _portal(home)
    assert c.post('/api/v1/fleet/actions/preview', json={'servers': ['nope'], 'action': 'start'}).status_code == 404
    assert c.patch('/api/v1/servers/my-a', json={'enabled': False}).status_code == 200
    p = {x['name']: x for x in c.post('/api/v1/fleet/actions/preview', json={'servers': ['pg-a', 'my-a'], 'action': 'restart'}).get_json()['servers']}
    assert p['pg-a']['reason'] is None and p['my-a']['reason'] == 'Excluded from fleet operations.', p
    snapshots.put('pg-a', 'parameters', {'parameters': [_row('max_connections', '100', min_val='1', max_val='262143'),
                                                        _row('work_mem', '4MB', apply='dynamic'),
                                                        _row('wal_level', 'replica', vartype='enum', enumvals=['minimal', 'replica', 'logical'])]})
    snapshots.put('pg-b', 'parameters', {'parameters': [_row('max_connections', '200', min_val='1', max_val='262143'),
                                                        _row('work_mem', '4MB', apply='dynamic')]})
    d = c.post('/api/v1/fleet/parameters/compare', json={'servers': ['pg-a', 'pg-b', 'my-a']}).get_json()
    by = {r['name']: r for r in d['families']['postgresql']}
    assert by['max_connections']['differs'] and by['max_connections']['values'] == {'pg-a': '100', 'pg-b': '200'}
    assert not by['work_mem']['differs']
    assert by['wal_level']['differs']                          # missing on pg-b counts as a difference
    assert next(s for s in d['servers'] if s['name'] == 'my-a')['error'] == 'Excluded from fleet operations.'
    # preview of a change: now -> new per server, from the kept values; a value outside the server's limits is a problem
    v = {x['name']: x for x in c.post('/api/v1/fleet/parameters/preview', json={'servers': ['pg-a', 'pg-b'], 'params': {'max_connections': '300'}}).get_json()['servers']}
    assert v['pg-a']['reason'] is None and v['pg-a']['changes'][0]['now'] == '100' and v['pg-b']['changes'][0]['now'] == '200', v
    bad = c.post('/api/v1/fleet/parameters/preview', json={'servers': ['pg-a'], 'params': {'max_connections': '999999', 'nope_param': '1'}}).get_json()['servers'][0]
    assert 'must be at most 262143' in bad['reason'] and 'not a parameter of this server' in bad['reason'], bad
    from fleetwarden import api_v1
    assert api_v1._value_problem(_row('max_connections', '1', min_val='1', max_val='262143'), '999999') == 'must be at most 262143'
    assert api_v1._value_problem(_row('wal_level', 'x', vartype='enum', enumvals=['minimal', 'replica']), 'bogus').startswith('must be one of')
    assert api_v1._value_problem(_row('x', '1', vartype='bool'), 'maybe') == 'must be on or off'
    assert c.post('/api/v1/fleet/parameters/changes', json={'servers': ['my-a'], 'params': {'max_connections': '300'}}).status_code == 409


def test_group_health_run(home):
    c = _portal(home)
    r = c.post('/api/v1/fleet/actions', json={'servers': ['pg-a', 'pg-b'], 'action': 'health', 'mode': 'parallel'})
    assert r.status_code == 202, r.get_json()
    op_id = r.get_json()['operation']['id']
    for _ in range(120):
        op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if op['status'] != 'running':
            break
        time.sleep(0.25)
    out = '\n'.join(op['output'])
    assert op['status'] == 'failed' and '[pg-a] Failed' in out and '[pg-b] Failed' in out and 'Summary: 0 finished, 2 failed' in out, out
    # one at a time, stopping at the first failure: the second is not run
    r = c.post('/api/v1/fleet/actions', json={'servers': ['pg-a', 'pg-b'], 'action': 'health', 'mode': 'rolling', 'stop_on_failure': True})
    op_id = r.get_json()['operation']['id']
    for _ in range(120):
        op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if op['status'] != 'running':
            break
        time.sleep(0.25)
    out = '\n'.join(op['output'])
    assert '[pg-b] Not run: stopped after a failure' in out, out
