"""Monitoring settings of one server: record metrics (fleet default / on / off) and how long they are kept.
No real server is contacted: the portal's own settings and metrics store only."""
import time

import pytest

PW = 'Long-enough-pass-42'


@pytest.fixture()
def admin(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code == 200
    for name in ('db-1', 'db-2'):
        assert c.post('/api/v1/servers', json={'name': name, 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10',
                                               'enabled': False}).status_code == 201
    return c


def test_fleet_default_and_per_server_choice(admin):
    from fleetwarden import config, metrics_collector
    d = admin.get('/api/v1/servers/db-1/monitoring-settings').get_json()
    assert d['own'] == {} and d['effective']['recording_source'] == 'fleet' and d['effective']['retention_days'] == d['fleet']['retention_days']
    # this server off while the fleet records; the other one on while the fleet does not
    assert admin.put('/api/v1/servers/db-1/monitoring-settings', json={'recording': 'off', 'retention_days': 7}).status_code == 200
    config.save_settings({**config.get_settings(), 'metrics_collection': 'off'}) if hasattr(config, 'save_settings') else None
    assert admin.put('/api/v1/servers/db-2/monitoring-settings', json={'recording': 'on'}).status_code == 200
    e1, e2 = metrics_collector.for_server('db-1'), metrics_collector.for_server('db-2')
    assert e1['recording'] is False and e1['recording_source'] == 'server' and e1['retention_days'] == 7
    assert e2['recording'] is True and e2['recording_source'] == 'server'
    # back to the fleet's
    d = admin.put('/api/v1/servers/db-1/monitoring-settings', json={'recording': 'fleet', 'retention_days': 'fleet'}).get_json()
    assert d['own'] == {} and d['effective']['recording_source'] == 'fleet'
    log = admin.get('/api/v1/activity').get_json()
    entries = [e for e in log.get('entries', log.get('activity', [])) if e['type'] == 'monitoring_settings_changed']
    assert any({'field': 'Keep metrics', 'old': 'default for all servers', 'new': '7 days'} in e['diff'] for e in entries), entries


def test_bad_values_and_who_may_change(admin):
    assert admin.put('/api/v1/servers/db-1/monitoring-settings', json={'recording': 'sometimes'}).status_code == 422
    assert admin.put('/api/v1/servers/db-1/monitoring-settings', json={'retention_days': 0}).status_code == 422
    assert admin.put('/api/v1/servers/db-1/monitoring-settings', json={'retention_days': 'lots'}).status_code == 422
    assert admin.post('/api/users', json={'temporary': False, 'username': 'viewer', 'password': PW, 'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]}).status_code == 200
    viewer = admin.application.test_client()
    assert viewer.post('/login', json={'username': 'viewer', 'password': PW}).status_code == 200
    assert viewer.get('/api/v1/servers/db-1/monitoring-settings').get_json()['may_change'] is False
    assert viewer.put('/api/v1/servers/db-1/monitoring-settings', json={'recording': 'off'}).status_code == 403


def test_per_server_retention_removes_only_that_servers_old_samples(admin):
    from fleetwarden import metrics_store
    now = time.time()
    for name in ('db-1', 'db-2'):
        metrics_store.write(name, now - 10 * 86400, {'cpu_percent': 1})
        metrics_store.write(name, now - 60, {'cpu_percent': 2})
    removed = metrics_store.purge(now - 5 * 86400, server='db-1')
    assert removed == 1
    assert metrics_store.server_info('db-1')['samples'] == 1 and metrics_store.server_info('db-2')['samples'] == 2
    removed = metrics_store.purge(now - 5 * 86400, exclude=('db-2',))
    assert removed == 0 and metrics_store.server_info('db-2')['samples'] == 2


def test_removing_or_renaming_a_server_carries_its_settings(admin):
    from fleetwarden import metrics_collector
    admin.put('/api/v1/servers/db-1/monitoring-settings', json={'recording': 'off'})
    assert admin.patch('/api/v1/servers/db-1', json={'name': 'db-9'}).status_code == 200
    assert metrics_collector.overrides().get('db-9') == {'recording': 'off'} and 'db-1' not in metrics_collector.overrides()
    assert admin.delete('/api/v1/servers/db-9').status_code == 204
    assert 'db-9' not in metrics_collector.overrides()
