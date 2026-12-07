"""
The password recovery key: shown once at setup (and on request in My account), it sets a new password without email
or an administrator, and is then replaced. Only its hash is kept.
"""
import json
import os

PW = 'Correct-horse-battery-9'
NEW = 'Harbor-violet-engine-58'


def client():
    from fleetwarden.app import create_app
    return create_app().test_client()


def setup():
    c = client()
    r = c.post('/api/setup', json={'username': 'owner', 'password': PW, 'org_name': 'Acme'})
    assert r.status_code == 200
    return c, r.get_json()['recovery_key']


def test_setup_gives_a_key_kept_only_as_a_hash(home):
    from fleetwarden import config
    _, key = setup()
    assert len(key) == 23 and key.count('-') == 3
    raw = open(os.path.join(config.runtime_dir(), 'users.json'), encoding='utf-8').read()
    assert key.replace('-', '') not in raw and key not in raw
    assert json.loads(raw)['owner']['recovery_key']['hash']


def test_forgot_password_with_the_key_no_email_needed(home):
    c, key = setup()
    anon = client()
    sloppy = key.lower().replace('-', ' ')                         # case and separators do not matter
    r = anon.post('/api/auth/recover', json={'login': 'owner', 'key': sloppy, 'password': NEW})
    assert r.status_code == 200, r.get_json()
    new_key = r.get_json()['recovery_key']
    assert new_key and new_key != key
    assert c.get('/api/account').status_code in (401, 403)         # the old session was signed out
    assert client().post('/login', json={'username': 'owner', 'password': NEW}).status_code == 200
    # used up: the old key no longer works, the new one does
    assert anon.post('/api/auth/recover', json={'login': 'owner', 'key': key, 'password': 'Quartz-meadow-signal-73'}).status_code == 401
    assert anon.post('/api/auth/recover', json={'login': 'owner', 'key': new_key, 'password': 'Quartz-meadow-signal-73'}).status_code == 200


def test_wrong_key_weak_password_and_strangers(home):
    from fleetwarden import users
    _, key = setup()
    anon = client()
    r = anon.post('/api/auth/recover', json={'login': 'owner', 'key': 'AAAAA-BBBBB-CCCCC-DDDDD', 'password': NEW})
    assert r.status_code == 401 and 'not right' in r.get_json()['error']
    assert anon.post('/api/auth/recover', json={'login': 'nobody', 'key': key, 'password': NEW}).status_code == 401
    for _ in range(8):                                              # wrong keys do not lock the owner out
        anon.post('/api/auth/recover', json={'login': 'owner', 'key': 'WRONG', 'password': NEW})
    assert client().post('/login', json={'username': 'owner', 'password': PW}).status_code == 200
    weak = anon.post('/api/auth/recover', json={'login': 'owner', 'key': key, 'password': 'short'})
    assert weak.status_code == 400 and weak.get_json()['field'] == 'password'
    assert users.password_matches('owner', PW)                      # nothing changed, the key still works
    assert anon.post('/api/auth/recover', json={'login': 'owner', 'key': key, 'password': NEW}).status_code == 200


def test_a_new_key_from_my_account(home):
    c, old = setup()
    assert c.get('/api/account').get_json()['recovery_key_at']
    assert c.post('/api/account/recovery-key', json={'password': 'wrong'}).status_code == 400
    new = c.post('/api/account/recovery-key', json={'password': PW}).get_json()['recovery_key']
    anon = client()
    assert anon.post('/api/auth/recover', json={'login': 'owner', 'key': old, 'password': NEW}).status_code == 401
    assert anon.post('/api/auth/recover', json={'login': 'owner', 'key': new, 'password': NEW}).status_code == 200


def test_set_password_on_the_server_like_grafana_cli(home, monkeypatch, capsys):
    import getpass
    from fleetwarden import users
    from fleetwarden.__main__ import main
    setup()
    answers = iter(['short', 'short', NEW, NEW])                  # a weak one first: refused, asked again
    monkeypatch.setattr(getpass, 'getpass', lambda prompt='': next(answers))
    assert main(['set-password', 'owner', '--home', home]) == 0
    assert users.password_matches('owner', NEW)
    assert 'Password set for owner' in capsys.readouterr().out
    assert main(['set-password', 'nobody', '--home', home]) == 2


def test_email_settings_from_the_configuration_file(home, monkeypatch):
    import smtplib
    from fleetwarden import notify
    c, _ = setup()
    for k, v in {'FLEETWARDEN_SMTP_HOST': 'smtp.example.test', 'FLEETWARDEN_SMTP_PORT': '2525', 'FLEETWARDEN_SMTP_SECURITY': 'none',
                 'FLEETWARDEN_SMTP_USER': 'portal@example.test', 'FLEETWARDEN_SMTP_PASSWORD': 'app-password'}.items():
        monkeypatch.setenv(k, v)
    s = c.get('/api/v1/alert-contacts').get_json()['smtp']
    assert s['source'] == 'config' and s['host'] == 'smtp.example.test' and s['port'] == 2525
    assert s['from_address'] == 'portal@example.test' and s['password_set'] and 'password' not in s
    r = c.put('/api/v1/alert-smtp', json={'host': 'other.example.test', 'from_address': 'x@example.test'})
    assert r.status_code == 422 and 'service.conf' in r.get_json()['error']
    seen = {}

    class Fake:
        def __init__(self, host, port, timeout):
            seen.update(host=host, port=port)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): seen.update(user=u, pw=p)
        def send_message(self, m): seen.update(to=m['To'], sender=m['From'])
    monkeypatch.setattr(smtplib, 'SMTP', Fake)
    notify.send_email('someone@example.test', 'Test', 'Hello')
    assert seen == {'host': 'smtp.example.test', 'port': 2525, 'user': 'portal@example.test', 'pw': 'app-password',
                    'to': 'someone@example.test', 'sender': 'portal@example.test'}
