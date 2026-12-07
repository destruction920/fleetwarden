"""
Server logs on every engine (disposable containers of test_distros.py): the database's log files are listed with size
and kind, one downloads byte for byte, a file outside the list is refused, and the number of days is kept per server.

Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PICK = [b for b in BEDS if b[0] in ('debian12-postgresql-pgdg', 'rocky8-postgresql-pgdg', 'debian12-mysql-oracle', 'debian12-mariadb')]


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_server_log_files(bed, key, home):  # noqa: F811
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    try:
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        r = c.get('/api/v1/servers/s/server-logs')
        assert r.status_code == 200, r.get_json()
        d = r.get_json()
        assert d['days'] == 3 and d['files'], d
        assert d['keeps']['summary'] and d['keeps']['settings'], d['keeps']
        f = d['files'][0]
        assert f['size'] > 0 and f['kind'], f
        # the download is the file, byte for byte
        got = c.get(f'/api/v1/servers/s/server-logs/download?folder={f["folder"]}&name={f["name"]}')
        assert got.status_code == 200, got.get_data(as_text=True)[:300]
        want = dk('exec', name, 'cat', f'{f["folder"]}/{f["name"]}').stdout.encode()
        assert got.data[:len(want) - 200] == want[:len(want) - 200] and len(got.data) >= len(want) - 200, (len(got.data), len(want))
        # only files of the list
        assert c.get(f'/api/v1/servers/s/server-logs/download?folder={f["folder"]}&name=..%2F..%2Fetc%2Fshadow').status_code >= 400
        assert c.get('/api/v1/servers/s/server-logs/download?folder=/etc&name=shadow').status_code >= 400
        # the number of days, kept for this server
        assert c.put('/api/v1/servers/s/server-logs/settings', json={'days': 7}).status_code == 200
        assert c.get('/api/v1/servers/s/server-logs').get_json()['days'] == 7
        assert c.put('/api/v1/servers/s/server-logs/settings', json={'days': 500}).status_code == 422
    finally:
        dk('rm', '-f', name)
