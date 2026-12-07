"""Alerting as Grafana does it: contact points (secrets sealed, never shown), notification policies (matched in order,
continue, mute, default), grouping into one message, silences, a pending period, repeats until acknowledged, rules for
a server group, the manual's two-level recommended rules, and rules of earlier versions with their own webhook.
No real server is contacted: samples go into the portal's own metrics store; the receivers are local HTTP listeners."""
import http.server
import json
import threading
import time

import pytest


@pytest.fixture()
def admin(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code == 200
    for name, engine in (('pg-1', 'postgresql'), ('pg-2', 'postgresql'), ('my-1', 'mysql')):
        r = c.post('/api/v1/servers', json={'name': name, 'engine': engine, 'connection': 'ssh', 'address': '192.0.2.10', 'enabled': False})
        assert r.status_code == 201, r.get_json()
    return c


class _Receiver:
    def __init__(self):
        self.got = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                outer.got.append({'body': json.loads(self.rfile.read(int(self.headers['Content-Length']))), 'auth': self.headers.get('Authorization')})
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.srv = http.server.HTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}/hook'


@pytest.fixture()
def receivers():
    rs = [_Receiver(), _Receiver()]
    yield rs
    for r in rs:
        r.srv.shutdown()


def _contact(c, name, url, kind='webhook', **extra):
    r = c.post('/api/v1/alert-contacts', json={'name': name, 'type': kind, 'settings': {'url': url, **extra}})
    assert r.status_code == 201, r.get_json()
    return r.get_json()['contact']['id']


def _rule(c, **kw):
    body = {'name': 'High CPU', 'server': '*', 'metric': 'cpu_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 80,
            'window_minutes': 5, 'severity': 2, **kw}
    r = c.post('/api/v1/alert-rules', json=body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()['rule']


def test_contact_points_keep_their_secrets_sealed(admin, home):
    cid = _contact(admin, 'Ops Slack', 'https://hooks.slack.example/T000/B000/secret-token', kind='slack')
    listed = admin.get('/api/v1/alert-contacts').get_json()
    c = listed['contacts'][0]
    assert c['name'] == 'Ops Slack' and c['type_label'] == 'Slack' and c['secrets_set'] == ['url']
    assert 'secret-token' not in json.dumps(listed)
    from fleetwarden import config
    import os
    raw = open(os.path.join(config.runtime_dir(), 'alert_contacts.json'), encoding='utf-8').read()
    assert 'secret-token' not in raw and 'v1:' in raw
    # renaming without the URL keeps the stored URL
    assert admin.put(f'/api/v1/alert-contacts/{cid}', json={'name': 'Ops channel', 'type': 'slack', 'settings': {}}).status_code == 200
    from fleetwarden import notify
    assert notify.contact_with_secrets(notify.contacts()[0])['secrets']['url'].endswith('secret-token')
    # bad input is refused with the field named
    r = admin.post('/api/v1/alert-contacts', json={'name': 'Mail', 'type': 'email', 'settings': {'addresses': 'not-an-address'}})
    assert r.status_code == 422 and r.get_json()['field'] == 'addresses'
    r = admin.post('/api/v1/alert-contacts', json={'name': 'Hook', 'type': 'webhook', 'settings': {'url': 'ftp://x'}})
    assert r.status_code == 422
    # a contact point in use cannot be deleted
    assert admin.put('/api/v1/alert-policies', json={'default': {'contacts': [cid]}}).status_code == 200
    assert admin.delete(f'/api/v1/alert-contacts/{cid}').status_code == 409


def test_master_key_rotation_reseals_contact_secrets(admin):
    from fleetwarden import credstore, notify
    _contact(admin, 'Hook', 'https://example.invalid/hook?token=abc')
    before = notify.contacts()[0]['sealed']['url']
    credstore.get_store().rotate_master_key()
    after = notify.contacts()[0]['sealed']['url']
    assert before != after and notify.contact_with_secrets(notify.contacts()[0])['secrets']['url'] == 'https://example.invalid/hook?token=abc'


def test_policies_route_group_and_silence(admin, receivers):
    from fleetwarden import alerts, notify
    critical_rx, team_rx = receivers
    oncall = _contact(admin, 'On-call', critical_rx.url, authorization='Bearer s3cret')
    team = _contact(admin, 'DB team', team_rx.url)
    # MySQL to nobody (a muting policy first); critical alerts to on-call AND (continue) on to the team; the rest to the team
    r = admin.put('/api/v1/alert-policies', json={'default': {'contacts': [], 'repeat_hours': 0}, 'routes': [
        {'name': 'Quiet MySQL', 'match': {'engines': ['mysql']}, 'contacts': [], 'mute': True},
        {'name': 'Critical', 'match': {'severities': [0]}, 'contacts': [oncall], 'continue': True, 'repeat_hours': 0},
        {'name': 'Everything', 'match': {}, 'contacts': [team], 'repeat_hours': 0}]})
    assert r.status_code == 200, r.get_json()
    _rule(admin, name='DB down', metric='db_up', operator='<', threshold=1, severity=0)
    _rule(admin, name='Busy CPU', severity=2)
    alerts.evaluate('pg-1', 'postgresql', {'db_up': 0, 'cpu_percent': 99}, engine='postgresql')
    alerts.evaluate('pg-2', 'postgresql', {'db_up': 0, 'cpu_percent': 10}, engine='postgresql')
    alerts.evaluate('my-1', 'mysql', {'db_up': 0, 'cpu_percent': 99}, engine='mysql')
    notify.flush(force=True)
    oncall_msgs = [m['body'] for m in critical_rx.got]
    team_msgs = [m['body'] for m in team_rx.got]
    # one grouped message each; on-call has only the two critical ones, the team all three PostgreSQL alerts, MySQL none
    assert len(oncall_msgs) == 1 and len(team_msgs) == 1
    assert sorted((a['server'], a['rule_name']) for a in oncall_msgs[0]['alerts']) == [('pg-1', 'DB down'), ('pg-2', 'DB down')]
    assert sorted((a['server'], a['rule_name']) for a in team_msgs[0]['alerts']) == [('pg-1', 'Busy CPU'), ('pg-1', 'DB down'), ('pg-2', 'DB down')]
    assert critical_rx.got[0]['auth'] == 'Bearer s3cret' and oncall_msgs[0]['title'].startswith('[FIRING:2]')
    assert len(admin.get('/api/v1/alerts?state=fired').get_json()['alerts']) == 5          # all recorded, MySQL too
    # a silence for pg-2: its alert resolves and fires again without a message
    s = admin.post('/api/v1/alert-silences', json={'servers': ['pg-2'], 'ends': time.time() + 3600, 'comment': 'planned maintenance'})
    assert s.status_code == 201, s.get_json()
    alerts.evaluate('pg-2', 'postgresql', {'db_up': 1}, engine='postgresql')
    alerts.evaluate('pg-2', 'postgresql', {'db_up': 0}, engine='postgresql')
    notify.flush(force=True)
    assert len(critical_rx.got) == 1
    fired = [a for a in admin.get('/api/v1/alerts?state=fired&server=pg-2').get_json()['alerts']]
    assert fired and fired[0]['silenced'] is True
    assert admin.post('/api/v1/alert-silences', json={'servers': [], 'ends': time.time() + 60, 'comment': ''}).status_code == 422
    sid = s.get_json()['silence']['id']
    assert admin.delete(f'/api/v1/alert-silences/{sid}').status_code == 204
    assert [x['state'] for x in admin.get('/api/v1/alert-silences').get_json()['silences']] == ['expired']


def test_pending_period_repeat_and_acknowledge(admin, receivers):
    from fleetwarden import alerts, notify
    rx = receivers[0]
    cid = _contact(admin, 'Hook', rx.url)
    assert admin.put('/api/v1/alert-policies', json={'default': {'contacts': [cid], 'repeat_hours': 1}}).status_code == 200
    rule = _rule(admin, for_minutes=5)
    assert rule['condition'].endswith('for 5 min')
    t0 = time.time()
    assert alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=t0) == []
    pend = admin.get('/api/v1/alerts?state=fired').get_json()['pending']
    assert [p['server'] for p in pend] == ['pg-1'] and pend[0]['state'] == 'pending'
    assert admin.get('/api/v1/alert-rules?server=pg-1').get_json()['rules'][0]['pending'] == ['pg-1']
    assert alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=t0 + 120) == []          # not long enough yet
    assert [s for s, _ in alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=t0 + 301)] == ['fired']
    notify.flush(force=True)
    assert len(rx.got) == 1
    # still firing: sent again after the repeat interval (1 hour), not before
    alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=t0 + 1800)
    notify.flush(force=True)
    assert len(rx.got) == 1
    alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=time.time() + 3700)
    notify.flush(force=True)
    assert len(rx.got) == 2 and 'REPEAT FIRING' in rx.got[1]['body']['text']
    # acknowledged: no more repeats
    aid = admin.get('/api/v1/alerts?state=fired').get_json()['alerts'][0]['id']
    assert admin.post(f'/api/v1/alerts/{aid}/acknowledge').status_code == 200
    alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 95}, now=time.time() + 9000)
    notify.flush(force=True)
    assert len(rx.got) == 2
    # a short dip below the threshold during the pending period starts it again
    rule2 = _rule(admin, name='Other', for_minutes=2, server='pg-2')
    alerts.evaluate('pg-2', 'postgresql', {'cpu_percent': 95}, now=t0)
    alerts.evaluate('pg-2', 'postgresql', {'cpu_percent': 10}, now=t0 + 60)
    assert alerts.evaluate('pg-2', 'postgresql', {'cpu_percent': 95}, now=t0 + 130) == []
    assert rule2['id'] not in {p['rule_id'] for p in alerts.pending() if p['server'] != 'pg-2'}


def test_rules_for_a_group_sum_and_the_rule_contact_wins(admin, receivers):
    from fleetwarden import alerts, metrics_store, notify
    rx_default, rx_rule = receivers
    d = _contact(admin, 'Default', rx_default.url)
    own = _contact(admin, 'Own', rx_rule.url)
    assert admin.put('/api/v1/alert-policies', json={'default': {'contacts': [d]}}).status_code == 200
    g = admin.post('/api/v1/fleet/groups', json={'name': 'Prod', 'servers': ['pg-2']})
    assert g.status_code in (200, 201), g.get_json()
    gid = g.get_json()['group']['id']
    rule = _rule(admin, name='Deadlocks', metric='deadlocks', aggregation='sum', threshold=1, window_minutes=60, server=f'group:{gid}', contact=own)
    assert rule['scope_label'] == 'Group: Prod' and rule['contact_name'] == 'Own'
    now = time.time()
    for i in range(3):                                   # one deadlock in each of three samples: 3 in the hour
        metrics_store.write('pg-2', now - 600 + i * 60, {'deadlocks': 1})
        metrics_store.write('pg-1', now - 600 + i * 60, {'deadlocks': 1})
    assert alerts.evaluate('pg-1', 'postgresql', {}, now=now) == []                # not in the group
    assert [s for s, _ in alerts.evaluate('pg-2', 'postgresql', {}, now=now)] == ['fired']
    notify.flush(force=True)
    assert len(rx_rule.got) == 1 and rx_default.got == []
    assert admin.post(f'/api/v1/alert-rules/{rule["id"]}/test').get_json()['sent_to'] == ['Own']
    assert admin.post('/api/v1/alert-contacts/test', json={'id': d}).status_code == 200
    assert 'Test notification' in rx_default.got[-1]['body']['title']


def test_recommended_rules_follow_the_manual_and_cover_every_engine():
    from fleetwarden import alerts, metrics
    keys = {r['metric'] for r in alerts.RECOMMENDED}
    assert keys <= set(metrics.BY_KEY)
    for family in ('postgresql', 'mysql'):
        have = {m['key'] for m in metrics.catalog_for(family)}
        assert len(keys & have) >= 12, family
    two_level = [m for m in keys if sorted(r['severity'] for r in alerts.RECOMMENDED if r['metric'] == m) == [0, 2]]
    assert {'storage_percent', 'connections_percent', 'longest_transaction_seconds', 'idle_in_transaction_seconds', 'xid_wraparound_percent'} <= set(two_level)
    wrap = {r['severity']: r['threshold'] for r in alerts.RECOMMENDED if r['metric'] == 'xid_wraparound_percent'}
    assert round(wrap[2] / 100 * 2147483647 / 1e9, 1) == 1.0 and round(wrap[0] / 100 * 2147483647 / 1e9, 1) == 1.5


def test_a_rule_with_its_own_webhook_becomes_a_contact_point(admin, receivers):
    from fleetwarden import alerts, config, notify
    import os
    rx = receivers[0]
    path = os.path.join(config.runtime_dir(), 'alert_rules.json')
    os.makedirs(config.runtime_dir(), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump([{'id': 'old1', 'name': 'Old CPU', 'server': '*', 'metric': 'cpu_percent', 'aggregation': 'avg', 'operator': '>',
                    'threshold': 80, 'window_minutes': 5, 'severity': 2, 'enabled': True, 'webhook': rx.url}], f)
    r = alerts.rules()[0]
    assert 'webhook' not in r and r['contact']
    c = notify.contacts()[0]
    assert c['type'] == 'webhook' and c['name'] == 'Webhook of "Old CPU"'
    alerts.evaluate('pg-1', 'postgresql', {'cpu_percent': 99})
    notify.flush(force=True)
    assert rx.got and rx.got[0]['body']['alerts'][0]['rule_name'] == 'Old CPU'
