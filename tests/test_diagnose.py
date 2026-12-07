"""Diagnose and solve problems, from the portal's own records (no server contacted: the entry is excluded)."""


def test_findings_from_records(home):
    from fleetwarden import alerts
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code == 200
    assert c.post('/api/v1/servers', json={'name': 'db-1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10',
                                           'enabled': False}).status_code == 201
    c.post('/api/v1/alert-rules', json={'name': 'Down', 'server': 'db-1', 'metric': 'db_up', 'operator': '<', 'threshold': 1, 'window_minutes': 5, 'severity': 0})
    alerts.evaluate('db-1', 'postgresql', {'db_up': 0})
    r = c.post('/api/v1/servers/db-1/diagnose')
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    titles = {f['title']: f for f in d['findings']}
    assert titles['1 alert firing']['status'] == 'bad' and titles['1 alert firing']['link'] == 'alerts'
    assert any(f['area'] == 'Backups' for f in d['findings'])
    assert [f['status'] for f in d['findings']] == sorted((f['status'] for f in d['findings']), key=lambda s: ['bad', 'warn', 'info', 'ok'].index(s))
    assert d['counts']['bad'] >= 1
    log = c.get('/api/v1/activity').get_json()
    assert any(e['type'] == 'diagnose' for e in log.get('entries', log.get('activity', [])))
