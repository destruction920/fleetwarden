"""
SSH transport (paramiko, LGPL-2.1, used unmodified as a library).

Covers: key files in OpenSSH, PEM or PuTTY (.ppk) format, with or without a passphrase (and a clear message for
missing or exposed keys), SSH agent, password
logins, a single jump host (with its own key), trust-on-first-use host keys stored in the portal's own
known_hosts file, and `su` / `sudo` to reach the database service account.

Errors are translated into the wording of the OpenSSH client so diagnosis.py explains them.
"""
import errno
import os
import re
import secrets
import socket
import stat
import threading
import time

import paramiko

from .. import config
from . import ppk
from .base import Result, Transport, TransportError, quote

PASSWORD_PROMPT = re.compile(rb'(?i)(password|passphrase)[^\n]{0,60}:\s*$')
INPUT_READY_TEXT = 'fleetwarden-input-ready-7f3a'
INPUT_READY = re.compile(re.escape(INPUT_READY_TEXT).encode() + rb'\r?\n')
_TTY_LINE_MAX = 4000            # a terminal in line mode holds at most 4095 bytes of one line


def _terminal_input(data):
    """`data` as it must be typed on a terminal so a command reads exactly it and then end-of-input (Ctrl-D).
    Only plain text lines can travel this way: other control characters would be acted on by the terminal."""
    if any((b < 0x20 and b not in (0x09, 0x0a)) or b == 0x7f for b in data):
        raise TransportError('The input contains control characters, which cannot be passed through the terminal that su needs. '
                             'Use sudo, or remove them.')
    if any(len(line) > _TTY_LINE_MAX for line in data.split(b'\n')):
        raise TransportError('The input has a line too long to pass through the terminal that su needs. Use sudo.')
    return data + (b'' if data.endswith(b'\n') else b'\x04') + b'\x04'


# ------------------------------------------------------------------ host keys
class TrustOnFirstUse(paramiko.MissingHostKeyPolicy):
    """Like OpenSSH's StrictHostKeyChecking=accept-new: remember a new server, refuse a CHANGED one."""
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def missing_host_key(self, client, hostname, key):
        with self._lock:
            client.get_host_keys().add(hostname, key.get_name(), key)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            client.get_host_keys().save(self.path)


def known_hosts_path():
    return os.path.join(config.home(), 'known_hosts')


# ------------------------------------------------------------- error wording
def _fingerprint(key):
    import base64
    import hashlib
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


def translate(exc, host, port, key_path=None, password_login=False, elapsed=None, timeout=None):
    """A paramiko / socket exception as the text OpenSSH would have printed."""
    if isinstance(exc, paramiko.BadHostKeyException):
        return ('@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n'
                '@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n'
                f'The fingerprint for the {exc.key.get_name()} key sent by the remote host is {_fingerprint(exc.key)}.\n'
                'Host key verification failed.')
    if isinstance(exc, paramiko.PasswordRequiredException):
        return f'Load key "{key_path}": incorrect passphrase supplied to decrypt private key'
    if isinstance(exc, (paramiko.AuthenticationException, paramiko.BadAuthenticationType)):
        return 'Permission denied, please try again.' if password_login else 'Permission denied (publickey,password).'
    if isinstance(exc, paramiko.ssh_exception.NoValidConnectionsError):
        errs = [e for e in exc.errors.values()]
        return translate(errs[0], host, port) if errs else f'ssh: connect to host {host} port {port}: Connection refused'
    if isinstance(exc, socket.gaierror):
        return f'ssh: Could not resolve hostname {host}: Name or service not known'
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f'ssh: connect to host {host} port {port}: Connection timed out'
    if isinstance(exc, ConnectionRefusedError) or getattr(exc, 'errno', None) in (errno.ECONNREFUSED, 10061):
        return f'ssh: connect to host {host} port {port}: Connection refused'
    if getattr(exc, 'errno', None) in (errno.ENETUNREACH, 10051):
        return f'ssh: connect to host {host} port {port}: Network is unreachable'
    if getattr(exc, 'errno', None) in (errno.EHOSTUNREACH, 10065):
        return f'ssh: connect to host {host} port {port}: No route to host'
    if isinstance(exc, (ConnectionResetError, EOFError)):
        return 'kex_exchange_identification: read: Connection reset by peer'
    if isinstance(exc, paramiko.SSHException):
        text = str(exc)
        if elapsed is not None and timeout and elapsed < timeout * 0.6 and ('banner' in text.lower() or 'no existing session' in text.lower()):
            return 'kex_exchange_identification: Connection closed by remote host'
        if 'banner' in text.lower() or 'no existing session' in text.lower():
            return f'Connection timed out during banner exchange\nConnection to {host} port {port} timed out'
        if 'not a valid' in text or 'q must be' in text or 'Invalid key' in text:
            return f'Load key "{key_path}": invalid format'
        return f'kex_exchange_identification: {text}'
    return str(exc) or exc.__class__.__name__


def _check_key_file(path):
    if not os.path.isfile(path):
        raise TransportError(f'Warning: Identity file {path} not accessible: No such file or directory.')
    if os.name == 'posix' and os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise TransportError('@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n'
                             '@         WARNING: UNPROTECTED PRIVATE KEY FILE!          @\n'
                             f'Permissions of {path} are too open. It is required that your private key files are NOT accessible by others.')


def _load_key(path, passphrase=None):
    """An OpenSSH / PEM key or a PuTTY .ppk key, optionally protected with a passphrase."""
    if ppk.is_ppk(path):
        try:
            return ppk.load(path, passphrase)
        except ppk.PpkError as exc:
            if exc.kind == 'format':
                raise TransportError(f'Load key "{path}": invalid format (PuTTY key file: {exc})') from None
            raise TransportError(f'Load key "{path}": {exc}') from None
    last = None
    for cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
        try:
            return cls.from_private_key_file(path, password=passphrase or None)
        except paramiko.PasswordRequiredException:
            raise TransportError(f'Load key "{path}": this key is protected with a passphrase, and none was given') from None
        except (paramiko.SSHException, ValueError) as exc:
            if passphrase and ('decrypt' in str(exc).lower() or 'bad' in str(exc).lower() or 'passphrase' in str(exc).lower()):
                raise TransportError(f'Load key "{path}": incorrect passphrase supplied to decrypt private key') from None
            last = exc
    raise paramiko.SSHException(f'not a valid private key file: {last}')


def _drain(chan, out, err=None, quiet=5.0):
    """Reads what is still on its way after the command's exit status arrived, until the server says it sent
    everything (end of file) - or `quiet` seconds pass without anything new. Over SSH, and above all with a terminal
    (su), the exit status can arrive before the last part of a long output; stopping there loses that part."""
    last = time.monotonic()
    while not (chan.eof_received or chan.closed):
        got = False
        while chan.recv_ready():
            out += chan.recv(65536)
            got = True
        while err is not None and chan.recv_stderr_ready():
            err += chan.recv_stderr(65536)
            got = True
        if got:
            last = time.monotonic()
        elif time.monotonic() - last > quiet:
            break
        else:
            time.sleep(0.01)
    while chan.recv_ready():
        out += chan.recv(65536)
    while err is not None and chan.recv_stderr_ready():
        err += chan.recv_stderr(65536)


class SshTransport(Transport):
    name = 'ssh'

    def __init__(self, host, port=22, user=None, key_file=None, password=None, jump=None, jump_key=None,
                 connect_timeout=10, known_hosts=None, key_passphrase=None):
        self.host, self.port, self.user = host, int(port), user
        self.key_file = os.path.expanduser(key_file) if key_file else None
        self.password, self.jump, self.jump_key = password, jump, jump_key
        self.key_passphrase = key_passphrase
        self.connect_timeout = connect_timeout
        self.known_hosts = known_hosts or known_hosts_path()
        self._clients = []
        self.client = None
        self._connect()

    # ---------------------------------------------------------------- connect
    def _new_client(self):
        c = paramiko.SSHClient()
        if os.path.exists(self.known_hosts):
            c.load_host_keys(self.known_hosts)
        c.set_missing_host_key_policy(TrustOnFirstUse(self.known_hosts))
        self._clients.append(c)
        return c

    def _auth_args(self, key_file, password, passphrase=None):
        args = {}
        if key_file:
            _check_key_file(key_file)
            args['pkey'] = _load_key(key_file, passphrase)
            args['look_for_keys'] = False
            args['allow_agent'] = False
        elif password is not None:
            args['password'] = password
            args['look_for_keys'] = False
            args['allow_agent'] = False
        else:
            args['look_for_keys'] = True
            args['allow_agent'] = True
        return args

    def _connect(self):
        sock = None
        started = time.monotonic()
        try:
            if self.jump:
                m = re.match(r'^(?:([^@]+)@)?([^:]+)(?::(\d+))?$', self.jump)
                if not m:
                    raise TransportError(f'ssh: Could not parse the jump host "{self.jump}"')
                j_user, j_host, j_port = m.group(1) or self.user, m.group(2), int(m.group(3) or 22)
                jump = self._new_client()
                try:
                    jump.connect(j_host, port=j_port, username=j_user, timeout=self.connect_timeout, banner_timeout=self.connect_timeout,
                                 auth_timeout=self.connect_timeout, **self._auth_args(self.jump_key, None))
                    sock = jump.get_transport().open_channel('direct-tcpip', (self.host, self.port), ('127.0.0.1', 0))
                except TransportError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    text = translate(exc, j_host, j_port, self.jump_key)
                    raise TransportError(f'{text}\nConnection closed by UNKNOWN port 65535\nstdio forwarding failed') from exc
            self.client = self._new_client()
            self.client.connect(self.host, port=self.port, username=self.user, timeout=self.connect_timeout,
                                banner_timeout=self.connect_timeout, auth_timeout=self.connect_timeout, sock=sock,
                                **self._auth_args(self.key_file, self.password, self.key_passphrase))
            self.client.get_transport().set_keepalive(30)
        except TransportError:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001 - every library failure becomes one error type
            self.close()
            text = translate(exc, self.host, self.port, self.key_file, password_login=self.password is not None,
                             elapsed=time.monotonic() - started, timeout=self.connect_timeout)
            if self.jump and ('open failed' in str(exc).lower() or isinstance(exc, (paramiko.ChannelException, EOFError))):
                text = f'channel 0: open failed: connect failed: {exc}\nstdio forwarding failed'
            raise TransportError(text) from exc

    # -------------------------------------------------------------------- run
    def run(self, command, *, timeout=60, stdin=None):
        try:
            chan = self.client.get_transport().open_session()
            chan.settimeout(timeout)
            chan.exec_command(command)
            if stdin:
                chan.sendall(stdin)
            chan.shutdown_write()
            out, err = bytearray(), bytearray()
            deadline = time.monotonic() + timeout
            while True:
                progressed = False
                while chan.recv_ready():
                    out += chan.recv(65536)
                    progressed = True
                while chan.recv_stderr_ready():
                    err += chan.recv_stderr(65536)
                    progressed = True
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    _drain(chan, out, err)          # the exit status can overtake the last of the output
                    break
                if time.monotonic() > deadline:
                    chan.close()
                    raise TransportError(f'Connection timed out: the command took longer than {timeout}s.')
                if not progressed:
                    time.sleep(0.02)
            return Result(chan.recv_exit_status(), out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace'))
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TransportError(translate(exc, self.host, self.port)) from exc

    def stream(self, command, sink, *, stdin=None, idle_timeout=300, source=None, err_sink=None):
        try:
            chan = self.client.get_transport().open_session()
            chan.settimeout(idle_timeout)
            chan.exec_command(command)
            if stdin:
                chan.sendall(stdin)
            if source is None:
                chan.shutdown_write()
            err, last = bytearray(), time.monotonic()
            while True:
                progressed = False
                if source is not None and chan.send_ready():
                    block = source.read(65536)
                    if block:
                        chan.sendall(block)
                        progressed = True
                    else:
                        chan.shutdown_write()
                        source = None
                while chan.recv_ready():
                    sink(chan.recv(262144))
                    progressed = True
                while chan.recv_stderr_ready():
                    chunk = chan.recv_stderr(65536)
                    if err_sink:
                        err_sink(chunk)
                    err = (err + chunk)[-200000:]             # the end is kept for the error message
                    progressed = True
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                if progressed:
                    last = time.monotonic()
                elif time.monotonic() - last > idle_timeout:
                    chan.close()
                    raise TransportError(f'Nothing arrived for {idle_timeout}s: the command stopped answering.')
                else:
                    time.sleep(0.01)
            return Result(chan.recv_exit_status(), '', err.decode('utf-8', 'replace'))
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TransportError(translate(exc, self.host, self.port)) from exc

    def _run_with_prompt(self, command, password, timeout, what, stdin=None, on_output=None):
        """Runs a command on a terminal and answers its password prompt (su needs a real terminal).
        `stdin` (see _terminal_input) is typed once the command prints INPUT_READY, i.e. after it switched the
        terminal's echo off, so the input never appears in the output."""
        try:
            chan = self.client.get_transport().open_session()
            chan.get_pty()
            chan.exec_command(command)
            buf, sent, deadline = bytearray(), False, time.monotonic() + timeout
            pending = stdin
            shown = 0                                # with on_output: how much of buf was already handed out

            def hand_out(final=False):
                nonlocal shown
                if on_output is None or not sent or pending is not None:
                    return
                data = bytes(buf[shown:])
                cut = len(data) if final else data.rfind(b'\n') + 1
                if cut <= 0:
                    return
                for line in data[:cut].decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n').split('\n'):
                    if line.strip():
                        on_output(line.rstrip())
                shown += cut
            while True:
                got = False
                while chan.recv_ready():
                    buf += chan.recv(65536)
                    got = True
                if got:
                    hand_out()
                if got and pending is not None:
                    m = INPUT_READY.search(bytes(buf))
                    if m:
                        del buf[:m.end()]            # the prompt echo and the marker are not the command's output
                        sent = True                  # past the password prompt: never answer another one
                        chan.sendall(pending)
                        pending = None
                        shown = 0
                        continue
                if got and not sent and PASSWORD_PROMPT.search(bytes(buf)):
                    if password is None:
                        chan.close()
                        raise TransportError(f'Missing {what} password')
                    chan.send((password + '\n').encode())
                    sent = True
                    buf.clear()
                    shown = 0
                    continue
                if chan.exit_status_ready() and not chan.recv_ready():
                    _drain(chan, buf)               # the exit status can overtake the last of the output (a terminal)
                    break
                if time.monotonic() > deadline:
                    chan.close()
                    tail = bytes(buf).decode('utf-8', 'replace').replace('\r', '').strip()[-600:]
                    if sent:                         # signed in long ago: it is the command that did not finish
                        raise TransportError(f'The command did not finish within {timeout}s.' + (f' Its last output: {tail}' if tail else ' It printed nothing.'))
                    raise TransportError(f'Timeout ({timeout}s) waiting for the {what} password prompt.' + (f' The server printed: {tail}' if tail else ''))
                if not got:
                    time.sleep(0.02)
            if not sent:                     # never asked for a password (already that user): all of it is output
                sent = True
            hand_out(final=True)
            text = bytes(buf).decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '')
            text = text.lstrip(chr(10))   # the newline echoed after the password is not part of the command's output
            return Result(chan.recv_exit_status(), text, '')
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TransportError(translate(exc, self.host, self.port)) from exc

    def run_as(self, user, command, *, timeout=60, stdin=None, method='su', password=None, on_output=None):
        if user is None or user == self.user:
            return self.run(command, timeout=timeout, stdin=stdin)
        if method == 'sudo' and on_output is not None and not stdin:
            # the same sudo call, but its output is handed out line by line while it runs
            password = password or self.password
            pre = (password + '\n').encode() if password else None
            flag = '-S -p ""' if password else '-n'
            out, part = [], bytearray()

            def sink(chunk):
                part.extend(chunk)
                while b'\n' in part:
                    i = part.index(b'\n')
                    line = part[:i].decode('utf-8', 'replace').rstrip('\r')
                    del part[:i + 1]
                    out.append(line)
                    if line.strip():
                        on_output(line)
            r = self.stream(f'cd / && sudo {flag} -u {quote(user)} -- sh -c {quote(command)}', sink, stdin=pre, idle_timeout=max(timeout, 60))
            if part:
                sink(b'\n')
            return Result(r.rc, '\n'.join(out), r.err)
        if method == 'sudo':
            password = password or self.password      # sudo asks for the signed-in user's own password
            if password and stdin:
                # sudo reads its password line from stdin only when it asks for one (not with NOPASSWD or a cached
                # login), and retries on a wrong one: the command skips whatever sudo left, up to the end mark, so
                # its own input always starts where it should and never reaches sudo as a password attempt
                end = 'fleetwarden-input-' + secrets.token_hex(8)
                skip = f'while IFS= read -r _fleetwarden_l; do [ "$_fleetwarden_l" = {end} ] && break; done; unset _fleetwarden_l; '
                return self.run(f'cd / && sudo -S -p "" -u {quote(user)} -- sh -c {quote(skip + command)}', timeout=timeout,
                                stdin=(password + '\n').encode() + f'{end}-a\n{end}-b\n{end}\n'.encode() + stdin)
            if password:
                return self.run(f'cd / && sudo -S -p "" -u {quote(user)} -- sh -c {quote(command)}', timeout=timeout,
                                stdin=(password + '\n').encode())
            return self.run(f'cd / && sudo -n -u {quote(user)} -- sh -c {quote(command)}', timeout=timeout, stdin=stdin)
        # su asks on a terminal, and the command's input goes through the same terminal, typed with echo off
        typed = None
        if stdin:
            typed = _terminal_input(stdin)
            command = (f'stty -echo -isig -ixon -iexten 2>/dev/null || {{ echo "fleetwarden: could not turn off terminal echo" >&2; exit 125; }}; '
                       f'echo {INPUT_READY_TEXT}; {command}')
        # su - is a login: the account's login files and the system may print things first ("Last login ...", a
        # greeting in .bash_profile, a message of the day). The command's own output is fenced by two marks and only
        # what lies between them is returned (a command that ends in exec never prints the end mark: then only the
        # front is cut). The exit status stays the command's.
        mark = 'fleetwarden-out-' + secrets.token_hex(6)
        command = f'printf "%s\\n" {mark}-begin; {command}\n__fleetwarden_rc=$?; printf "\\n%s\\n" {mark}-end; exit $__fleetwarden_rc'
        if on_output is not None and not stdin:
            told, inside = on_output, {'on': False}

            def on_output(line):                       # noqa: F811 - the same callback, without what the login printed
                if line.strip() == f'{mark}-begin':
                    inside['on'] = True
                elif line.strip() != f'{mark}-end' and inside['on']:
                    told(line)
        full = f'su - {quote(user)} -s /bin/bash -c {quote(command)}'
        result = self._run_with_prompt(full, password, timeout, 'su', stdin=typed, on_output=on_output)
        begin = result.out.find(f'{mark}-begin\n')
        if begin >= 0:
            result.out = result.out[begin + len(mark) + len('-begin\n'):]
        end = result.out.rfind(f'\n{mark}-end')
        if end >= 0:
            result.out = result.out[:end]
        # Debian / Ubuntu give the mysql account the home /nonexistent: su says it cannot go there, then runs the
        # command anyway. That warning is not the command's output.
        result.out = re.sub(r'(?m)^su: warning: cannot change directory to .*(\r?\n)?', '', result.out)
        # only su's own complaint (util-linux: "su: Authentication failure", busybox: "su: incorrect password"),
        # never a word in the command's output (MySQL says "Incorrect argument type ...")
        if result.rc != 0 and re.search(r'(?:^|\s)su: (Authentication failure|Sorry|incorrect password)', result.out, re.I):
            result.out = 'Incorrect su password\n' + result.out
        return result

    # ------------------------------------------------------------------ files
    def put(self, remote_path, data, mode=0o600):
        try:
            sftp = self.client.open_sftp()
            try:
                with sftp.open(remote_path, 'wb') as f:
                    f.write(data)
                sftp.chmod(remote_path, mode)
            finally:
                sftp.close()
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f'Could not write {remote_path}: {exc}') from exc

    def get(self, remote_path):
        try:
            sftp = self.client.open_sftp()
            try:
                with sftp.open(remote_path, 'rb') as f:
                    return f.read()
            finally:
                sftp.close()
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f'Could not read {remote_path}: {exc}') from exc

    def close(self):
        for c in reversed(self._clients):
            try:
                c.close()
            except Exception:  # noqa: BLE001  # nosec B110 - closing a connection that is already gone
                pass
        self._clients = []

