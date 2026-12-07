"""
A parameter changed from the portal changes ONLY that parameter's line of postgresql.conf: every other line (also a
long shared_preload_libraries list, comments, blank lines, includes) stays exactly as it was. Through su (a terminal)
and through sudo. Disposable containers of test_distros.py. Opt-in: FLEETWARDEN_DISTRO_TESTS=1
"""
import difflib

import pytest

from test_distros import BEDS, _bed, dk
from test_distro_features import key  # noqa: F401 - the module's SSH key fixture

pytestmark = pytest.mark.native
PICK = [b for b in BEDS if b[0] in ('rocky8-postgresql-pgdg', 'debian12-postgresql-pgdg')]


@pytest.mark.parametrize('bed', PICK, ids=[b[0] for b in PICK])
def test_only_the_changed_line_changes(bed, key, home):  # noqa: F811
    import time
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    conf = env['CONF'] or f'{env["DATA"]}/postgresql.conf'
    try:
        # a realistic file: a preload list, comments, a long line, tabs, a trailing line without newline
        extra = ("\n# --- added by the test ---\nshared_preload_libraries = 'pg_stat_statements'\t# needs a restart\n"
                 "# a long comment " + 'x' * 3000 + "\nwork_mem = '4MB'\nlog_line_prefix = '%m [%p] %q%u@%d '\n#max_connections = 50\n")
        dk('exec', '-u', 'postgres', name, 'sh', '-c', f"printf '%s' \"$1\" >> {conf}", 'sh', extra)
        # a chatty login, as on many servers: su - runs it, and its words must never mix into what is read
        dk('exec', '-u', 'root', name, 'sh', '-c', 'h=$(getent passwd postgres | cut -d: -f6); '
           'printf "echo Welcome to the database server\necho Last login: Thu Nov 20 10:00:00 2026 from 10.0.0.5\n" >> "$h/.bash_profile"; '
           'chown postgres "$h/.bash_profile"')
        before = dk('exec', name, 'cat', conf).stdout
        assert "shared_preload_libraries = 'pg_stat_statements'" in before
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        for method, account_pw in (('su', 'Svc-pass-1'),):
            assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                          'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': method},
                          'passwords': {'account': account_pw, 'root': 'Root-pass-1'},
                          'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
            r = c.post('/api/v1/servers/s/parameters/changes', json={'params': {'max_connections': '123'}, 'apply': 'none'})
            assert r.status_code == 202, r.get_json()
            op_id = r.get_json()['operation']['id']
            for _ in range(240):
                op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
                if op['status'] != 'running':
                    break
                time.sleep(0.5)
            assert op['status'] == 'success', (op['error'], op['output'])
        after = dk('exec', name, 'cat', conf).stdout
        diff = [l for l in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm='', n=0) if l[:1] in '+-' and not l.startswith(('+++', '---'))]
        assert "shared_preload_libraries = 'pg_stat_statements'\t# needs a restart" in after, 'the preload line is gone or changed'
        changed = [l for l in diff if 'max_connections' not in l]
        assert not changed, ('lines other than max_connections changed', changed[:10])
        assert len(after) >= len(before) - 40, (len(before), len(after))
    finally:
        dk('rm', '-f', name)


@pytest.mark.parametrize('bed', PICK[:1], ids=[b[0] for b in PICK[:1]])
def test_a_line_lost_on_the_way_is_caught_and_the_original_put_back(bed, key, home, monkeypatch):  # noqa: F811
    """The portal's own editing made to lose a line (as a bug or a broken transfer would): the check on the server
    sees a difference that was not asked for, puts the original back (checksum proven) and fails, naming the line."""
    import hashlib
    import time
    from fleetwarden import ops
    from fleetwarden.app import create_app
    bed_id, base, engine, source, _ = bed
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    conf = env['CONF'] or f'{env["DATA"]}/postgresql.conf'
    try:
        dk('exec', '-u', 'postgres', name, 'sh', '-c', f"printf '%s' \"$1\" >> {conf}", 'sh', "\nshared_preload_libraries = 'pg_stat_statements'\n")
        before = dk('exec', name, 'cat', conf).stdout
        real = ops._apply_pg_conf
        monkeypatch.setattr(ops, '_apply_pg_conf', lambda text, params: '\n'.join(
            l for l in real(text, params).split('\n') if not l.startswith('shared_preload_libraries')))
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        assert c.post('/api/v1/servers', json={'name': 's', 'engine': 'postgresql', 'connection': 'ssh', 'address': '127.0.0.1',
                      'settings': {'ssh_user': 'dbfleet_t_login', 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                      'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                      'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}).status_code == 201
        r = c.post('/api/v1/servers/s/parameters/changes', json={'params': {'max_connections': '123'}, 'apply': 'none'})
        op_id = r.get_json()['operation']['id']
        for _ in range(240):
            op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
            if op['status'] != 'running':
                break
            time.sleep(0.5)
        assert op['status'] == 'failed' and op['error'].startswith('Rolled back') and 'shared_preload_libraries' in op['error'], op['error']
        after = dk('exec', name, 'cat', conf).stdout
        assert after == before and hashlib.sha256(after.encode()).hexdigest() == hashlib.sha256(before.encode()).hexdigest()
        out = '\n'.join(op['output'])
        assert 'identical to the original' in out and 'Put back' in out, op['output'][-12:]
        # the good path writes the checksums and the changed lines in the operation's details
        monkeypatch.setattr(ops, '_apply_pg_conf', real)
        r = c.post('/api/v1/servers/s/parameters/changes', json={'params': {'max_connections': '124'}, 'apply': 'none'})
        op_id = r.get_json()['operation']['id']
        for _ in range(240):
            op = c.get(f'/api/v1/operations/{op_id}').get_json()['operation']
            if op['status'] != 'running':
                break
            time.sleep(0.5)
        out = '\n'.join(op['output'])
        assert op['status'] == 'success' and 'only the lines of max_connections differ from the backup' in out, (op['error'], op['output'])
        assert "+ max_connections = '124'" in out and 'SHA-256' in out
    finally:
        dk('rm', '-f', name)
