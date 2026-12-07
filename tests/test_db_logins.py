"""The database user and password typed in the server form are saved encrypted for that server only."""
import pytest


@pytest.fixture()
def client(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'})
    return c


def body(**extra):
    return {'name': 'db1', 'engine': 'postgresql', 'connection': 'ssh', 'address': '192.0.2.10', 'enabled': False,
            'settings': {'ssh_user': 'nobody'}, **extra}


def test_typed_logins_are_saved_for_the_server(client):
    from fleetwarden import credstore
    r = client.post('/api/v1/servers', json=body(db_logins={'admin': {'username': 'postgres', 'password': 'Admin-pass-1'},
                                                            'reader': {'username': 'portal_reader', 'password': 'Reader-pass-1'}}))
    assert r.status_code == 201, r.get_json()
    s = r.get_json()['server']['settings']
    assert s['db_credential'] == 'db1 database login' and s['reader_credential'] == 'db1 SQL reader login'
    assert credstore.get_store().reveal('db1 database login') == {**credstore.get_store().reveal('db1 database login'), 'username': 'postgres', 'password': 'Admin-pass-1'}
    assert 'Admin-pass-1' not in r.get_data(as_text=True)


def test_without_a_password_the_saved_one_is_kept_and_the_user_can_change(client):
    from fleetwarden import credstore
    client.post('/api/v1/servers', json=body(db_logins={'admin': {'username': 'postgres', 'password': 'Admin-pass-1'}}))
    r = client.patch('/api/v1/servers/db1', json={'db_logins': {'admin': {'username': 'dba'}}})
    assert r.status_code == 200, r.get_json()
    c = credstore.get_store().reveal('db1 database login')
    assert c['username'] == 'dba' and c['password'] == 'Admin-pass-1'
    assert r.get_json()['server']['settings']['ssh_user'] == 'nobody'              # nothing else changed


def test_a_new_login_needs_a_password_and_nothing_is_left_behind(client):
    from fleetwarden import credstore
    r = client.post('/api/v1/servers', json=body(db_logins={'admin': {'username': 'postgres', 'password': 'Admin-pass-1'},
                                                            'reader': {'username': 'reader'}}))
    assert r.status_code == 422 and r.get_json()['field'] == 'reader_password'
    assert credstore.get_store().find('db1 database login') is None                 # the first one was undone too


def test_deleting_the_server_removes_its_logins(client):
    from fleetwarden import credstore
    client.post('/api/v1/servers', json=body(db_logins={'admin': {'username': 'postgres', 'password': 'Admin-pass-1'}}))
    assert client.delete('/api/v1/servers/db1').status_code == 204
    assert credstore.get_store().find('db1 database login') is None
