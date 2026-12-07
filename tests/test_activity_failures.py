"""A start or stop that fails is written to the activity log too, with its reason. No server is contacted."""
import time


def test_a_failed_start_is_recorded_with_its_reason(home, monkeypatch):
    from fleetwarden import api_v1, ops, transport
    from fleetwarden.app import create_app

    def fails(server, fn):
        raise ops.OpError('pg_ctl: could not start server')

    def no_route(server, connect_timeout=10):
        raise transport.TransportError('Timed out connecting to 192.0.2.10 port 22')
    monkeypatch.setattr(api_v1, '_on_server', fails)
    monkeypatch.setattr(api_v1, '_needs_secret', lambda *a, **k: None)
    monkeypatch.setattr(transport, 'open_for_server', no_route)
    c = create_app().test_client()
    c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    assert c.post('/api/v1/servers', json={'name': 'db1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10',
                                          'settings': {'ssh_user': 'nobody'}}).status_code == 201
    r = c.post('/api/v1/servers/db1/actions/start')
    assert r.status_code == 202, r.get_json()
    op = r.get_json()['operation']['id']
    for _ in range(100):
        if c.get(f'/api/v1/operations/{op}').get_json()['operation']['status'] != 'running':
            break
        time.sleep(0.05)
    entries = c.get('/api/v1/servers/db1/activity').get_json()['entries']
    e = next(x for x in entries if x['type'] == 'control')
    assert e['action'] == 'start' and e['status'] == 'failed' and 'could not start' in e['error'] and e['user'] == 'admin'


def test_notifications_list_operations_the_user_may_see(home, monkeypatch):
    from fleetwarden import api_v1, ops, transport
    from fleetwarden.app import create_app
    monkeypatch.setattr(api_v1, '_on_server', lambda server, fn: (_ for _ in ()).throw(ops.OpError('pg_ctl: could not start server')))
    monkeypatch.setattr(api_v1, '_needs_secret', lambda *a, **k: None)
    monkeypatch.setattr(transport, 'open_for_server', lambda server, connect_timeout=10: (_ for _ in ()).throw(transport.TransportError('no route')))
    c = create_app().test_client()
    c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    for n in ('db1', 'db2'):
        c.post('/api/v1/servers', json={'name': n, 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10', 'settings': {'ssh_user': 'nobody'}})
    op = c.post('/api/v1/servers/db1/actions/start').get_json()['operation']['id']
    for _ in range(100):
        if c.get(f'/api/v1/operations/{op}').get_json()['operation']['status'] != 'running':
            break
        time.sleep(0.05)
    listed = c.get('/api/v1/operations').get_json()['operations']
    assert listed[0]['id'] == op and listed[0]['user'] == 'admin' and listed[0]['action'] == 'start' and listed[0]['status'] == 'failed'
    assert 'output' not in listed[0]
    c.post('/api/users', json={'temporary': False, 'username': 'other', 'password': 'Long-enough-pass-42', 'grants': [{'role': 'viewer', 'scope': {'type': 'servers', 'servers': ['db2']}}]})
    o = c.application.test_client()
    o.post('/login', json={'username': 'other', 'password': 'Long-enough-pass-42'})
    assert o.get('/api/v1/operations').get_json()['operations'] == []                 # db1 is not theirs to see
