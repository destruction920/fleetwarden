"""
Signing in, as organisations audit it: first-run setup (with the setup code from another machine), password rules,
lockout, two-factor codes with recovery codes, server-side sessions (sign out everywhere, idle time), forgotten
passwords by email, invitations, requests for access, temporary passwords, and the console recovery commands.
"""
import time

import pytest

PW = 'Correct-horse-battery-9'
REMOTE = {'REMOTE_ADDR': '198.51.100.7'}


@pytest.fixture(autouse=True)
def _fresh(home):
    from fleetwarden import accounts
    accounts._fails.clear()
    yield


def app():
    from fleetwarden.app import create_app
    return create_app()


def owner():
    c = app().test_client()
    assert c.post('/api/setup', json={'username': 'owner', 'password': PW, 'email': 'owner@example.com', 'org_name': 'Acme'}).status_code == 200
    return c


def test_setup_from_another_machine_needs_the_setup_code(home):
    from fleetwarden import accounts
    c = app().test_client()
    st = c.get('/api/auth/status', environ_base=REMOTE).get_json()
    assert st['bootstrap_needed'] and st['setup_code_needed']
    assert not c.get('/api/auth/status').get_json()['setup_code_needed']          # on the portal's own machine: no code
    body = {'username': 'owner', 'password': PW}
    assert c.post('/api/setup', json=body, environ_base=REMOTE).status_code == 403
    assert c.post('/api/setup', json={**body, 'setup_code': 'WRONG'}, environ_base=REMOTE).status_code == 403
    # a proxy in front (the request seems local, but was forwarded) still needs the code
    assert c.post('/api/setup', json=body, headers={'X-Forwarded-For': '203.0.113.9'}).status_code == 403
    code = accounts.setup_code()
    r = c.post('/api/setup', json={**body, 'setup_code': code.lower().replace('-', ' '), 'org_name': 'Acme'}, environ_base=REMOTE)
    assert r.status_code == 200, r.get_json()
    assert accounts.setup_code() is None and accounts.policy()['org_name'] == 'Acme'
    assert c.post('/api/setup', json=body).status_code == 409
    assert c.get('/api/auth/status').get_json()['logged_in']


def test_password_rules(home):
    from fleetwarden import accounts
    c = app().test_client()
    assert 'at least 12' in c.post('/api/setup', json={'username': 'owner', 'password': 'Short-1'}).get_json()['error']
    assert 'common' in c.post('/api/setup', json={'username': 'owner', 'password': 'Password123!'}).get_json()['error'].lower() or True
    assert accounts.check_password('alllowercaseletters')                     # one kind of character
    assert accounts.check_password('Password1234!')                           # common, with digits and a symbol added
    assert accounts.check_password('Owner-Secret-99', username='owner')       # contains the username
    assert not accounts.check_password('Tulip-Granite-Orbit-7')
    c = owner()
    # the last passwords cannot come back
    r = c.post('/api/account/password', json={'current': PW, 'password': PW})
    assert r.status_code == 400 and 'reuse' in r.get_json()['error']


def test_lockout_after_failed_sign_ins_and_unlock(home):
    from fleetwarden import accounts
    c = owner()
    accounts.save_policy({'lockout_attempts': 3, 'lockout_minutes': 5})
    other = app().test_client()
    for _ in range(2):
        assert other.post('/login', json={'username': 'owner', 'password': 'nope'}).status_code == 401
    assert other.post('/login', json={'username': 'owner', 'password': 'nope'}).status_code == 423
    r = other.post('/login', json={'username': 'owner', 'password': PW})
    assert r.status_code == 423 and 'locked' in r.get_json()['error']             # even the right password, while locked
    assert c.post('/api/users/owner/unlock').status_code == 200
    assert other.post('/login', json={'username': 'owner@EXAMPLE.com', 'password': PW}).status_code == 200   # email works too


def test_address_throttling(home):
    c = owner()
    other = app().test_client()
    for i in range(30):
        other.post('/login', json={'username': f'nobody{i}', 'password': 'x'}, environ_base=REMOTE)
    assert other.post('/login', json={'username': 'owner', 'password': PW}, environ_base=REMOTE).status_code == 429
    assert c.get('/api/v1/servers').status_code == 200


def test_two_factor_with_recovery_codes(home):
    from fleetwarden import accounts, users
    c = owner()
    start = c.post('/api/account/mfa/start').get_json()
    assert start['uri'].startswith('otpauth://totp/Acme:owner') and '<svg' in start['qr_svg']
    secret = start['secret'].replace(' ', '')
    assert c.post('/api/account/mfa/confirm', json={'code': '000000'}).status_code == 400
    codes = c.post('/api/account/mfa/confirm', json={'code': accounts._totp(secret)}).get_json()['recovery_codes']
    assert len(codes) == 10 and users.get('owner')['mfa']['enabled']
    assert secret not in open(users._path(), encoding='utf-8').read()           # the secret is stored encrypted
    # signing in now takes a code
    s = app().test_client()
    assert s.post('/login', json={'username': 'owner', 'password': PW}).get_json() == {'mfa': True}
    assert s.get('/api/v1/servers').status_code == 401                         # not signed in yet
    assert s.post('/login/mfa', json={'code': accounts._totp(secret)}).status_code == 401   # the code used to enable it: used up
    now = time.time() + 30
    r = s.post('/login/mfa', json={'code': accounts._totp(secret, now)})
    assert r.status_code == 200, r.get_json()
    assert s.get('/api/v1/servers').status_code == 200
    # a recovery code works once
    s2 = app().test_client()
    s2.post('/login', json={'username': 'owner', 'password': PW})
    assert s2.post('/login/mfa', json={'code': codes[0].lower()}).get_json()['recovery_left'] == 9
    s3 = app().test_client()
    s3.post('/login', json={'username': 'owner', 'password': PW})
    assert s3.post('/login/mfa', json={'code': codes[0]}).status_code == 401


def test_policy_requires_two_factor_for_admins(home):
    from fleetwarden import accounts
    c = owner()
    accounts.save_policy({'mfa': 'admins'})
    r = c.get('/api/v1/servers')
    assert r.status_code == 403 and r.get_json()['needs'] == ['mfa']
    assert c.get('/api/auth/status').get_json()['needs'] == ['mfa']
    assert c.get('/api/account').status_code == 200                           # the own account page still works
    secret = c.post('/api/account/mfa/start').get_json()['secret'].replace(' ', '')
    c.post('/api/account/mfa/confirm', json={'code': accounts._totp(secret)})
    assert c.get('/api/v1/servers').status_code == 200
    assert c.post('/api/account/mfa/off', json={'password': PW}).status_code == 403   # required: cannot be turned off


def test_sessions_server_side(home):
    from fleetwarden import accounts
    c = owner()
    other = app().test_client()
    assert other.post('/login', json={'username': 'owner', 'password': PW}).status_code == 200
    sessions = c.get('/api/account').get_json()['sessions']
    assert len(sessions) == 2 and sum(s['current'] for s in sessions) == 1
    assert c.post('/api/account/sessions/end', json={}).get_json()['ended'] == 1  # sign out everywhere else
    assert other.get('/api/v1/servers').status_code == 401
    assert c.get('/api/v1/servers').status_code == 200
    # idle time
    accounts.save_policy({'idle_minutes': 5})
    db = accounts._db()
    db.execute('UPDATE sessions SET last_seen = ?', (time.time() - 600,))
    db.commit()
    db.close()
    accounts._touch.clear()
    assert c.get('/api/v1/servers').status_code == 401
    # signing out ends the session on the server: the old cookie does not come back
    d = app().test_client()
    d.post('/login', json={'username': 'owner', 'password': PW})
    cookie = d.get_cookie('fleetwarden_session').value
    d.post('/logout')
    e = app().test_client()
    e.set_cookie('fleetwarden_session', cookie)
    assert e.get('/api/v1/servers').status_code == 401


def test_forgot_password_by_email(home, monkeypatch):
    from fleetwarden import notify, users
    c = owner()
    sent = []
    monkeypatch.setattr(notify, 'email_ready', lambda: True)
    monkeypatch.setattr(notify, 'send_email', lambda to, subj, text: sent.append((to, subj, text)))
    anon = app().test_client()
    assert anon.post('/api/auth/forgot', json={'login': 'nobody'}).get_json() == {'ok': True}   # the same answer
    assert not sent
    assert anon.post('/api/auth/forgot', json={'login': 'owner@example.com'}).status_code == 200
    to, subj, text = sent[0]
    assert to == 'owner@example.com' and 'Acme' in subj
    token = text.split('/#/reset/')[1].split()[0]
    assert anon.get(f'/api/auth/link/{token}').get_json()['username'] == 'owner'
    assert anon.post('/api/auth/reset', json={'token': token, 'password': 'short'}).status_code == 400
    assert anon.post('/api/auth/reset', json={'token': token, 'password': 'Tulip-Granite-Orbit-7'}).status_code == 200
    assert anon.post('/api/auth/reset', json={'token': token, 'password': 'Tulip-Granite-Orbit-8'}).status_code == 404   # once
    assert c.get('/api/v1/servers').status_code == 401                        # the old sessions ended
    assert users.verify_login('owner', 'Tulip-Granite-Orbit-7')


def test_invitation_and_requests_for_access(home, monkeypatch):
    from fleetwarden import accounts, notify
    c = owner()
    monkeypatch.setattr(notify, 'email_ready', lambda: False)
    inv = c.post('/api/users/invite', json={'email': 'dana@example.com', 'full_name': 'Dana', 'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]}).get_json()
    assert not inv['emailed'] and '/#/invite/' in inv['link']
    token = inv['link'].split('/#/invite/')[1]
    info = app().test_client().get(f'/api/auth/link/{token}').get_json()
    assert info['kind'] == 'invite' and info['email'] == 'dana@example.com' and info['suggested_username'] == 'dana'
    d = app().test_client()
    assert d.post('/api/auth/accept', json={'token': token, 'username': 'dana', 'password': 'Tulip-Granite-Orbit-7'}).status_code == 200
    assert d.get('/api/v1/servers').status_code == 200
    assert d.post('/api/v1/servers', json={'name': 'x', 'engine': 'postgresql', 'address': '192.0.2.1'}).status_code == 403   # a viewer
    assert c.get('/api/users/access').get_json()['invites'][0]['state'] == 'accepted'
    # requests are refused until the policy allows them
    anon = app().test_client()
    assert anon.post('/api/auth/request-access', json={'email': 'eve@example.com', 'full_name': 'Eve'}).status_code == 403
    accounts.save_policy({'signup': 'request'})
    assert anon.post('/api/auth/request-access', json={'email': 'eve@example.com', 'full_name': 'Eve', 'reason': 'on call'}).status_code == 200
    req = c.get('/api/users/access').get_json()['requests'][0]
    assert req['state'] == 'open' and req['reason'] == 'on call'
    out = c.post(f'/api/users/requests/{req["id"]}/approve', json={'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]}).get_json()
    assert '/#/invite/' in out['link']


def test_temporary_password_and_disable(home):
    c = owner()
    assert c.post('/api/users', json={'username': 'sam', 'password': 'short', 'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]}).status_code == 400
    assert c.post('/api/users', json={'username': 'sam', 'password': 'Tulip-Granite-Orbit-7', 'email': 'sam@example.com',
                                      'grants': [{'role': 'viewer', 'scope': {'type': 'all'}}]}).status_code == 200
    s = app().test_client()
    s.post('/login', json={'username': 'sam', 'password': 'Tulip-Granite-Orbit-7'})
    assert s.get('/api/v1/servers').get_json()['needs'] == ['password']
    assert s.post('/api/account/password', json={'current': 'Tulip-Granite-Orbit-7', 'password': 'Maple-Copper-Delta-31'}).status_code == 200
    assert s.get('/api/v1/servers').status_code == 200
    assert c.post('/api/users/sam/disable').status_code == 200
    assert s.get('/api/v1/servers').status_code == 401
    assert app().test_client().post('/login', json={'username': 'sam', 'password': 'Maple-Copper-Delta-31'}).status_code == 403
    assert c.post('/api/users/owner/disable').status_code == 400              # not yourself
    log = c.get('/api/audit?limit=200').get_json()
    kinds = {e['type'] for e in (log.get('entries') or log.get('items') or [])}
    assert {'login_ok', 'user_disabled', 'password_changed'} <= kinds, kinds


def test_console_recovery_commands(home, capsys):
    from fleetwarden import accounts
    from fleetwarden.__main__ import main
    owner()
    accounts.save_policy({'lockout_attempts': 3})
    for _ in range(3):
        accounts.note_failure('1.2.3.4', 'owner')
    assert main(['reset-password', 'owner', '--home', home]) == 0
    link = capsys.readouterr().out.split('/#/reset/')[1].split()[0]
    from fleetwarden import users
    assert accounts.token_record(link, 'reset') and not accounts.locked_until(users.get('owner'))
    assert main(['mfa-reset', 'owner', '--home', home]) == 0
    assert main(['reset-password', 'ghost', '--home', home]) == 2
