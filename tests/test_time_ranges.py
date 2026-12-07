"""Lists with history can be limited to a time range: a server's activity, the fleet's activity, alert history."""
import time


def test_activity_by_time_range(home):
    from fleetwarden.app import create_app
    from fleetwarden.audit_log import append_entry
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                  'settings': {'ssh_user': 'u'}}).status_code == 201
    now = time.time()
    append_entry({'user': 'admin', 'type': 'control', 'hosts': ['s'], 'status': 'success', 'action': 'restart', 'ts': now - 3 * 86400})
    append_entry({'user': 'admin', 'type': 'control', 'hosts': ['s'], 'status': 'success', 'action': 'reload', 'ts': now - 600})
    def kinds(url):
        return [e.get('action') for e in c.get(url).get_json()['entries'] if e.get('type') == 'control']
    assert kinds('/api/v1/servers/s/activity?limit=50') == ['reload', 'restart']
    assert kinds('/api/v1/servers/s/activity?limit=50&hours=24') == ['reload']
    assert kinds('/api/v1/servers/s/activity?limit=50&hours=168') == ['reload', 'restart']
    assert kinds(f'/api/v1/servers/s/activity?limit=50&since={now - 5 * 86400}&until={now - 86400}') == ['restart']
    assert kinds('/api/v1/activity?limit=50&hours=24') == ['reload']
    assert c.get('/api/v1/alerts?hours=24').status_code == 200
