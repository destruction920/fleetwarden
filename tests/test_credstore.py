import base64
import json
import os

import pytest

from fleetwarden import credstore
from fleetwarden.credstore import CredentialError, CredentialStore, StoreCorrupt


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.delenv('FLEETWARDEN_MASTER_KEY', raising=False)
    return CredentialStore(str(tmp_path / 'secrets'))


def _make(store, name='prod-ssh', **kw):
    return store.create(name, kw.get('kind', 'ssh_password'), kw.get('username', 'dbadmin'), kw.get('password', 'S3cret-pass!'), user='admin')


def test_a_secret_is_never_on_disk_in_the_clear(store):
    _make(store, password='plain-needle-12345')
    raw = open(store.data_path, 'rb').read()
    assert b'plain-needle-12345' not in raw and b'dbadmin' not in raw and b'prod-ssh' not in raw
    assert json.loads(raw)['v'] == 1


def test_create_list_find_reveal(store):
    c = _make(store)
    assert [x['name'] for x in store.list()] == ['prod-ssh']
    assert 'password' not in store.list()[0], 'listing must never include the secret'
    assert store.find('PROD-SSH')['id'] == c['id'], 'names are case-insensitive'
    assert store.reveal(c['id']) == {'username': 'dbadmin', 'password': 'S3cret-pass!'}
    assert store.reveal('missing') is None


def test_update_replaces_the_secret_and_keeps_the_rest(store):
    c = _make(store)
    before = store.find(c['id'])['secret_updated_at']
    store.update(c['id'], password='new-password-1')
    assert store.reveal(c['id'])['password'] == 'new-password-1' and store.reveal(c['id'])['username'] == 'dbadmin'
    assert store.find(c['id'])['secret_updated_at'] >= before
    store.update(c['id'], name='renamed')
    assert store.reveal(c['id'])['password'] == 'new-password-1', 'renaming must not touch the secret'


def test_delete(store):
    c = _make(store)
    assert store.delete(c['id']) is True and store.delete(c['id']) is False and store.list() == []


@pytest.mark.parametrize('kwargs,field', [
    ({'name': '-bad'}, 'name'), ({'name': ''}, 'name'), ({'username': 'a b'}, 'username'), ({'username': ''}, 'username'),
    ({'password': ''}, 'password'), ({'password': 'line\nbreak'}, 'password'), ({'password': 'x' * 2000}, 'password'),
    ({'kind': 'nope'}, 'kind'),
])
def test_validation_names_the_field(store, kwargs, field):
    with pytest.raises(CredentialError) as exc:
        _make(store, **kwargs)
    assert exc.value.field == field


def test_duplicate_names_are_refused(store):
    _make(store)
    with pytest.raises(CredentialError) as exc:
        _make(store, name='PROD-ssh')
    assert exc.value.field == 'name'


def test_privilege_passwords_have_no_username(store):
    c = store.create('root-pw', 'privilege_password', 'ignored', 'rootpass', user='a')
    assert c['username'] == '' and store.reveal(c['id']) == {'username': '', 'password': 'rootpass'}


def test_a_tampered_file_is_rejected(store):
    _make(store)
    env = json.load(open(store.data_path))
    ct = bytearray(base64.b64decode(env['ct']))
    ct[0] ^= 1
    env['ct'] = base64.b64encode(bytes(ct)).decode()
    json.dump(env, open(store.data_path, 'w'))
    with pytest.raises(StoreCorrupt):
        CredentialStore(store.dir).list()


def test_the_wrong_master_key_is_rejected(store):
    _make(store)
    other = CredentialStore(store.dir, key=credstore.new_master_key())
    with pytest.raises(StoreCorrupt):
        other.list()


def test_a_missing_key_file_never_silently_creates_a_new_key(store):
    _make(store)
    os.remove(store.key_path)
    with pytest.raises(StoreCorrupt):
        CredentialStore(store.dir).list()


def test_key_from_the_environment_wins_and_no_key_file_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv('FLEETWARDEN_MASTER_KEY', credstore.new_master_key())
    s = CredentialStore(str(tmp_path / 's'))
    _make(s)
    assert s.key_source() == 'environment' and not os.path.exists(s.key_path)
    assert CredentialStore(str(tmp_path / 's')).list()[0]['name'] == 'prod-ssh'


def test_rotating_the_master_key_keeps_every_secret(store):
    c = _make(store, password='keep-me-123')
    old = open(store.key_path).read()
    store.rotate_master_key()
    assert open(store.key_path).read() != old
    assert CredentialStore(store.dir).reveal(c['id'])['password'] == 'keep-me-123'


def test_bad_master_keys_are_refused(tmp_path):
    for bad in ('not base64!!', base64.b64encode(b'short').decode()):
        with pytest.raises(ValueError):
            CredentialStore(str(tmp_path), key=bad).list()


def test_every_write_uses_a_fresh_nonce(store):
    _make(store)
    first = json.load(open(store.data_path))['nonce']
    _make(store, name='second')
    assert json.load(open(store.data_path))['nonce'] != first
