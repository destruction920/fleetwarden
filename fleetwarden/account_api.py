"""
Signing in and everything around it: first-run setup, sign-in (with two-factor codes), sign-out, forgotten
passwords, invitations, requests for access, each person's own account (password, two-factor, sessions), and the
user administrator's tools (invite, approve, unlock, disable, reset two-factor, sign out, sign-in policy).

Every event lands in the audit log (type login_*, password_*, invite_*, access_*, mfa_*, session*, user_*,
auth_policy_changed), with the address it came from.
"""
import logging
import time

from flask import Blueprint, jsonify, request, session

from . import accounts, auth, notify, rbac, users
from .audit_log import append_entry

bp = Blueprint('accounts', __name__)
logger = logging.getLogger('fleetwarden.accounts')
LOOPBACK = ('127.0.0.1', '::1', 'localhost')
_FORWARDED = ('X-Forwarded-For', 'X-Real-IP', 'Forwarded')


def _fail(message, status=400, **extra):
    return jsonify({'error': message, **extra}), status


def _ip():
    return request.remote_addr or ''


def _shown_ip():
    fwd = request.headers.get('X-Forwarded-For', '')
    return f'{fwd.split(",")[0].strip()} (via {_ip()})' if fwd else _ip()


def _local():
    """The request comes from the portal's own machine, not through a proxy."""
    return _ip() in LOOPBACK and not any(request.headers.get(h) for h in _FORWARDED)


def _audit(kind, user=None, status='success', **extra):
    append_entry({'user': user or session.get('username') or '-', 'type': kind, 'hosts': [], 'status': status, 'ip': _shown_ip(), **extra})


def _base():
    return accounts.policy()['public_url'] or request.host_url.rstrip('/')


def _org():
    return accounts.policy()['org_name'] or 'FleetWarden'


def _body():
    return request.get_json(silent=True) or {}


def _finish(username, method):
    """A complete sign-in: a new server-side session (a fresh cookie, so an old one can never be reused)."""
    session.clear()
    session.permanent = True
    session['username'] = username
    session['sid'] = accounts.session_start(username, _shown_ip(), request.headers.get('User-Agent'), method)
    accounts.note_success(username, _shown_ip())
    _audit('login_ok', username, method=method)


def _new_password_problems(password, username='', email='', full_name=''):
    p = accounts.policy()
    problems = accounts.check_password(password, username, email, full_name, p)
    if username and p['history'] and users.get(username) and users.used_before(username, password, p['history']):
        problems.append(f'Do not reuse one of your last {p["history"]} passwords.')
    return problems


# ------------------------------------------------------------------ status, setup, sign-in, sign-out
@bp.get('/api/auth/status')
def auth_status():
    # Not gated: the page asks this first, to show setup, sign-in or the portal.
    user = auth.current_user()
    p = accounts.policy()
    first = not users.any_users_exist()
    entry = users.get(user['username']) if user else None
    return jsonify({
        'bootstrap_needed': first,
        'setup_code_needed': first and not _local(),
        'logged_in': user is not None,
        'username': user['username'] if user else None,
        'full_name': (entry or {}).get('full_name', ''),
        'tour_seen': bool((entry or {}).get('tour_seen_at')),
        'access': user['access'].summary() if user else None,
        'needs': user['needs'] if user else [],
        'mfa_pending': bool(session.get('mfa_user')) and not user,
        'org_name': p['org_name'],
        'email_ready': notify.email_ready(),
        'signup': p['signup'],
        'password_rules': accounts.password_rules(p),
    })


@bp.post('/api/setup')
def setup_first_admin():
    """Creates the owner account, once (while no account exists). From another machine it needs the setup code."""
    if users.any_users_exist():
        return _fail('Setup has already been completed.', 409)
    b = _body()
    if not _local() and not accounts.setup_code_ok(b.get('setup_code')):
        _audit('setup_code_wrong', 'setup', 'failed')
        return _fail('The setup code is not right. It is printed in the console where the portal was started, and in the file '
                     'runtime/setup_code.txt in its data folder.', 403, field='setup_code')
    username = (b.get('username') or '').strip()
    email = (b.get('email') or '').strip()
    full_name = (b.get('full_name') or '').strip()
    password = b.get('password') or ''
    if not username or not password:
        return _fail('A username and a password are needed.')
    if email and '@' not in email:
        return _fail('That email address does not look right.', field='email')
    problems = _new_password_problems(password, username, email, full_name)
    if problems:
        return _fail(' '.join(problems), field='password')
    try:
        users.create_user(username, password, 'admin', email=email, full_name=full_name)
    except ValueError as e:
        return _fail(str(e))
    if b.get('org_name') is not None:
        accounts.save_policy({'org_name': b.get('org_name')})
    accounts.setup_done()
    logger.info('First administrator %r created via setup', username)
    _audit('setup_completed', username, org=b.get('org_name') or '')
    _finish(username, 'setup')
    return jsonify({'username': username, 'recovery_key': accounts.recovery_key_new(username)})


@bp.post('/login')
def login():
    b = _body()
    ip = _ip()
    if accounts.throttled(ip):
        _audit('login_failed', b.get('username') or '-', 'failed', reason='throttled')
        return _fail('Too many failed sign-ins from this address. Wait 10 minutes and try again.', 429)
    login_name = (b.get('username') or '').strip()
    password = b.get('password') or ''
    username = users.find(login_name)
    entry = users.get(username) if username else None
    until = accounts.locked_until(entry)
    if until:
        _audit('login_failed', username, 'failed', reason='locked')
        return _fail(f'This account is locked after too many failed sign-ins. Try again after {time.strftime("%H:%M", time.localtime(until))}, '
                     'or ask an administrator to unlock it.', 423)
    if not username or users.verify_login(username, password) is None:
        locked = accounts.note_failure(ip, username)
        _audit('login_failed', login_name or '-', 'failed', reason='wrong password' if username else 'unknown account')
        if locked:
            _audit('account_locked', username, 'failed')
            return _fail(f'Too many failed sign-ins: this account is locked for {accounts.policy()["lockout_minutes"]} minutes.', 423)
        return _fail('Wrong username or password.', 401)
    if entry.get('disabled'):
        _audit('login_failed', username, 'failed', reason='disabled')
        return _fail('This account is disabled. Ask an administrator.', 403)
    if (entry.get('mfa') or {}).get('enabled'):
        session.clear()
        session['mfa_user'], session['mfa_at'] = username, time.time()
        return jsonify({'mfa': True})
    _finish(username, 'password')
    return jsonify({'username': username})


@bp.post('/login/mfa')
def login_mfa():
    username = session.get('mfa_user')
    if not username or time.time() - (session.get('mfa_at') or 0) > 300:
        session.clear()
        return _fail('Sign in again: the time for the code ran out.', 401)
    if accounts.throttled(_ip()):
        return _fail('Too many failed sign-ins from this address. Wait 10 minutes and try again.', 429)
    how = accounts.mfa_check(username, _body().get('code'))
    if not how:
        locked = accounts.note_failure(_ip(), username)
        _audit('login_failed', username, 'failed', reason='wrong two-factor code')
        if locked:
            session.clear()
            _audit('account_locked', username, 'failed')
            return _fail(f'Too many wrong codes: this account is locked for {accounts.policy()["lockout_minutes"]} minutes.', 423)
        return _fail('That code is not right (or was used already). Enter the newest code from your app, or a recovery code.', 401)
    _finish(username, 'password+' + how)
    left = accounts.recovery_left(users.get(username))
    return jsonify({'username': username, 'recovery_left': left if how == 'recovery' else None})


@bp.post('/logout')
def logout():
    username = session.get('username')
    accounts.session_end(session.get('sid'))
    session.clear()
    if username:
        _audit('logout', username)
    return jsonify({'ok': True})


# ------------------------------------------------------------------ forgotten password, links, requests
@bp.post('/api/auth/tour-seen')
def tour_seen():
    """The guided tour was finished or skipped: kept with the account, so it shows once per person, in any browser."""
    user = auth.current_user()
    if not user:
        return _fail('Sign in first.', 401)
    users.update(user['username'], lambda e: e.__setitem__('tour_seen_at', time.time()))
    return jsonify({'ok': True})


@bp.post('/api/auth/forgot')
def forgot():
    """Always the same answer, so it cannot tell whether an account exists."""
    if accounts.throttled(_ip()):
        return _fail('Too many attempts from this address. Wait 10 minutes.', 429)
    login_name = (_body().get('login') or '').strip()
    username = users.find(login_name)
    entry = users.get(username) if username else None
    accounts.note_failure(_ip(), None)            # counts towards the address limit, so it cannot be used to spam
    to = users.address(username) if entry else ''
    why = ('no account matches' if not entry else 'the account is disabled' if entry.get('disabled')
           else 'the account has no email address' if not to else 'no email server is set' if not notify.email_ready() else '')
    if not why:
        minutes = accounts.policy()['reset_minutes']
        token, _ = accounts.make_token('reset', minutes, username=username, created_by='self')
        try:
            notify.send_email(to, f'{_org()}: reset your password',
                              f'Hello {entry.get("full_name") or username},\n\nSomeone (hopefully you) asked to reset the password of the account '
                              f'"{username}" on {_org()}.\n\nChoose a new password here (the link works once, for {minutes} minutes):\n'
                              f'{_base()}/#/reset/{token}\n\nIf it was not you, ignore this email: your password stays as it is.\n'
                              f'Asked from: {_shown_ip()}\n')
            _audit('password_reset_requested', username)
        except notify.NotifyError as e:
            logger.warning('Reset email for %r failed: %s', username, e)
            _audit('password_reset_requested', username, 'failed', error=str(e))
    else:
        _audit('password_reset_requested', username or login_name or '-', 'failed', reason=why)
    return jsonify({'ok': True})


@bp.get('/api/auth/link/<token>')
def link_info(token):
    rec = accounts.token_record(token)
    if not rec:
        return _fail('This link is not valid any more: it was used, it expired, or a newer one was sent. Ask for a new one.', 404)
    out = {'kind': rec['kind'], 'org_name': _org(), 'expires': rec['expires'], 'password_rules': accounts.password_rules()}
    if rec['kind'] == 'reset':
        out['username'] = rec['username']
    else:
        out.update(email=rec.get('email', ''), full_name=rec.get('full_name', ''), suggested_username=(rec.get('email') or '').split('@')[0])
    return jsonify(out)


@bp.post('/api/auth/reset')
def reset_password():
    b = _body()
    rec = accounts.token_record(b.get('token'), 'reset')
    if not rec:
        return _fail('This link is not valid any more. Ask for a new one.', 404)
    username = rec['username']
    entry = users.get(username)
    if not entry:
        return _fail('This account does not exist any more.', 404)
    problems = _new_password_problems(b.get('password') or '', username, entry.get('email', ''), entry.get('full_name', ''))
    if problems:
        return _fail(' '.join(problems), field='password')
    users.set_password(username, b['password'])
    accounts.use_token(rec['id'], username)
    accounts.sessions_end(username)                 # whoever knew the old password is signed out
    accounts.unlock(username)
    _audit('password_reset', username)
    return jsonify({'ok': True, 'username': username, 'mfa': bool((entry.get('mfa') or {}).get('enabled'))})


@bp.post('/api/auth/recover')
def recover_with_key():
    """A new password with the account's recovery key: no email, no administrator. The key is then replaced."""
    if accounts.throttled(_ip()):
        return _fail('Too many attempts from this address. Wait 10 minutes.', 429)
    b = _body()
    login_name = (b.get('login') or '').strip()
    username = users.find(login_name)
    entry = users.get(username) if username else None
    if not entry or entry.get('disabled') or not accounts.recovery_key_ok(username, b.get('key')):
        accounts.note_failure(_ip(), None)           # counts for the address only: a stranger cannot lock the account
        _audit('password_recovery_failed', username or login_name or '-', 'failed')
        return _fail('The username or the recovery key is not right.', 401, field='key')
    problems = _new_password_problems(b.get('password') or '', username, entry.get('email', ''), entry.get('full_name', ''))
    if problems:
        return _fail(' '.join(problems), field='password')
    users.set_password(username, b['password'])
    new_key = accounts.recovery_key_new(username)
    accounts.sessions_end(username)
    accounts.unlock(username)
    _audit('password_recovered', username)
    return jsonify({'ok': True, 'username': username, 'recovery_key': new_key, 'mfa': bool((entry.get('mfa') or {}).get('enabled'))})


@bp.post('/api/account/recovery-key')
@auth.signed_in
def new_recovery_key():
    """A new recovery key for me (the old one stops working). Asks for the current password."""
    username = _me()
    if not users.password_matches(username, _body().get('password') or ''):
        locked = accounts.note_failure(_ip(), username)
        _audit('recovery_key_failed', username, 'failed')
        if locked:
            accounts.session_end(session.get('sid'))
            session.clear()
            return _fail('Too many wrong passwords: the account is locked.', 423)
        return _fail('Your password is not right.', field='password')
    key = accounts.recovery_key_new(username)
    _audit('recovery_key_made', username)
    return jsonify({'recovery_key': key})


@bp.post('/api/auth/accept')
def accept_invite():
    b = _body()
    rec = accounts.token_record(b.get('token'), 'invite')
    if not rec:
        return _fail('This invitation is not valid any more. Ask for a new one.', 404)
    username = (b.get('username') or '').strip()
    full_name = (b.get('full_name') or rec.get('full_name') or '').strip()
    email = rec.get('email', '')
    if not username:
        return _fail('Choose a username.', field='username')
    if users.email_taken(email):
        return _fail('An account with this email address exists already. Sign in, or use "Forgot password".')
    problems = _new_password_problems(b.get('password') or '', username, email, full_name)
    if problems:
        return _fail(' '.join(problems), field='password')
    try:
        users.create_user(username, b['password'], grants=rec.get('grants') or [{'role': 'viewer', 'scope': {'type': 'all'}}],
                          email=email, full_name=full_name)
    except ValueError as e:
        return _fail(str(e), field='username')
    accounts.use_token(rec['id'], username)
    _audit('invite_accepted', username, invited_by=rec.get('created_by'), email=email)
    _finish(username, 'invite')
    return jsonify({'username': username})


@bp.post('/api/auth/request-access')
def request_access():
    if accounts.policy()['signup'] != 'request':
        return _fail('This portal does not take requests. Ask an administrator for an invitation.', 403)
    if accounts.throttled(_ip()):
        return _fail('Too many attempts from this address. Wait 10 minutes.', 429)
    b = _body()
    try:
        accounts.add_request(b.get('email'), b.get('full_name'), b.get('reason'), _shown_ip())
    except ValueError as e:
        return _fail(str(e))
    accounts.note_failure(_ip(), None)              # counts towards the address limit (no flooding)
    _audit('access_requested', b.get('email') or '-', email=b.get('email'))
    return jsonify({'ok': True})


# ------------------------------------------------------------------ my account
def _me():
    return auth.current_user()['username']


@bp.get('/api/account')
@auth.signed_in
def my_account():
    username = _me()
    e = users.get(username) or {}
    m = e.get('mfa') or {}
    p = accounts.policy()
    return jsonify({'username': username, 'email': e.get('email', ''), 'full_name': e.get('full_name', ''), 'created_at': e.get('created_at'),
                    'password_changed_at': e.get('password_changed_at'), 'last_login_at': e.get('last_login_at'), 'last_login_ip': e.get('last_login_ip'),
                    'mfa': {'enabled': bool(m.get('enabled')), 'enabled_at': m.get('enabled_at'), 'recovery_left': len(m.get('recovery') or []),
                            'required': accounts.mfa_required_for(username, p)},
                    'recovery_key_at': accounts.recovery_key_made(e),
                    'needs': auth.current_user()['needs'], 'password_rules': accounts.password_rules(p),
                    'sessions': accounts.sessions_of(username, session.get('sid')), 'policy': {k: p[k] for k in ('idle_minutes', 'max_session_hours')}})


@bp.put('/api/account')
@auth.signed_in
def update_my_account():
    b = _body()
    username = _me()
    email = (b.get('email') or '').strip()
    if email and '@' not in email:
        return _fail('That email address does not look right.', field='email')
    if users.email_taken(email, but=username):
        return _fail('Another account uses this email address.', field='email')

    def edit(e):
        if 'email' in b:
            e['email'] = email
        if 'full_name' in b:
            e['full_name'] = str(b.get('full_name') or '').strip()[:100]
    users.update(username, edit)
    _audit('account_updated', username, changes=sorted(k for k in b if k in ('email', 'full_name')))
    return jsonify({'ok': True})


@bp.post('/api/account/password')
@auth.signed_in
def change_my_password():
    b = _body()
    username = _me()
    if not users.password_matches(username, b.get('current') or ''):
        locked = accounts.note_failure(_ip(), username)
        _audit('password_change_failed', username, 'failed')
        if locked:
            accounts.session_end(session.get('sid'))
            session.clear()
            return _fail('Too many wrong passwords: the account is locked.', 423)
        return _fail('Your current password is not right.', field='current')
    e = users.get(username) or {}
    problems = _new_password_problems(b.get('password') or '', username, e.get('email', ''), e.get('full_name', ''))
    if problems:
        return _fail(' '.join(problems), field='password')
    users.set_password(username, b['password'])
    ended = accounts.sessions_end(username, keep_token=session.get('sid'))
    _audit('password_changed', username, other_sessions_ended=ended)
    return jsonify({'ok': True, 'other_sessions_ended': ended})


@bp.post('/api/account/mfa/start')
@auth.signed_in
def mfa_start():
    return jsonify(accounts.mfa_begin(_me()))


@bp.post('/api/account/mfa/confirm')
@auth.signed_in
def mfa_confirm():
    try:
        codes = accounts.mfa_confirm(_me(), _body().get('code'))
    except ValueError as e:
        return _fail(str(e), field='code')
    _audit('mfa_enabled', _me())
    return jsonify({'recovery_codes': codes})


@bp.post('/api/account/mfa/off')
@auth.signed_in
def mfa_turn_off():
    username = _me()
    if accounts.mfa_required_for(username):
        return _fail('Two-factor sign-in is required for your account by the portal\'s policy.', 403)
    if not users.password_matches(username, _body().get('password') or ''):
        return _fail('Your password is not right.', field='password')
    accounts.mfa_off(username)
    _audit('mfa_disabled', username)
    return jsonify({'ok': True})


@bp.post('/api/account/mfa/codes')
@auth.signed_in
def mfa_codes():
    username = _me()
    if not users.password_matches(username, _body().get('password') or ''):
        return _fail('Your password is not right.', field='password')
    if not ((users.get(username) or {}).get('mfa') or {}).get('enabled'):
        return _fail('Two-factor sign-in is not on.')
    codes = accounts.mfa_new_codes(username)
    _audit('mfa_recovery_codes_renewed', username)
    return jsonify({'recovery_codes': codes})


@bp.post('/api/account/sessions/end')
@auth.signed_in
def end_my_sessions():
    b = _body()
    username = _me()
    if b.get('id'):
        n = accounts.sessions_end(username, keep_token=session.get('sid'), only_id=str(b['id']))
    else:
        n = accounts.sessions_end(username, keep_token=session.get('sid'))
    _audit('sessions_ended', username, count=n)
    return jsonify({'ended': n})


# ------------------------------------------------------------------ user administration
def _admin():
    return auth.current_user()['username']


def _send_invite(email, full_name, grants):
    minutes = accounts.policy()['invite_days'] * 1440
    token, rec = accounts.make_token('invite', minutes, email=email, full_name=full_name, grants=grants, created_by=_admin())
    link = f'{_base()}/#/invite/{token}'
    emailed, err = False, None
    if notify.email_ready():
        try:
            notify.send_email(email, f'You are invited to {_org()}',
                              f'Hello {full_name or ""},\n\n{_admin()} invited you to {_org()} (FleetWarden).\n\n'
                              f'Create your account here (the link works once, for {accounts.policy()["invite_days"]} days):\n{link}\n')
            emailed = True
        except notify.NotifyError as e:
            err = str(e)
    return {'link': link, 'emailed': emailed, 'email_error': err, 'invite': rec['id']}


@bp.get('/api/auth/policy')
@auth.requires('users.manage')
def get_policy():
    return jsonify({'policy': accounts.policy(), 'limits': accounts.LIMITS, 'email_ready': notify.email_ready(),
                    'smtp': notify.smtp_settings(), 'password_rules': accounts.password_rules()})


@bp.put('/api/auth/policy')
@auth.requires('users.manage')
def put_policy():
    before = accounts.policy()
    try:
        after = accounts.save_policy(_body())
    except ValueError as e:
        return _fail(str(e))
    _audit('auth_policy_changed', changes={k: [before[k], after[k]] for k in after if before.get(k) != after[k]})
    accounts._write('setup_progress.json', {**accounts._read('setup_progress.json', {}), 'policy_reviewed_at': time.time()})
    return jsonify({'policy': after, 'password_rules': accounts.password_rules(after)})


@bp.get('/api/users/access')
@auth.requires('users.manage')
def user_access_overview():
    """Invitations, requests for access, sessions per person - for the Users page."""
    return jsonify({'invites': accounts.invites(), 'requests': accounts.requests_list(), 'sessions': accounts.active_counts(),
                    'email_ready': notify.email_ready(), 'signup': accounts.policy()['signup'],
                    'invite_days': accounts.policy()['invite_days']})


@bp.get('/api/setup-progress')
@auth.requires('users.manage')
def setup_progress():
    """What a new portal's owner has set up so far - for the Getting started guide on Home."""
    me = users.get(session.get('username')) or {}
    return jsonify({'email_ready': notify.email_ready() and bool((notify.smtp_settings().get('last') or {}).get('ok')), 'contacts': len(notify.contacts()),
                    'people': len(users.list_users()), 'invites': len(accounts.invites()),
                    'policy_saved': bool(accounts._read('setup_progress.json', {}).get('policy_reviewed_at')), 'mfa': bool((me.get('mfa') or {}).get('enabled')),
                    'recovery_key': bool(accounts.recovery_key_made(me))})


@bp.post('/api/users/invite')
@auth.requires('users.manage')
def invite_user():
    b = _body()
    email = (b.get('email') or '').strip()
    if '@' not in email:
        return _fail('Enter the person\'s email address.', field='email')
    if users.email_taken(email):
        return _fail('An account with this email address exists already.', field='email')
    try:
        grants = rbac.normalize_grants(b.get('grants') or [{'role': 'viewer', 'scope': {'type': 'all'}}])
    except ValueError as e:
        return _fail(str(e))
    out = _send_invite(email, (b.get('full_name') or '').strip(), grants)
    _audit('invite_sent', target=email, emailed=out['emailed'], grants=grants)
    return jsonify(out)


@bp.delete('/api/users/invites/<invite_id>')
@auth.requires('users.manage')
def revoke_invite(invite_id):
    try:
        accounts.revoke_invite(invite_id)
    except ValueError as e:
        return _fail(str(e), 404)
    _audit('invite_revoked', target=invite_id)
    return jsonify({'ok': True})


@bp.post('/api/users/requests/<req_id>/approve')
@auth.requires('users.manage')
def approve_request(req_id):
    b = _body()
    try:
        grants = rbac.normalize_grants(b.get('grants') or [{'role': 'viewer', 'scope': {'type': 'all'}}])
        r = accounts.close_request(req_id, 'approved', _admin())
    except ValueError as e:
        return _fail(str(e))
    out = _send_invite(r['email'], r['full_name'], grants)
    _audit('access_approved', target=r['email'], grants=grants, emailed=out['emailed'])
    return jsonify(out)


@bp.post('/api/users/requests/<req_id>/reject')
@auth.requires('users.manage')
def reject_request(req_id):
    try:
        r = accounts.close_request(req_id, 'rejected', _admin())
    except ValueError as e:
        return _fail(str(e))
    _audit('access_rejected', target=r['email'])
    return jsonify({'ok': True})


def _target(username):
    if not users.get(username):
        return None
    return username


@bp.post('/api/users/<username>/reset-link')
@auth.requires('users.manage')
def admin_reset_link(username):
    if not _target(username):
        return _fail('No such user.', 404)
    e = users.get(username)
    minutes = accounts.policy()['reset_minutes']
    token, _ = accounts.make_token('reset', minutes, username=username, created_by=_admin())
    link = f'{_base()}/#/reset/{token}'
    emailed, err = False, None
    to = users.address(username)
    if _body().get('email') and to and notify.email_ready():
        try:
            notify.send_email(to, f'{_org()}: choose a new password',
                              f'Hello {e.get("full_name") or username},\n\n{_admin()} sent you a link to choose a new password for "{username}" '
                              f'on {_org()} (it works once, for {minutes} minutes):\n{link}\n')
            emailed = True
        except notify.NotifyError as x:
            err = str(x)
    _audit('password_reset_link', target=username, emailed=emailed)
    return jsonify({'link': link, 'emailed': emailed, 'email_error': err, 'minutes': minutes})


@bp.post('/api/users/<username>/unlock')
@auth.requires('users.manage')
def admin_unlock(username):
    if not _target(username):
        return _fail('No such user.', 404)
    accounts.unlock(username)
    _audit('user_unlocked', target=username)
    return jsonify({'ok': True})


@bp.post('/api/users/<username>/disable')
@auth.requires('users.manage')
def admin_disable(username):
    if not _target(username):
        return _fail('No such user.', 404)
    if username == _admin():
        return _fail('You cannot disable your own account.')
    if username in users.user_managers() and len(users.user_managers()) == 1:
        return _fail('This is the last user who can manage users.')
    users.update(username, lambda e: e.__setitem__('disabled', True))
    n = accounts.sessions_end(username)
    _audit('user_disabled', target=username, sessions_ended=n)
    return jsonify({'ok': True})


@bp.post('/api/users/<username>/enable')
@auth.requires('users.manage')
def admin_enable(username):
    if not _target(username):
        return _fail('No such user.', 404)
    users.update(username, lambda e: e.pop('disabled', None))
    _audit('user_enabled', target=username)
    return jsonify({'ok': True})


@bp.post('/api/users/<username>/mfa-reset')
@auth.requires('users.manage')
def admin_mfa_reset(username):
    if not _target(username):
        return _fail('No such user.', 404)
    accounts.mfa_off(username)
    n = accounts.sessions_end(username)
    _audit('mfa_reset', target=username, sessions_ended=n)
    return jsonify({'ok': True})


@bp.post('/api/users/<username>/sign-out')
@auth.requires('users.manage')
def admin_sign_out(username):
    if not _target(username):
        return _fail('No such user.', 404)
    n = accounts.sessions_end(username, keep_token=session.get('sid') if username == _admin() else None)
    _audit('sessions_ended', target=username, count=n)
    return jsonify({'ended': n})
