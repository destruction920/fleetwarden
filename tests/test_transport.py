"""
Native transports against REAL servers: a disposable Docker container with a real sshd, real accounts and a
real PostgreSQL (tests/testbed/ssh-postgres), plus a second one acting as a jump host on a private network.

Everything runs natively from Python (paramiko for SSH, the docker CLI for containers): no WSL.
Opt-in:  FLEETWARDEN_TRANSPORT_TESTS=1   (needs the Docker engine running)
"""
import os
import socket
import subprocess
import threading
import time

import paramiko
import pytest

pytestmark = pytest.mark.transport

if os.environ.get('FLEETWARDEN_TRANSPORT_TESTS') != '1':
    pytest.skip('set FLEETWARDEN_TRANSPORT_TESTS=1 to run the transport tests', allow_module_level=True)

from fleetwarden.transport import DockerTransport, SshTransport, TransportError  # noqa: E402

IMAGE = 'fleetwarden-testbed-ssh:2'
NET = 'fleetwarden-tb-net'
TARGET, BASTION, HK = 'fleetwarden-tb-target', 'fleetwarden-tb-bastion', 'fleetwarden-tb-hk'
P_TARGET, P_BASTION, P_HK = 22301, 22302, 22303
LOGIN, LOGIN_PW = 'dbfleet_t_login', 'Login-pass-1'
SVC_PW = 'Svc-pass-1'
HERE = os.path.dirname(os.path.abspath(__file__))


def dk(*args, timeout=300, stdin=None):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace', input=stdin)


@pytest.fixture(scope='module')
def bed(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    if dk('image', 'inspect', IMAGE).returncode != 0:
        p = dk('build', '-q', '-t', IMAGE, os.path.join(HERE, 'testbed', 'ssh-postgres'), timeout=600)
        assert p.returncode == 0, p.stderr[-400:]
    for n in (TARGET, BASTION, HK):
        dk('rm', '-f', n)
    dk('network', 'rm', NET)
    assert dk('network', 'create', NET).returncode == 0
    for name, port in ((TARGET, P_TARGET), (BASTION, P_BASTION), (HK, P_HK)):
        p = dk('run', '-d', '--name', name, '--network', NET, '--label', 'fleetwarden-test=1', '-p', f'127.0.0.1:{port}:22',
               '-e', 'POSTGRES_PASSWORD=unused-test-pw', IMAGE)
        assert p.returncode == 0, p.stderr[-300:]
    keys = tmp_path_factory.mktemp('keys')

    def make_key(name, password=None):
        k = paramiko.RSAKey.generate(2048)
        path = str(keys / name)
        k.write_private_key_file(path, password=password)
        if os.name == 'posix':
            os.chmod(path, 0o600)
        return path, f'{k.get_name()} {k.get_base64()} test'

    good, good_pub = make_key('good')
    other, _ = make_key('other')
    passk, pass_pub = make_key('passphrase', password='pp-secret')
    for name in (TARGET, BASTION, HK):
        dk('exec', '-u', 'root', name, 'bash', '-c',
           f'mkdir -p /home/{LOGIN}/.ssh && printf "%s\\n%s\\n" "{good_pub}" "{pass_pub}" > /home/{LOGIN}/.ssh/authorized_keys && '
           f'chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh && chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
    end = time.time() + 90
    for port in (P_TARGET, P_BASTION, P_HK):
        while True:
            try:
                socket.create_connection(('127.0.0.1', port), 2).close()
                break
            except OSError:
                assert time.time() < end, f'sshd on {port} did not start'
                time.sleep(1)
    time.sleep(2)
    yield {'good': good, 'other': other, 'pass': passk, 'dir': keys}
    for n in (TARGET, BASTION, HK):
        dk('rm', '-f', n)
    dk('network', 'rm', NET)


@pytest.fixture()
def kh(tmp_path):
    return str(tmp_path / 'known_hosts')


def ssh(bed, kh, **kw):
    args = dict(host='127.0.0.1', port=P_TARGET, user=LOGIN, key_file=bed['good'], connect_timeout=8, known_hosts=kh)
    args.update(kw)
    return SshTransport(**args)


def fails(bed, kh, **kw):
    with pytest.raises(TransportError) as exc:
        ssh(bed, kh, **kw)
    return exc.value.text


# ------------------------------------------------------------------- the basics
def test_run_returns_output_errors_and_exit_codes(bed, kh):
    with ssh(bed, kh) as t:
        r = t.run('echo hello; echo oops >&2; exit 3')
        assert (r.rc, r.out.strip(), r.err.strip()) == (3, 'hello', 'oops')
        assert t.run('whoami').out.strip() == LOGIN
        t.check()


def test_large_output_and_stdin_round_trip(bed, kh):
    with ssh(bed, kh) as t:
        big = t.run('head -c 3000000 /dev/zero | tr "\\0" "a"').out
        assert len(big) == 3000000
        assert t.run('cat', stdin=b'from stdin').out == 'from stdin'


def test_a_command_that_takes_too_long_times_out(bed, kh):
    with ssh(bed, kh) as t:
        with pytest.raises(TransportError) as exc:
            t.run('sleep 20', timeout=3)
        assert 'timed out' in exc.value.text.lower()
        assert t.run('echo still-usable').ok, 'the connection must survive a command timeout'


def test_files_round_trip(bed, kh):
    with ssh(bed, kh) as t:
        payload = bytes(range(256)) * 50
        t.put('/tmp/fleetwarden_roundtrip.bin', payload, 0o640)
        assert t.get('/tmp/fleetwarden_roundtrip.bin') == payload
        assert t.run('stat -c %a /tmp/fleetwarden_roundtrip.bin').out.strip() == '640'
        with pytest.raises(TransportError):
            t.get('/tmp/does-not-exist-xyz')


# ------------------------------------------------------------------ logins that work
def test_key_login(bed, kh):
    with ssh(bed, kh) as t:
        assert t.run('echo ok').ok


def test_password_login(bed, kh):
    with ssh(bed, kh, key_file=None, password=LOGIN_PW) as t:
        assert t.run('whoami').out.strip() == LOGIN


def test_jump_host_with_its_own_key(bed, kh):
    with ssh(bed, kh, host=TARGET, port=22, jump=f'{LOGIN}@127.0.0.1:{P_BASTION}', jump_key=bed['good']) as t:
        assert t.run('hostname').out.strip() != '' and t.run('whoami').out.strip() == LOGIN
        # reached through the bastion: the target name only resolves on the private docker network
        assert socket.gethostname().lower() != t.run('hostname').out.strip().lower()


# ---------------------------------------------------------- failures, in OpenSSH words
def test_wrong_key(bed, kh):
    assert 'Permission denied' in fails(bed, kh, key_file=bed['other'])


def test_wrong_password(bed, kh):
    assert 'Permission denied, please try again' in fails(bed, kh, key_file=None, password='definitely-wrong')


def test_unknown_user(bed, kh):
    assert 'Permission denied' in fails(bed, kh, user='nosuchuser')


def test_key_file_that_does_not_exist(bed, kh):
    assert 'not accessible: No such file or directory' in fails(bed, kh, key_file='/no/such/key')


def test_key_protected_by_a_passphrase(bed, kh):
    from fleetwarden import diagnosis
    text = fails(bed, kh, key_file=bed['pass'])
    assert 'protected with a passphrase' in text and diagnosis.diagnose(text, 'ssh')['code'] == 'ssh.key_passphrase'


@pytest.mark.skipif(os.name != 'posix', reason='permission bits are only meaningful on POSIX')
def test_key_file_readable_by_others(bed, kh):
    loose = str(bed['dir'] / 'loose')
    with open(bed['good'], 'rb') as src, open(loose, 'wb') as dst:
        dst.write(src.read())
    os.chmod(loose, 0o644)
    assert 'UNPROTECTED PRIVATE KEY FILE' in fails(bed, kh, key_file=loose)


def test_garbage_in_a_key_file(bed, kh):
    junk = str(bed['dir'] / 'junk')
    with open(junk, 'w') as f:
        f.write('this is not a key')
    if os.name == 'posix':
        os.chmod(junk, 0o600)
    assert 'invalid format' in fails(bed, kh, key_file=junk)


def test_closed_port(bed, kh):
    assert 'Connection refused' in fails(bed, kh, port=59998)


def test_unknown_host_name(bed, kh):
    assert 'Could not resolve hostname' in fails(bed, kh, host='no-such-host.invalid')


def _listener(mode):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', 0))
    s.listen(8)
    held, stop = [], threading.Event()

    def loop():
        s.settimeout(0.3)
        while not stop.is_set():
            try:
                c = s.accept()[0]
            except OSError:
                continue
            if mode == 'close':
                c.close()
            else:
                held.append(c)

    threading.Thread(target=loop, daemon=True).start()

    def done():
        stop.set()
        s.close()
        [c.close() for c in held]
    return s.getsockname()[1], done


def test_server_that_accepts_and_never_speaks(bed, kh):
    port, done = _listener('hold')
    try:
        text = fails(bed, kh, port=port, connect_timeout=4)
        assert 'banner exchange' in text or 'timed out' in text.lower()
    finally:
        done()


def test_server_that_hangs_up(bed, kh):
    port, done = _listener('close')
    try:
        text = fails(bed, kh, port=port, connect_timeout=4)
        assert 'Connection' in text and ('reset' in text or 'closed' in text or 'kex_exchange_identification' in text)
    finally:
        done()


def test_changed_host_key_is_refused_but_a_new_host_is_trusted(bed, kh):
    with ssh(bed, kh, port=P_HK) as t:            # first contact: remembered
        assert t.run('echo ok').ok
    assert os.path.getsize(kh) > 0
    with ssh(bed, kh, port=P_HK) as t:            # same key: fine
        assert t.run('echo ok').ok
    dk('exec', '-u', 'root', HK, 'bash', '-c', 'rm -f /etc/ssh/ssh_host_* && ssh-keygen -A >/dev/null && pkill -x sshd; sleep 1; /usr/sbin/sshd')
    time.sleep(2)
    text = fails(bed, kh, port=P_HK)
    assert 'REMOTE HOST IDENTIFICATION HAS CHANGED' in text and 'SHA256:' in text


def test_jump_host_that_is_down(bed, kh):
    text = fails(bed, kh, host=TARGET, port=22, jump=f'{LOGIN}@127.0.0.1:59997', jump_key=bed['good'])
    assert 'stdio forwarding failed' in text and 'Connection refused' in text


def test_jump_host_that_cannot_reach_the_target(bed, kh):
    text = fails(bed, kh, host=TARGET, port=59996, jump=f'{LOGIN}@127.0.0.1:{P_BASTION}', jump_key=bed['good'])
    assert 'stdio forwarding failed' in text or 'open failed' in text


def test_jump_host_rejecting_the_key(bed, kh):
    text = fails(bed, kh, host=TARGET, port=22, jump=f'{LOGIN}@127.0.0.1:{P_BASTION}', jump_key=bed['other'])
    assert 'Permission denied' in text and 'stdio forwarding failed' in text


# --------------------------------------------------------------- switching accounts
def test_su_to_the_database_account_with_its_password(bed, kh):
    with ssh(bed, kh) as t:
        r = t.run_as('postgres', 'whoami', method='su', password=SVC_PW)
        assert r.ok and r.out.strip() == 'postgres', r


def test_su_with_the_wrong_password(bed, kh):
    with ssh(bed, kh) as t:
        r = t.run_as('postgres', 'whoami', method='su', password='wrong')
        assert not r.ok and 'Incorrect su password' in r.out


def test_su_without_any_password(bed, kh):
    with ssh(bed, kh) as t:
        with pytest.raises(TransportError) as exc:
            t.run_as('postgres', 'whoami', method='su', password=None)
        assert 'Missing su password' in exc.value.text


def test_su_to_an_account_that_does_not_exist(bed, kh):
    with ssh(bed, kh) as t:
        r = t.run_as('nosuchaccount', 'whoami', method='su', password='x')
        assert not r.ok and ('does not exist' in r.out or 'Authentication failure' in r.out or 'unknown' in r.out.lower())


def test_sudo_without_a_password(bed, kh):
    with ssh(bed, kh, user='dbfleet_t_nopw', key_file=None, password='Nopw-pass-1') as t:
        r = t.run_as('postgres', 'whoami', method='sudo')
        assert r.ok and r.out.strip() == 'postgres', r


def test_sudo_with_the_login_users_password(bed, kh):
    with ssh(bed, kh, user='dbfleet_t_sudopw', key_file=None, password='Sudo-pass-1') as t:
        ok = t.run_as('postgres', 'whoami', method='sudo', password='Sudo-pass-1')
        assert ok.ok and ok.out.strip() == 'postgres'
        bad = t.run_as('postgres', 'whoami', method='sudo', password='wrong')
        assert not bad.ok and 'incorrect password' in bad.text.lower() or 'sorry' in bad.text.lower()


def test_a_real_database_query_as_the_service_account(bed, kh):
    """The whole point: SSH in, become the service account, run the database client."""
    with ssh(bed, kh) as t:
        deadline = time.time() + 60
        r = None
        while time.time() < deadline:
            r = t.run_as('postgres', 'psql -X -At -c "select version()"', method='su', password=SVC_PW)
            if r.ok:
                break
            time.sleep(2)
        assert r.ok and 'PostgreSQL 16' in r.out, r


# ----------------------------------------------------------------- Docker, directly
def test_docker_exec_as_root_and_as_another_user(bed):
    t = DockerTransport(TARGET)
    assert t.run('whoami').out.strip() == 'root'
    assert t.run_as('postgres', 'whoami').out.strip() == 'postgres'
    t.put('/tmp/fleetwarden_dk.bin', b'\x00\x01binary\xff', 0o600)
    assert t.get('/tmp/fleetwarden_dk.bin') == b'\x00\x01binary\xff'


def test_docker_container_that_does_not_exist(bed):
    t = DockerTransport('fleetwarden-no-such-container')
    with pytest.raises(TransportError) as exc:
        t.check()
    assert 'No such container' in exc.value.text


def test_docker_container_that_is_stopped(bed):
    dk('rm', '-f', 'fleetwarden-tb-stopped')
    dk('run', '-d', '--name', 'fleetwarden-tb-stopped', '--label', 'fleetwarden-test=1', '--entrypoint', 'sleep', IMAGE, '600')
    dk('stop', '-t', '0', 'fleetwarden-tb-stopped')
    try:
        with pytest.raises(TransportError) as exc:
            DockerTransport('fleetwarden-tb-stopped').check()
        assert 'is not running' in exc.value.text
    finally:
        dk('rm', '-f', 'fleetwarden-tb-stopped')


def test_missing_command_line_tools_are_named(monkeypatch):
    monkeypatch.setenv('PATH', os.path.dirname(os.sys.executable))   # nothing but python
    monkeypatch.delenv('FLEETWARDEN_PATH_PREFIX', raising=False)
    for factory, tool in ((lambda: DockerTransport('x', 'docker'), 'docker'), (lambda: DockerTransport('x', 'podman'), 'podman')):
        with pytest.raises(TransportError) as exc:
            factory()
        assert f'{tool}: command not found' in exc.value.text
    from fleetwarden.transport import KubernetesTransport
    with pytest.raises(TransportError) as exc:
        KubernetesTransport('pod')
    assert 'kubectl: command not found' in exc.value.text


def test_path_prefix_lets_the_portal_find_a_tool(tmp_path, monkeypatch):
    fake = tmp_path / ('kubectl.cmd' if os.name == 'nt' else 'kubectl')
    fake.write_text('@echo off\n' if os.name == 'nt' else '#!/bin/sh\n')
    if os.name == 'posix':
        os.chmod(fake, 0o755)
    monkeypatch.setenv('PATH', os.path.dirname(os.sys.executable))
    monkeypatch.setenv('FLEETWARDEN_PATH_PREFIX', str(tmp_path))
    from fleetwarden.transport import KubernetesTransport
    assert KubernetesTransport('pod').cli.startswith(str(tmp_path))


def test_local_connection_is_clear_about_windows():
    from fleetwarden.transport import LocalTransport
    if os.name == 'nt':
        with pytest.raises(TransportError) as exc:
            LocalTransport()
        assert 'Linux or macOS' in exc.value.text
    else:
        assert LocalTransport().run('echo ok').out.strip() == 'ok'


# --------------------------------------------------------------- output while it runs
LIVE = 'for i in 1 2 3; do echo "step $i"; sleep 1; done; echo done'


def _live(t, **kw):
    """Lines must reach on_output while the command still runs, not all at the end."""
    got = []
    start = time.monotonic()
    r = t.run_as('postgres', LIVE, timeout=60, on_output=lambda line: got.append((round(time.monotonic() - start, 1), line)), **kw)
    assert r.ok and [x[1] for x in got] == ['step 1', 'step 2', 'step 3', 'done'], (r, got)
    assert got[0][0] < got[-1][0] - 1.5, got                    # the first line came about 3 s before the last
    assert 'step 1' in r.out and 'done' in r.out                 # and the whole output is still returned


def test_su_hands_out_output_while_it_runs(bed, kh):
    with ssh(bed, kh) as t:
        _live(t, method='su', password=SVC_PW)


def test_sudo_hands_out_output_while_it_runs(bed, kh):
    with ssh(bed, kh, user='dbfleet_t_nopw', key_file=None, password='Nopw-pass-1') as t:     # sudo without a password
        _live(t, method='sudo')
    with ssh(bed, kh, user='dbfleet_t_sudopw', key_file=None, password='Sudo-pass-1') as t:
        _live(t, method='sudo', password='Sudo-pass-1')          # sudo that asks for the login user's password
