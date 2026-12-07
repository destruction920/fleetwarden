"""Health checks run on their own: with metrics recording off, servers are still checked (status stays current) but
nothing is written to the metrics store. No server is contacted: opening a connection is replaced by a failure."""
import time

import pytest


@pytest.fixture()
def client(home, monkeypatch):
    from fleetwarden import transport
    from fleetwarden.app import create_app

    def no_route(server, connect_timeout=10):
        raise transport.TransportError('Timed out connecting to 192.0.2.10 port 22')
    monkeypatch.setattr(transport, 'open_for_server', no_route)
    c = create_app().test_client()
    c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    assert c.post('/api/v1/servers', json={'name': 'srv', 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10'}).status_code == 201
    return c


def test_health_checks_are_on_by_default_and_separate_from_metrics(client):
    from fleetwarden import metrics_collector
    s = metrics_collector.settings()
    assert s['health'] is True
    assert client.put('/api/settings', json={'settings': {'metrics_collection': 'off'}}).status_code == 200
    s = metrics_collector.settings()
    assert s['enabled'] is False and s['health'] is True
    assert client.put('/api/settings', json={'settings': {'health_checks': 'maybe'}}).status_code == 400


def test_with_recording_off_a_check_updates_status_but_stores_no_samples(client):
    from fleetwarden import metrics_store
    client.put('/api/settings', json={'settings': {'metrics_collection': 'off'}})
    server = client.get('/api/v1/servers/srv').get_json()['server']
    from fleetwarden import metrics_collector
    metrics_collector.collect_server(server)
    assert client.get('/api/v1/servers/srv').get_json()['server']['status'] == 'unreachable'
    assert metrics_store.info()['samples'] == 0
    metrics_collector.collect_server(server, record=True)          # "Collect now" always stores
    assert metrics_store.info()['samples'] > 0


def test_check_health_can_run_in_the_background(client):
    r = client.post('/api/v1/servers/srv/health-check?background=1')
    assert r.status_code == 202
    for _ in range(100):
        s = client.get('/api/v1/servers/srv').get_json()['server']
        if not s['checking'] and s['status'] != 'unknown':
            break
        time.sleep(0.05)
    assert s['status'] == 'unreachable' and 'Timed out' in s['health']['detail']
