import json
import os

import pytest

from fleetwarden import config, credstore, ops


@pytest.fixture()
def client(home, monkeypatch):
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    return c


def _cred(client, name='prod-login', kind='ssh_password', username='dbadmin', password='N33dle-in-haystack'):
    return client.post('/api/v1/secrets', json={'engine': 'postgresql', 'name': name, 'kind': kind, 'username': username, 'password': password})


def test_secrets_are_write_only_and_encrypted_on_disk(client, home):
    r = _cred(client)
    assert r.status_code == 201
    body = client.get('/api/v1/secrets').get_data(as_text=True)
    assert 'N33dle-in-haystack' not in body and 'password' not in json.loads(body)['credentials'][0]
    assert b'N33dle-in-haystack' not in open(os.path.join(home, 'secrets', 'credentials.enc'), 'rb').read()
    enc = json.loads(body)['encryption']
    assert enc['algorithm'] == 'AES-256-GCM' and enc['key_source'] == 'key file' and len(enc['key_id']) == 12


def test_validation_errors_name_the_field(client):
    assert _cred(client, name='-x').get_json()['field'] == 'name'
    assert _cred(client, username='a b').get_json()['field'] == 'username'
    assert _cred(client, password='').get_json()['field'] == 'password'
    _cred(client)
    r = _cred(client)
    assert r.status_code == 422 and r.get_json()['field'] == 'name'


def test_a_server_uses_a_stored_ssh_login_without_the_secret_touching_the_inventory(client, home):
    _cred(client)
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'srv1', 'connection': 'ssh_password', 'address': '10.0.0.5',
                                            'settings': {'ssh_credential': 'prod-login'}})
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']
    assert s['connection'] == 'ssh_password' and s['settings']['ssh_credential'] == 'prod-login'
    text = open(config.inventory_path(), encoding='utf-8').read()
    assert 'N33dle-in-haystack' not in text and 'dbadmin' not in text and '"ssh_credential"' in text
    assert 'N33dle-in-haystack' not in json.dumps(s), 'the server view must never carry the secret'
    assert credstore.get_store().reveal(s['settings']['ssh_credential'])['username'] == 'dbadmin'


def test_ssh_password_method_requires_a_credential_and_the_right_kind(client):
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 's', 'connection': 'ssh_password'})
    assert r.status_code == 422 and r.get_json()['field'] == 'ssh_credential'
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 's', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'nope'}})
    assert r.status_code == 422 and 'No credential named' in r.get_json()['error']
    _cred(client, name='dblogin', kind='database_login')
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 's', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'dblogin'}})
    assert r.status_code == 422 and 'database login' in r.get_json()['error']


def _context(client, name):
    return ops.Context(client.get(f'/api/v1/servers/{name}').get_json()['server'])


def test_credentials_resolve_per_purpose_and_per_host(client):
    _cred(client, name='root', kind='privilege_password', username='', password='root-pass-1')
    _cred(client, name='svc', kind='privilege_password', username='', password='svc-pass-1')
    _cred(client, name='dbl', kind='database_login', username='report', password='dbpass-1')
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'a', 'settings': {'privilege_method': 'su', 'privilege_credential': 'root', 'service_credential': 'svc', 'db_credential': 'dbl'}})
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'b'})
    a, b = _context(client, 'a'), _context(client, 'b')
    assert a.root_password() == 'root-pass-1' and a.service_password() == 'svc-pass-1'
    assert ops._db_secret(a)[1].endswith('report')
    assert b.root_password() is None and b.service_password() is None, 'a server without stored credentials has none'
    assert ops._db_secret(b) == ('', '')


def test_fleet_defaults_apply_to_servers_without_their_own(client):
    _cred(client, name='root', kind='privilege_password', username='', password='fleet-root')
    assert client.put('/api/v1/fleet/settings', json={'settings': {'privilege_credential': 'root'}}).status_code == 200
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'x', 'settings': {'privilege_method': 'su'}})
    assert _context(client, 'x').root_password() == 'fleet-root'


def test_with_sudo_one_password_serves_both_purposes(client):
    _cred(client, name='sudo-pw', kind='privilege_password', username='', password='login-user-pass')
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'y', 'settings': {'privilege_method': 'sudo', 'service_credential': 'sudo-pw'}})
    ctx = _context(client, 'y')
    assert ctx.service_password() == 'login-user-pass' and ctx.root_password() == 'login-user-pass', 'sudo always asks for the password of the signed-in user'


def test_passwords_typed_on_the_server_page_are_saved_once_and_never_shown(client, home):
    r = client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'pw1', 'connection': 'ssh', 'address': '10.0.0.3',
                                            'settings': {'ssh_user': 'ops', 'privilege_method': 'su'}, 'passwords': {'account': 'Acct-pass-1', 'root': 'Root-pass-9'}})
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']
    assert s['settings']['service_credential'] == 'pw1 account password' and s['settings']['privilege_credential'] == 'pw1 root password'
    text = r.get_data(as_text=True) + open(config.inventory_path(), encoding='utf-8').read()
    assert 'Acct-pass-1' not in text and 'Root-pass-9' not in text
    ctx = _context(client, 'pw1')
    assert ctx.service_password() == 'Acct-pass-1' and ctx.root_password() == 'Root-pass-9'
    # only a password is sent (the "enter it once" prompt): every other setting stays
    r = client.patch('/api/v1/servers/pw1', json={'passwords': {'account': 'Acct-pass-2'}})
    s2 = r.get_json()['server']
    assert r.status_code == 200 and s2['settings'] == s['settings'] and s2['address'] == '10.0.0.3'
    assert _context(client, 'pw1').service_password() == 'Acct-pass-2' and _context(client, 'pw1').root_password() == 'Root-pass-9'
    assert len(client.get('/api/v1/secrets').get_json()['credentials']) == 2
    # saving the page without retyping keeps both
    client.patch('/api/v1/servers/pw1', json={'connection': 'ssh', 'settings': dict(s['settings']), 'passwords': {'account': '', 'root': ''}})
    assert _context(client, 'pw1').service_password() == 'Acct-pass-2'
    client.delete('/api/v1/servers/pw1')
    assert client.get('/api/v1/secrets').get_json()['credentials'] == []


def test_the_password_prompt_names_the_account_and_the_server(client):
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'q1', 'connection': 'ssh', 'address': '10.0.0.3', 'settings': {'privilege_method': 'su'}})
    r = client.get('/api/v1/servers/q1/databases')
    body = r.get_json()
    assert r.status_code == 423 and body['needs'] == 'service' and body['account'] == 'postgres' and body['server'] == 'q1'
    assert body['error'] == 'Enter the Linux password of the "postgres" account on this server.'


def test_the_linux_account_of_the_database_can_be_any_account(client):
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'e1', 'connection': 'ssh', 'address': '10.0.0.3',
                                        'settings': {'privilege_method': 'su', 'service_account': 'enterprisedb'}})
    s = client.get('/api/v1/servers/e1').get_json()['server']
    assert s['service_account'] == 'enterprisedb' and _context(client, 'e1').service_user == 'enterprisedb'
    assert client.get('/api/v1/servers/e1/databases').get_json()['account'] == 'enterprisedb'
    client.post('/api/v1/servers', json={'engine': 'mysql', 'name': 'e2', 'connection': 'ssh', 'address': '10.0.0.4'})
    usual = next(e for e in client.get('/api/v1/catalog').get_json()['engines'] if e['id'] == 'mysql')['os_user']
    assert usual and client.get('/api/v1/servers/e2').get_json()['server']['service_account'] == usual, 'the usual account of the engine when none is set'


def test_in_use_credentials_cannot_be_deleted(client):
    c = _cred(client).get_json()['credential']
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'srv1', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'prod-login'}})
    r = client.delete(f'/api/v1/secrets/{c["id"]}')
    assert r.status_code == 409 and 'srv1' in r.get_json()['error']
    client.delete('/api/v1/servers/srv1')
    assert client.delete(f'/api/v1/secrets/{c["id"]}').status_code == 204


def test_replacing_a_secret_is_audited_without_leaking_it(client):
    c = _cred(client).get_json()['credential']
    assert client.patch(f'/api/v1/secrets/{c["id"]}', json={'password': 'Brand-new-pass-77'}).status_code == 200
    log = client.get('/api/v1/activity?limit=10').get_data(as_text=True)
    assert 'credential_updated' in log and 'Brand-new-pass-77' not in log and 'N33dle' not in log


def test_readonly_users_cannot_touch_secrets(client):
    from fleetwarden import users
    users.create_user('viewer', 'Another-long-pass-7', 'readonly')
    c2 = client.application.test_client()
    c2.post('/login', json={'username': 'viewer', 'password': 'Another-long-pass-7'})
    body = {'name': 'x', 'kind': 'ssh_password', 'username': 'u', 'password': 'p'}
    assert c2.post('/api/v1/secrets', json=body).status_code == 403
    assert c2.get('/api/v1/secrets').status_code == 403          # even the names are only for people who manage servers


def test_rotating_the_key_keeps_credentials_working(client):
    _cred(client)
    before = client.get('/api/v1/secrets').get_json()['encryption']['key_id']
    assert client.post('/api/v1/secrets/rotate-key').status_code == 200
    after = client.get('/api/v1/secrets').get_json()
    assert after['encryption']['key_id'] != before
    assert credstore.get_store().reveal('prod-login')['password'] == 'N33dle-in-haystack'


def test_a_corrupt_store_is_reported_clearly_when_a_server_needs_it(client, home):
    _cred(client)
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'srv1', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'prod-login'}})
    with open(os.path.join(home, 'secrets', 'credentials.enc'), 'w') as f:
        f.write('{"v":1,"nonce":"AAAA","ct":"AAAA"}')
    with pytest.raises(credstore.StoreCorrupt, match="could not be decrypted"):
        credstore.get_store().reveal('prod-login')


# ------------------------------------------------ username and password typed with the server
def _login_server(client, **login):
    return client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'web1', 'connection': 'ssh_password', 'address': '10.0.0.9',
                                                'login': {'username': 'dbadmin', 'password': 'Typed-pass-1', **login}})


def test_a_server_can_be_created_with_a_username_and_password_typed_in(client, home):
    r = _login_server(client)
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']
    assert s['settings']['ssh_credential'] == 'web1 login' and 'Typed-pass-1' not in r.get_data(as_text=True)
    assert credstore.get_store().reveal('web1 login') == {'username': 'dbadmin', 'password': 'Typed-pass-1'}
    assert 'Typed-pass-1' not in open(config.inventory_path(), encoding='utf-8').read()


def test_a_bad_typed_login_names_the_field_and_leaves_nothing_behind(client):
    r = _login_server(client, password='')
    assert r.status_code == 422 and r.get_json()['field'] == 'login_password'
    r = _login_server(client, username='')
    assert r.status_code == 422 and r.get_json()['field'] == 'login_username'
    assert client.get('/api/v1/secrets').get_json()['credentials'] == []
    assert client.get('/api/v1/servers/web1').status_code == 404


def test_the_typed_login_is_changed_in_place_and_removed_with_the_server(client):
    _login_server(client)
    r = client.patch('/api/v1/servers/web1', json={'connection': 'ssh_password', 'login': {'username': 'ops', 'password': ''}})
    assert r.status_code == 200, r.get_json()
    assert credstore.get_store().reveal('web1 login') == {'username': 'ops', 'password': 'Typed-pass-1'}, 'an empty password keeps the old one'
    client.patch('/api/v1/servers/web1', json={'connection': 'ssh_password', 'login': {'username': 'ops', 'password': 'New-pass-2'}})
    assert credstore.get_store().reveal('web1 login')['password'] == 'New-pass-2'
    assert len(client.get('/api/v1/secrets').get_json()['credentials']) == 1
    assert client.delete('/api/v1/servers/web1').status_code == 204
    assert client.get('/api/v1/secrets').get_json()['credentials'] == []


def test_a_shared_saved_login_is_never_changed_or_deleted_by_one_server(client):
    _cred(client, name='team-login')
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'a', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'team-login'}})
    client.post('/api/v1/servers', json={'engine': 'postgresql', 'name': 'b', 'connection': 'ssh_password', 'settings': {'ssh_credential': 'team-login'}})
    client.patch('/api/v1/servers/a', json={'connection': 'ssh_password', 'login': {'username': 'solo', 'password': 'Solo-pass-1'}})
    assert credstore.get_store().reveal('team-login')['username'] == 'dbadmin'
    assert client.get('/api/v1/servers/a').get_json()['server']['settings']['ssh_credential'] == 'a login'
    client.delete('/api/v1/servers/b')
    assert credstore.get_store().find('team-login') is not None


# ---------------------------------------------------------------- key passphrase
def test_a_key_passphrase_is_stored_encrypted_kept_and_removed_with_the_server(client):
    body = {'engine': 'postgresql', 'name': 'k1', 'connection': 'ssh', 'address': '10.0.0.4',
            'settings': {'ssh_user': 'ops', 'ssh_key': 'C:/keys/k1.ppk'}, 'key_passphrase': 'Key-pass-9'}
    r = client.post('/api/v1/servers', json=body)
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']
    assert s['settings']['ssh_key_passphrase'] == 'k1 key passphrase' and 'Key-pass-9' not in r.get_data(as_text=True)
    assert credstore.get_store().reveal('k1 key passphrase')['password'] == 'Key-pass-9'
    assert 'Key-pass-9' not in open(config.inventory_path(), encoding='utf-8').read()
    r = client.patch('/api/v1/servers/k1', json={'connection': 'ssh', 'settings': {**s['settings']}})
    assert r.get_json()['server']['settings']['ssh_key_passphrase'] == 'k1 key passphrase', 'saving without retyping keeps it'
    client.patch('/api/v1/servers/k1', json={'connection': 'ssh', 'settings': {**s['settings']}, 'key_passphrase': 'Key-pass-10'})
    assert credstore.get_store().reveal('k1 key passphrase')['password'] == 'Key-pass-10'
    assert len(client.get('/api/v1/secrets').get_json()['credentials']) == 1
    from fleetwarden import ops
    from fleetwarden.transport import SshTransport
    seen = {}
    monkey = SshTransport.__init__

    def fake(self, *a, **k):
        seen.update(k)
        raise ops.OpError('stop here')
    SshTransport.__init__ = fake
    try:
        client.post('/api/v1/servers/k1/test-connection')
    except Exception:  # noqa: BLE001
        pass
    finally:
        SshTransport.__init__ = monkey
    assert seen.get('key_passphrase') == 'Key-pass-10' and seen.get('key_file') == 'C:/keys/k1.ppk'
    assert client.delete('/api/v1/servers/k1').status_code == 204
    assert client.get('/api/v1/secrets').get_json()['credentials'] == []


# ---------------------------------------------------------- check before saving
def test_the_check_before_saving_stores_nothing_and_explains_a_failure(client, home):
    body = {'engine': 'postgresql', 'name': 'draft', 'connection': 'ssh_password', 'address': '127.0.0.1', 'settings': {'ssh_port': '1', 'privilege_method': 'su'},
            'login': {'username': 'ops', 'password': 'Typed-login-1'}, 'passwords': {'account': 'Typed-acct-1', 'root': 'Typed-root-1'}}
    r = client.post('/api/v1/servers/probe', json=body)
    assert r.status_code == 200, r.get_json()
    p = r.get_json()['probe']
    assert p['reach']['ok'] is False and p['diagnosis'] and p['diagnosis']['code'] == 'ssh.refused'
    text = r.get_data(as_text=True)
    assert 'Typed-login-1' not in text and 'Typed-acct-1' not in text and 'Typed-root-1' not in text
    assert client.get('/api/v1/servers').get_json()['servers'] == [] and client.get('/api/v1/secrets').get_json()['credentials'] == []
    from fleetwarden import credstore
    assert credstore.get_store().find('__typed_login__') is None, 'temporary passwords end with the request'


def test_the_check_before_saving_needs_an_engine_and_valid_fields(client):
    assert client.post('/api/v1/servers/probe', json={'name': 'x', 'connection': 'ssh', 'address': 'h'}).get_json()['field'] == 'engine'
    r = client.post('/api/v1/servers/probe', json={'name': 'x', 'engine': 'postgresql', 'connection': 'ssh', 'address': 'bad host'})
    assert r.status_code == 422 and r.get_json()['field'] == 'address'
