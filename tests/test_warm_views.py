"""Opening a server starts reading Databases / Networking / Server parameters in the background, so those pages are
ready when clicked; a page opened while that read runs waits for it instead of reading a second time.
No server is contacted: the read itself is replaced by a slow fake."""
import threading
import time

import pytest


@pytest.fixture()
def client(home, monkeypatch):
    from fleetwarden import api_v1
    from fleetwarden.app import create_app
    calls = []
    gate = threading.Event()

    def fake_on_server(server, fn):
        calls.append(getattr(fn, '__name__', 'fn'))
        gate.wait(5)
        if server['name'] == 'broken':
            raise api_v1.ops.OpError('could not read: something failed')
        return [{'name': 'appdb', 'size_bytes': 1}] if fn.__name__ == 'databases' else {'parameters': [], 'from_file': False} \
            if fn.__name__ == 'parameters' else {'listen': []}
    monkeypatch.setattr(api_v1, '_on_server', fake_on_server)
    monkeypatch.setattr(api_v1, '_needs_secret', lambda *a, **k: None)
    c = create_app().test_client()
    c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    for n in ('srv', 'broken'):
        assert c.post('/api/v1/servers', json={'name': n, 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10'}).status_code == 201
    c.calls, c.gate = calls, gate
    return c


def test_opening_a_server_reads_its_pages_once_in_the_background(client):
    started = client.post('/api/v1/servers/srv/views/warm').get_json()['started']
    assert sorted(started) == ['databases', 'networking', 'parameters']
    assert client.post('/api/v1/servers/srv/views/warm').get_json()['started'] == []      # never twice at once
    r = client.get('/api/v1/servers/srv/databases').get_json()
    assert r['pending'] is True and r['databases'] is None                                # waits for that read
    client.gate.set()
    for _ in range(50):
        r = client.get('/api/v1/servers/srv/databases?peek=1').get_json()
        if not r.get('pending'):
            break
        time.sleep(0.05)
    assert r['databases'][0]['name'] == 'appdb'
    assert client.calls.count('databases') == 1                                         # one read, not two
    assert client.post('/api/v1/servers/srv/views/warm').get_json()['started'] == []      # just read: not again


def test_a_failed_first_read_is_reported_with_its_reason(client):
    client.post('/api/v1/servers/broken/views/warm')
    client.gate.set()
    for _ in range(50):
        r = client.get('/api/v1/servers/broken/databases?peek=1')
        if r.status_code != 200:
            break
        time.sleep(0.05)
    assert r.status_code == 502 and 'something failed' in r.get_json()['error']


def test_a_server_known_to_be_unreachable_answers_at_once(client):
    from fleetwarden.host_health import record_check
    record_check('srv', 'unreachable', 'unknown', 'Timed out connecting to 192.0.2.10 port 22', {'code': 'net.timeout', 'title': 'x', 'explanation': 'y', 'fixes': []})
    started = time.monotonic()
    r = client.get('/api/v1/servers/srv/databases')
    assert time.monotonic() - started < 1 and client.calls == []           # nothing was tried
    assert r.status_code == 503 and 'could not be reached' in r.get_json()['error'] and r.get_json()['diagnosis']['code'] == 'net.timeout'
    assert client.post('/api/v1/servers/srv/views/warm').get_json()['started'] == []
    client.gate.set()
    r = client.get('/api/v1/servers/srv/databases?refresh=1')                # Try again really tries
    assert r.status_code == 200 and client.calls == ['databases']


def test_a_read_that_cannot_connect_marks_the_server_unreachable(client, monkeypatch):
    from fleetwarden import api_v1, transport

    def no_route(server, fn):
        raise transport.TransportError('Timed out connecting to 192.0.2.10 port 22')
    monkeypatch.setattr(api_v1, '_on_server', no_route)
    assert client.get('/api/v1/servers/srv/databases?refresh=1').status_code == 502
    s = client.get('/api/v1/servers/srv').get_json()['server']
    assert s['status'] == 'unreachable'
    assert client.get('/api/v1/servers/srv/parameters').status_code == 503   # the next page answers at once
