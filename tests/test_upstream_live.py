"""
Check for updates on real servers (disposable containers of test_distros.py, which reach the internet): each engine's
official download site is asked from the server, stable versions only, and a version the server's package sources
do not offer yet is shown as needing its source set up first. Read-only.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1     Subset: FLEETWARDEN_UPSTREAM_BEDS=<bed>,<bed>
"""
import os

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
WANT = ['rocky8-postgresql-pgdg', 'debian12-postgresql-pgdg', 'alma9-mysql-oracle', 'debian12-mariadb']
WANT = [x for x in os.environ.get('FLEETWARDEN_UPSTREAM_BEDS', '').split(',') if x] or WANT
PICK = [b for b in BEDS if b[0] in WANT]


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_check_for_updates(bed, key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    try:
        if bed_id.startswith('rocky8-postgresql'):     # the server's sources stop at 17: 18 must come from the official site
            dk('exec', name, 'sh', '-c', "sed -i '/^\\[pgdg18\\]/,/^$/d' /etc/yum.repos.d/pgdg-redhat-all.repo; dnf -q makecache >/dev/null 2>&1")
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        before = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert before['published'] is None and before['majors_new'] == []          # nothing is fetched until asked
        r = c.post('/api/v1/servers/s/upgrades/check')
        assert r.status_code == 200, r.get_json()
        d = r.get_json()
        chk, u = d['check'], d['upgrades']
        assert not chk['error'] and chk['source'], chk
        running = str(u['running'])
        if engine == 'postgresql':
            assert all(int(v) > int(running.split('.')[0]) for v in chk['versions']), (running, chk)
            if bed_id.startswith('rocky8-postgresql'):
                assert 18 in chk['versions'] and 18 not in u['majors_available'] and 18 in u['majors_new'], (chk, u['majors_available'], u['majors_new'])
            else:      # apt PGDG carries every version: one newer than the server's lists only needs the lists refreshed
                for v in u['majors_new']:
                    p = c.post('/api/v1/servers/s/upgrades/repo-plan', json={'target': v}).get_json()['plan']
                    assert p['possible'] and p['action'] == 'refresh', p
        else:
            assert all(isinstance(v, str) and v.count('.') == 1 for v in chk['versions']), chk
        assert 'beta' not in str(chk['versions']).lower() and 'rc' not in str(chk['versions']).lower()
        # kept: read again without asking the site
        again = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert again['published']['versions'] == chk['versions']
        log = c.get('/api/v1/activity').get_json()['entries']
        assert any(e['type'] == 'updates_checked' for e in log)
        # many servers at once (the Servers page): a background check, then the list shows what each can get
        import time
        r = c.post('/api/v1/upgrades/check', json={})
        assert r.status_code == 202, r.get_json()
        op_id = r.get_json()['operation']['id']
        for _ in range(240):
            op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
            if op['status'] != 'running':
                break
            time.sleep(0.5)
        assert op['status'] == 'success' and any(line.startswith('s: ') for line in op['output']), op['output']
        upd = c.get('/api/v1/servers').get_json()['servers'][0]['updates']
        assert upd and upd['checked_at'] and not upd['error'], upd
        newest = sorted({str(v) for v in u['majors_available'] + u['majors_new']}, key=lambda v: [int(x) for x in v.split('.')])
        assert upd['major'] == (newest[-1] if newest else None), (upd, newest)
    finally:
        dk('rm', '-f', name)
