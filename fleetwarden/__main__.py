"""
Entry point:  python -m fleetwarden [--host H] [--port P] [--home DIR]

Account recovery, run on the portal's machine (needs access to its data folder, which is the proof of authority):
  python -m fleetwarden set-password USER [--home DIR]     types a new password here (also unlocks, signs out elsewhere)
  python -m fleetwarden reset-password USER [--home DIR]   a one-time link to choose a new password (also unlocks)
  python -m fleetwarden unlock USER [--home DIR]           ends a lockout after too many failed sign-ins
  python -m fleetwarden mfa-reset USER [--home DIR]        turns two-factor sign-in off (lost phone and recovery codes)
  python -m fleetwarden list-users [--home DIR]

Starts the portal with a production-grade WSGI server (waitress) when it is
installed, falling back to Flask's development server with a warning. Flask's
debugger is never enabled: it would expose an interactive Python console to
anyone who can reach the port.
"""
import argparse
import logging
import os
import socket
import sys

from . import __version__, config


def port_is_free(host, port):
    """True when nothing is listening on host:port. A plain bind (no address reuse) is refused while another
    program listens, which also stops two copies of the portal silently sharing one port on Windows."""
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


ADMIN_COMMANDS = ('set-password', 'reset-password', 'unlock', 'mfa-reset', 'list-users')


def admin_command(argv):
    parser = argparse.ArgumentParser(prog='fleetwarden', description='Account recovery on the machine that runs the portal.')
    parser.add_argument('command', choices=ADMIN_COMMANDS)
    parser.add_argument('user', nargs='?', help='the user')
    parser.add_argument('--home', help='data directory (default: see FLEETWARDEN_HOME)')
    args = parser.parse_args(argv)
    config.init(home=args.home)
    from . import accounts, users
    from .audit_log import append_entry
    if args.command == 'list-users':
        if not users.any_users_exist():
            print('No accounts yet: open the portal in a browser to create the administrator account.')
        for u in users.list_users():
            flags = [f for f, on in (('disabled', u['disabled']), ('locked', u['locked_until']), ('2FA', u['mfa'])) if on]
            print(f'{u["username"]:<24} {u["email"]:<32} {" ".join(flags)}')
        return 0
    if not args.user or not users.get(args.user):
        print(f'No such user: {args.user!r}. See: python -m fleetwarden list-users')
        return 2
    who = {'user': f'console:{args.user}', 'hosts': [], 'status': 'success', 'target': args.user, 'ip': 'console'}
    if args.command == 'set-password':
        return set_password_command(args.user, who)
    if args.command == 'unlock':
        accounts.unlock(args.user)
        append_entry({**who, 'type': 'user_unlocked'})
        print(f'{args.user} is unlocked.')
    elif args.command == 'mfa-reset':
        accounts.mfa_off(args.user)
        accounts.sessions_end(args.user)
        append_entry({**who, 'type': 'mfa_reset'})
        print(f'Two-factor sign-in is off for {args.user}. They can set it up again under My account.')
    else:
        p = accounts.policy()
        token, _ = accounts.make_token('reset', p['reset_minutes'], username=args.user, created_by='console')
        accounts.unlock(args.user)
        host, port = config.listen_address()
        base = p['public_url'] or f'http://{"127.0.0.1" if host in ("0.0.0.0", "::") else host}:{port}'
        append_entry({**who, 'type': 'password_reset_link'})
        print(f'Open this link within {p["reset_minutes"]} minutes to choose a new password for {args.user} (it works once):')
        print(f'  {base}/#/reset/{token}')
    return 0


def set_password_command(username, who):
    """Like grafana-cli admin reset-admin-password: the new password is typed here, on the portal's computer."""
    import getpass
    from . import accounts, users
    from .audit_log import append_entry
    entry = users.get(username)
    p = accounts.policy()
    print('Rules: ' + '; '.join(accounts.password_rules(p)))
    for _ in range(3):
        pw = getpass.getpass(f'New password for {username}: ')
        if getpass.getpass('The same password again: ') != pw:
            print('The two entries differ. Try again.')
            continue
        problems = accounts.check_password(pw, username, entry.get('email', ''), entry.get('full_name', ''), p)
        if p['history'] and users.used_before(username, pw, p['history']):
            problems.append(f'Do not reuse one of the last {p["history"]} passwords.')
        if problems:
            print(' '.join(problems))
            continue
        users.set_password(username, pw)
        accounts.unlock(username)
        ended = accounts.sessions_end(username)
        append_entry({**who, 'type': 'password_set_console'})
        print(f'Password set for {username}. Sign in with it' + (f' ({ended} other session(s) were signed out).' if ended else '.'))
        return 0
    print('Nothing was changed.')
    return 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ADMIN_COMMANDS:
        return admin_command(argv)
    parser = argparse.ArgumentParser(
        prog='fleetwarden', description='Start FleetWarden.', formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='administration (on the portal\'s computer, add --home DIR if needed):\n'
               '  fleetwarden set-password USER      type a new password for USER\n'
               '  fleetwarden reset-password USER    print a one-time link to choose a new password\n'
               '  fleetwarden unlock USER            end a lockout\n'
               '  fleetwarden mfa-reset USER         turn off two-factor sign-in\n'
               '  fleetwarden list-users             list the accounts')
    parser.add_argument('--host', help='address to listen on (default 127.0.0.1)')
    parser.add_argument('--port', type=int, help='port to listen on (default 8080)')
    parser.add_argument('--home', help='data directory (default: see FLEETWARDEN_HOME)')
    parser.add_argument('--version', action='version', version=f'fleetwarden {__version__}')
    args = parser.parse_args(argv)

    config.init(home=args.home, host=args.host, port=args.port)
    from .app import create_app
    app = create_app()
    host, port = config.listen_address()
    log = logging.getLogger('fleetwarden')
    if not port_is_free(host, port):
        log.error('Port %s on %s is already in use, most likely by another copy of the portal that is still running. '
                  'Stop it first, or start this one with --port <another port>.', port, host)
        return 1
    log.info('FleetWarden %s starting on http://%s:%s (data: %s)', __version__, host, port, config.home())
    from . import accounts, users
    if not users.any_users_exist():
        code = accounts.setup_code()
        log.warning('\n%s\n  FIRST-RUN SETUP\n  Open http://%s:%s in a browser to create the owner account.\n'
                    '  From another machine the page asks for this setup code:  %s\n  (also in %s)\n%s', '=' * 70, '127.0.0.1' if host in ('0.0.0.0', '::') else host, port, code,
                    os.path.join(config.runtime_dir(), 'setup_code.txt'), '=' * 70)
    if host not in ('127.0.0.1', 'localhost', '::1'):
        log.warning('Listening on %s: the portal speaks plain HTTP. Put a TLS-terminating reverse '
                    'proxy in front of it before exposing it beyond a trusted network.', host)
    from . import api_v1, jobs, metrics_collector
    from .audit_log import append_entry
    jobs.load_history()                                      # the notifications from before the restart
    for lost in jobs.recover_interrupted(append_entry):     # the portal stopped during an operation last time
        log.warning('Interrupted operation recorded: %s %s on %s', lost.get('kind'), lost.get('action'), ', '.join(lost.get('servers') or []))
    metrics_collector.start(api_v1._all_servers)
    from . import dbload
    dbload.start(api_v1._all_servers)
    try:
        from waitress import serve
    except ImportError:
        log.warning('waitress is not installed; using the Flask development server (not for production).')
        app.run(host=host, port=port, debug=False, threaded=True)
        return 0
    serve(app, host=host, port=port, threads=8)
    return 0


if __name__ == '__main__':
    sys.exit(main())
