"""
What the person sees when the email server says no: plain words that say what to fill in, not the server's raw answer.
A fake mail server stands in; nothing is sent.
"""
import smtplib

import pytest

GMAIL_530 = (b'5.7.0 Authentication Required. For more information, go to\n5.7.0 '
             b'https://support.google.com/accounts/troubleshooter/2402620. 5a478bee46e88-38752204591sm11538989eec.21 - gsmtp')


class FakeServer:
    def __init__(self, *a, fail_login=None, fail_send=None, **k):
        self.fail_login, self.fail_send, self.logged_in = fail_login, fail_send, False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **k):
        pass

    def login(self, user, password):
        if self.fail_login:
            raise self.fail_login
        self.logged_in = True

    def send_message(self, msg):
        if self.fail_send and not self.logged_in:
            raise self.fail_send


def setup(monkeypatch, username, **fails):
    from fleetwarden import notify
    notify.save_smtp({'host': 'smtp.example.test', 'port': 587, 'security': 'starttls', 'username': username,
                      'password': 'x' if username else '', 'from_address': 'portal@example.test'}, 'owner')
    monkeypatch.setattr(smtplib, 'SMTP', lambda *a, **k: FakeServer(**fails))
    return notify


def test_no_user_name_and_the_server_wants_a_sign_in(home, monkeypatch):
    notify = setup(monkeypatch, '', fail_send=smtplib.SMTPSenderRefused(530, GMAIL_530, 'portal@example.test'))
    with pytest.raises(notify.NotifyError) as e:
        notify.send_email('someone@example.test', 'Test', 'Hello')
    assert 'fill in User name' in str(e.value) and 'http' not in str(e.value)


def test_wrong_password_mentions_app_passwords_without_the_noise(home, monkeypatch):
    notify = setup(monkeypatch, 'portal@example.test',
                   fail_login=smtplib.SMTPAuthenticationError(535, b'5.7.8 Username and Password not accepted. Learn more at\n'
                                                                   b'5.7.8 https://support.google.com/mail/?p=BadCredentials 5a478bee46e88-3875220 - gsmtp'))
    with pytest.raises(notify.NotifyError) as e:
        notify.send_email('someone@example.test', 'Test', 'Hello')
    msg = str(e.value)
    assert 'refused the user name or password' in msg and 'app password' in msg
    assert 'Username and Password not accepted' in msg and 'https' not in msg and '5a478bee46e88' not in msg


def test_signed_in_and_sent(home, monkeypatch):
    notify = setup(monkeypatch, 'portal@example.test', fail_send=smtplib.SMTPSenderRefused(530, GMAIL_530, 'x'))
    notify.send_email('someone@example.test', 'Test', 'Hello')     # logs in, so the server accepts it


def test_connection_problems_in_plain_words(home, monkeypatch):
    import socket
    from fleetwarden import notify
    notify.save_smtp({'host': 'mail.example.test', 'port': 587, 'security': 'starttls', 'username': 'u', 'password': 'p',
                      'from_address': 'portal@example.test'}, 'owner')
    for exc, words in ((ConnectionRefusedError(10061, 'refused'), 'nothing answers at mail.example.test:587'),
                       (socket.gaierror(11001, 'getaddrinfo failed'), 'is not known'),
                       (TimeoutError('timed out'), 'within 15 seconds')):
        def boom(*a, _e=exc, **k):
            raise _e
        monkeypatch.setattr(smtplib, 'SMTP', boom)
        with pytest.raises(notify.NotifyError, match=words):
            notify.send_email('someone@example.test', 'Test', 'Hello')
        last = notify.smtp_settings()['last']
        assert last['ok'] is False and words in last['error']


# --------------------------------------------------------------- where reset emails go, and why one was not sent
PW = 'Correct-horse-battery-9'
FETCH = {'X-Requested-With': 'fetch'}


def portal(monkeypatch, username='owner@example.test', email=''):
    """A portal whose owner signed up with `username`, and a fake mail server that keeps what it is given."""
    from fleetwarden.app import create_app
    sent = []

    class Keep(FakeServer):
        def send_message(self, msg):
            sent.append((msg['To'], msg['Subject'], msg.get_content()))
    monkeypatch.setattr(smtplib, 'SMTP', lambda *a, **k: Keep())
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': username, 'email': email, 'password': PW, 'org_name': 'Acme'}).status_code == 200
    return c, sent


def test_an_email_address_as_username_is_the_accounts_email(home, monkeypatch):
    from fleetwarden import users
    c, sent = portal(monkeypatch)
    assert users.get('owner@example.test')['email'] == 'owner@example.test'


def test_test_email_from_the_email_server_dialog(home, monkeypatch):
    from fleetwarden import notify
    c, sent = portal(monkeypatch)
    assert c.get('/api/setup-progress').get_json()['email_ready'] is False          # nothing sent yet
    notify.save_smtp({'host': 'mail.example.test', 'port': 25, 'security': 'none', 'from_address': 'portal@example.test'}, 'owner')
    r = c.post('/api/v1/alert-smtp/test', json={}, headers=FETCH)
    assert r.status_code == 200 and r.get_json()['to'] == 'owner@example.test'
    assert sent[-1][0] == 'owner@example.test'
    assert c.get('/api/setup-progress').get_json()['email_ready'] is True


def test_reset_email_for_an_older_account_whose_email_is_only_its_username(home, monkeypatch):
    from fleetwarden import notify, users
    c, sent = portal(monkeypatch)
    data = users._load()
    data['owner@example.test']['email'] = ''              # made before usernames counted as the address
    users._save(data)
    notify.save_smtp({'host': 'mail.example.test', 'port': 25, 'security': 'none', 'from_address': 'portal@example.test'}, 'owner')
    anon = __import__('fleetwarden.app', fromlist=['create_app']).create_app().test_client()
    assert anon.post('/api/auth/forgot', json={'login': 'owner@example.test'}).status_code == 200
    assert sent and sent[-1][0] == 'owner@example.test' and '/#/reset/' in sent[-1][2]


def test_why_no_reset_email_went_out_is_in_the_activity_log(home, monkeypatch):
    from fleetwarden import notify
    c, sent = portal(monkeypatch, username='owner', email='')
    anon = __import__('fleetwarden.app', fromlist=['create_app']).create_app().test_client()
    notify.save_smtp({'host': 'mail.example.test', 'port': 25, 'security': 'none', 'from_address': 'portal@example.test'}, 'owner')
    anon.post('/api/auth/forgot', json={'login': 'owner'})
    anon.post('/api/auth/forgot', json={'login': 'somebody'})
    reasons = [e.get('reason') for e in c.get('/api/v1/activity?limit=5').get_json()['entries'] if e['type'] == 'password_reset_requested']
    # both recorded; two entries within one clock tick (Windows) may list in either order
    assert sorted(reasons[:2]) == ['no account matches', 'the account has no email address'] and not sent


def test_older_accounts_get_their_username_as_email_when_the_portal_starts(home, monkeypatch):
    from fleetwarden import users
    from fleetwarden.app import create_app
    portal(monkeypatch)
    users.create_user('plain-name', 'Lantern-orbit-river-42', role='readonly')
    data = users._load()
    data['owner@example.test']['email'] = ''
    users._save(data)
    create_app()
    assert users.get('owner@example.test')['email'] == 'owner@example.test'
    assert users.get('plain-name')['email'] == ''                     # not an address: left empty


def test_the_tour_shows_once_per_account(home, monkeypatch):
    c, _ = portal(monkeypatch)
    assert c.get('/api/auth/status').get_json()['tour_seen'] is False
    assert c.post('/api/auth/tour-seen', json={}).status_code == 200
    assert c.get('/api/auth/status').get_json()['tour_seen'] is True
