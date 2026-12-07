"""Alerts: rules over a time window fire and resolve, are sent to a webhook, and only people allowed may change them.
No real server is contacted: samples are written to the portal's own metrics store and evaluated directly."""
import http.server
import json
import threading
import time

import pytest

PW = 'Long-enough-pass-42'


@pytest.fixture()
def admin(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code == 200
    for name in ('db-1', 'db-2'):
        r = c.post('/api/v1/servers', json={'name': name, 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10', 'enabled': False})
        assert r.status_code == 201, r.get_json()
    return c


@pytest.fixture()
def hook():
    """A local webhook receiver (127.0.0.1): what the portal sends."""
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_address[1]}/hook', got
    srv.shutdown()


def _wait_for(cond, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_a_rule_fires_over_its_window_resolves_and_reaches_the_webhook(admin, hook):
    from fleetwarden import alerts, metrics_store, notify
    url, got = hook
    r = admin.post('/api/v1/alert-rules', json={'name': 'High CPU', 'server': 'db-1', 'metric': 'cpu_percent', 'aggregation': 'avg',
                                                'operator': '>', 'threshold': 80, 'window_minutes': 5, 'severity': 2, 'webhook': url})
    assert r.status_code == 201, r.get_json()
    now = time.time()
    # the average over 5 minutes is what counts: one high sample among low ones does not fire
    for i, v in enumerate((20, 30, 95)):
        metrics_store.write('db-1', now - 200 + i * 60, {'cpu_percent': v})
    assert alerts.evaluate('db-1', 'postgresql', {'cpu_percent': 95}, now=now) == []
    for i, v in enumerate((90, 92, 97)):
        metrics_store.write('db-1', now + 60 + i * 60, {'cpu_percent': v})
    fired = alerts.evaluate('db-1', 'postgresql', {}, now=now + 200)
    assert [s for s, _ in fired] == ['fired']
    assert alerts.evaluate('db-1', 'postgresql', {}, now=now + 210) == []          # still firing: no second alert
    a = admin.get('/api/v1/alerts?state=fired').get_json()
    assert a['firing'] == 1 and a['alerts'][0]['rule_name'] == 'High CPU' and a['alerts'][0]['severity_label'] == 'Warning'
    notify.flush(force=True)          # (normally after the group wait of the policy)
    assert _wait_for(lambda: any(m['status'] == 'firing' for m in got))
    assert 'FIRING [Warning] db-1: High CPU' in got[0]['text'] and got[0]['alerts'][0]['state'] == 'fired'
    # the other server is not watched by this rule
    metrics_store.write('db-2', now + 200, {'cpu_percent': 99})
    assert alerts.evaluate('db-2', 'postgresql', {}, now=now + 210) == []
    # low again: resolved
    for i in range(6):
        metrics_store.write('db-1', now + 400 + i * 60, {'cpu_percent': 10})
    resolved = alerts.evaluate('db-1', 'postgresql', {}, now=now + 720)
    assert [s for s, _ in resolved] == ['resolved']
    assert admin.get('/api/v1/alerts?state=fired').get_json()['firing'] == 0
    notify.flush(force=True)
    assert _wait_for(lambda: any(m['status'] == 'resolved' for m in got))


def test_a_rule_for_every_server_and_the_current_sample_when_nothing_is_recorded(admin):
    from fleetwarden import alerts
    assert admin.post('/api/v1/alert-rules', json={'name': 'Database down', 'server': '*', 'metric': 'db_up', 'aggregation': 'max',
                                                   'operator': '<', 'threshold': 1, 'window_minutes': 5, 'severity': 0}).status_code == 201
    assert [s for s, _ in alerts.evaluate('db-2', 'postgresql', {'db_up': 0})] == ['fired']
    assert [s for s, _ in alerts.evaluate('db-2', 'postgresql', {'db_up': 1})] == ['resolved']
    # a metric the engine does not have is not checked (MySQL-only rule on PostgreSQL)
    assert admin.post('/api/v1/alert-rules', json={'name': 'Failed logins', 'server': '*', 'metric': 'failed_connections', 'operator': '>',
                                                   'threshold': 1, 'window_minutes': 5}).status_code == 201
    assert alerts.evaluate('db-1', 'postgresql', {'failed_connections': 50, 'db_up': 1}) == []


def test_bad_rules_are_refused(admin):
    for body, field in [({'name': '', 'metric': 'cpu_percent', 'threshold': 1}, 'name'), ({'name': 'x', 'metric': 'nope', 'threshold': 1}, 'metric'),
                        ({'name': 'x', 'metric': 'cpu_percent', 'threshold': 'lots'}, 'threshold'),
                        ({'name': 'x', 'metric': 'cpu_percent', 'threshold': 1, 'server': 'ghost'}, 'server'),
                        ({'name': 'x', 'metric': 'cpu_percent', 'threshold': 1, 'window_minutes': 7}, 'window_minutes'),
                        ({'name': 'x', 'metric': 'cpu_percent', 'threshold': 1, 'webhook': 'ftp://x'}, 'webhook')]:
        r = admin.post('/api/v1/alert-rules', json=body)
        assert r.status_code == 422 and r.get_json()['field'] == field, (body, r.get_json())


def test_who_may_change_rules_and_the_activity_log(admin):
    r = admin.post('/api/users', json={'temporary': False, 'username': 'viewer', 'password': PW, 'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]})
    assert r.status_code == 200
    viewer = admin.application.test_client()
    assert viewer.post('/login', json={'username': 'viewer', 'password': PW}).status_code == 200
    body = {'name': 'High memory', 'server': 'db-1', 'metric': 'memory_percent', 'operator': '>', 'threshold': 90, 'window_minutes': 15}
    assert viewer.post('/api/v1/alert-rules', json=body).status_code == 403
    rid = admin.post('/api/v1/alert-rules', json=body).get_json()['rule']['id']
    rules = viewer.get('/api/v1/alert-rules').get_json()['rules']                     # viewers see the rules, may not change them
    assert [x['name'] for x in rules] == ['High memory'] and rules[0]['may_manage'] is False
    assert viewer.put(f'/api/v1/alert-rules/{rid}', json={'threshold': 95}).status_code == 403
    assert viewer.delete(f'/api/v1/alert-rules/{rid}').status_code == 403
    r = admin.put(f'/api/v1/alert-rules/{rid}', json={'threshold': 95})
    assert r.status_code == 200 and r.get_json()['rule']['threshold'] == 95
    assert admin.delete(f'/api/v1/alert-rules/{rid}').status_code == 204
    log = admin.get('/api/v1/activity').get_json()
    entries = log.get('entries', log.get('activity', []))
    types = [e['type'] for e in entries]
    assert {'alert_rule_created', 'alert_rule_changed', 'alert_rule_deleted'} <= set(types)
    changed = next(e for e in entries if e['type'] == 'alert_rule_changed')
    assert changed['diff'] == [{'field': 'threshold', 'old': '90.0', 'new': '95.0'}]


def test_removing_a_server_ends_its_alerts_and_rules(admin):
    from fleetwarden import alerts
    admin.post('/api/v1/alert-rules', json={'name': 'Down', 'server': 'db-2', 'metric': 'db_up', 'operator': '<', 'threshold': 1, 'window_minutes': 5})
    alerts.evaluate('db-2', 'postgresql', {'db_up': 0})
    assert admin.delete('/api/v1/servers/db-2').status_code == 204
    assert not [r for r in alerts.rules() if r['server'] == 'db-2']
    assert not alerts.listing(None, 'fired')
