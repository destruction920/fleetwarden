"""Monitoring time windows as in a cloud portal: preset ranges from 30 minutes to 30 days, a custom start and end, and
a time granularity (seconds per point) that is checked against the range."""
import time


def _portal(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                                           'settings': {'ssh_user': 'u'}}).status_code == 201
    return c


def test_metric_ranges_and_granularity(home):
    from fleetwarden import metrics_store
    c = _portal(home)
    now = int(time.time())
    for i in range(120):                                   # two hours of one sample a minute
        metrics_store.write('s', now - 7200 + i * 60, {'cpu_percent': float(i)})
    for r in ('30m', '4h', '48h', '3d'):
        assert c.get(f'/api/v1/servers/s/metrics?range={r}&metrics=cpu_percent').status_code == 200, r
    d = c.get(f'/api/v1/servers/s/metrics?since={now - 7200}&until={now}&metrics=cpu_percent&step=900').get_json()
    assert d['range']['step'] == 900 and 7 <= len(d['series']['cpu_percent']) <= 9, d['range']        # 15-minute points
    d = c.get(f'/api/v1/servers/s/metrics?since={now - 7200}&until={now}&metrics=cpu_percent&step=60').get_json()
    assert d['range']['step'] == 60 and len(d['series']['cpu_percent']) >= 110
    assert c.get(f'/api/v1/servers/s/metrics?since={now - 30 * 86400}&until={now}&step=60').status_code == 422     # too many points
    assert c.get(f'/api/v1/servers/s/metrics?since={now - 3600}&until={now}&step=30').status_code == 422           # finer than a minute
    assert c.get(f'/api/v1/servers/s/metrics?since={now - 3600}&until={now}&step=auto').status_code == 200


def test_db_load_granularity(home):
    from fleetwarden import dbload
    c = _portal(home)
    m = int(time.time()) // 60 * 60 - 3600
    dbload.write('s', {m + i * 60: 60 for i in range(60)}, {(m + i * 60, 'CPU', 'q', 'u', 'h', 'd'): 60 for i in range(60)}, {'q': 'SELECT ?'}, vcpus=2)
    d = c.get(f'/api/v1/servers/s/db-load?since={m}&until={m + 3600}&step=300').get_json()
    assert d['load']['step'] == 300 and len(d['load']['buckets']) in (12, 13)
    d = c.get(f'/api/v1/servers/s/db-load?since={m}&until={m + 3600}&step=60').get_json()
    assert d['load']['step'] == 60 and d['load']['avg_aas'] == 1.0
    assert c.get(f'/api/v1/servers/s/db-load?since={m - 30 * 86400}&until={m}&step=60').status_code == 422
