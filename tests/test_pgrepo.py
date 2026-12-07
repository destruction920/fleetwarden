"""
"Make PostgreSQL N available" on real servers (disposable containers of test_distros.py): a switched-off PGDG section is
switched on, a missing one is added as one new file, a version PGDG does not publish is rolled back, a Debian PGDG
server only refreshes its lists, a server without PGDG is told why. Undo puts everything back. Nothing is installed
and the database keeps running throughout.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import time

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native


def _portal(port, keypath):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                  'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': keypath, 'privilege_method': 'su'},
                  'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                  'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
    return c


def _wait(c, r):
    assert r.status_code == 202, r.get_json()
    op_id = r.get_json()['operation']['id']
    end = time.time() + 600
    while time.time() < end:
        o = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        if o['status'] != 'running':
            return o
        time.sleep(0.5)
    raise AssertionError('operation did not finish')


def test_rhel_pgdg_switched_off_missing_and_unknown(key, home):  # noqa: F811
    bed = next(b for b in BEDS if b[0] == 'rocky8-postgresql-pgdg')
    port = 22400 + [b[0] for b in BEDS].index(bed[0])
    name, env = _bed(*bed[:4], port, key[1])
    repo = '/etc/yum.repos.d/pgdg-redhat-all.repo'
    rpms = lambda: dk('exec', name, 'rpm', '-qa').stdout  # noqa: E731
    pg_up = lambda: dk('exec', name, 'pgrep', '-x', 'postgres').returncode == 0  # noqa: E731
    offered = lambda v: f'postgresql{v}-server' in dk('exec', name, 'sh', '-c', f'dnf -q --cacheonly list --showduplicates postgresql{v}-server 2>/dev/null').stdout  # noqa: E731
    try:
        c = _portal(port, key[0])
        before_rpms = rpms()
        # 1. pgdg18 switched off: switched on, offered, undone
        dk('exec', name, 'sh', '-c', f"sed -i '/^\\[pgdg18\\]/,/^\\[/ s/^enabled=1/enabled=0/' {repo}; dnf -q makecache >/dev/null 2>&1")
        original = dk('exec', name, 'cat', repo).stdout
        p = c.post('/api/v1/servers/s/upgrades/repo-plan', json={'target': 18}).get_json()['plan']
        assert p['possible'] and p['action'] == 'enable' and 'enabled=0 -> enabled=1' in p['change'], p
        assert dk('exec', name, 'cat', repo).stdout == original                     # the check changed nothing
        op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo', json={'target': 18}))
        assert op['status'] == 'success', op['output'][-10:]
        assert offered(18) and pg_up() and rpms() == before_rpms
        assert c.post('/api/v1/servers/s/upgrades/repo-plan', json={'target': 18}).get_json()['last_change']['action'] == 'enable'
        op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo-undo'))
        assert op['status'] == 'success', op['output'][-10:]
        assert dk('exec', name, 'cat', repo).stdout == original and not offered(18)
        # 2. pgdg18 not defined at all: one new file, a copy of pgdg17 with 17 -> 18
        dk('exec', name, 'sh', '-c', f"sed -i '/^\\[pgdg18\\]/,/^$/d' {repo}; dnf -q makecache >/dev/null 2>&1")
        trimmed = dk('exec', name, 'cat', repo).stdout
        assert '[pgdg18]' not in trimmed
        p = c.post('/api/v1/servers/s/upgrades/repo-plan', json={'target': 18}).get_json()['plan']
        assert p['action'] == 'add' and p['file'] == '/etc/yum.repos.d/fleetwarden-pgdg18.repo' and '[pgdg18]' in p['change'] and '/18/' in p['change'], p
        op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo', json={'target': 18}))
        assert op['status'] == 'success', op['output'][-10:]
        assert offered(18) and dk('exec', name, 'cat', repo).stdout == trimmed and pg_up() and rpms() == before_rpms
        u = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert 18 in u['majors_available'], {k: u.get(k) for k in ('majors_available', 'notes', 'repos', 'pg_repos', 'running', 'candidate')}
        op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo-undo'))
        assert op['status'] == 'success' and dk('exec', name, 'test', '-e', '/etc/yum.repos.d/fleetwarden-pgdg18.repo').returncode != 0
        assert not offered(18)
        # 3. a version PGDG does not publish: rolled back, nothing left behind
        op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo', json={'target': 99}))
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), op['error']
        assert dk('exec', name, 'test', '-e', '/etc/yum.repos.d/fleetwarden-pgdg99.repo').returncode != 0
        assert c.post('/api/v1/servers/s/upgrades/repo-undo').status_code == 404       # nothing of the portal's to undo
        log = c.get('/api/v1/activity').get_json()
        types = [e['type'] for e in log.get('entries', log.get('activity', []))]
        assert types.count('repository_changed') >= 3 and types.count('repository_restored') == 2
    finally:
        dk('rm', '-f', name)


@pytest.mark.parametrize('bed_id,possible', [('debian12-postgresql-pgdg', True), ('ubuntu2404-postgresql', False)])
def test_apt_servers(bed_id, possible, key, home):  # noqa: F811
    bed = next(b for b in BEDS if b[0] == bed_id)
    port = 22400 + [b[0] for b in BEDS].index(bed[0])
    name, env = _bed(*bed[:4], port, key[1])
    try:
        c = _portal(port, key[0])
        p = c.post('/api/v1/servers/s/upgrades/repo-plan', json={'target': 17}).get_json()['plan']
        assert p['possible'] is possible, p
        if possible:
            assert p['action'] == 'refresh'
            op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo', json={'target': 17}))
            assert op['status'] == 'success', op['output'][-10:]
        else:
            assert 'only the operating system' in p['reason'], p
            op = _wait(c, c.post('/api/v1/servers/s/upgrades/repo', json={'target': 17}))
            assert op['status'] == 'failed' and 'operating system' in op['error'], op['error']
    finally:
        dk('rm', '-f', name)
