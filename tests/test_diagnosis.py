"""Every failure class has a realistic sample of what the underlying tool prints."""
import pytest

from fleetwarden import diagnosis

CASES = [
    # ---- SSH key / SSH password: network
    ('ssh: Could not resolve hostname db01: Name or service not known', 'ssh', 'ssh.dns'),
    ('ssh: connect to host 10.0.0.5 port 22: No route to host', 'ssh', 'ssh.no_route'),
    ('ssh: connect to host 10.0.0.5 port 22: Network is unreachable', 'ssh_password', 'ssh.no_route'),
    ('ssh: connect to host 10.0.0.5 port 22: Connection timed out', 'ssh', 'ssh.timeout'),
    ('Failed to connect to the host via ssh: ssh: connect to host 10.0.0.5 port 22: Connection refused', 'ssh', 'ssh.refused'),
    ('kex_exchange_identification: Connection closed by remote host', 'ssh', 'ssh.reset'),
    ('Connection reset by peer', 'ssh_password', 'ssh.reset'),
    # ---- jump host
    ('channel 0: open failed: administratively prohibited: open failed\nstdio forwarding failed', 'ssh', 'ssh.jump'),
    # ---- SSH authentication
    ('WARNING: UNPROTECTED PRIVATE KEY FILE!\nPermissions 0644 for key are too open.', 'ssh', 'ssh.key_permissions'),
    ('Warning: Identity file /home/u/.ssh/nope not accessible: No such file or directory.', 'ssh', 'ssh.key_missing'),
    ('Load key "/home/u/.ssh/k": incorrect passphrase supplied to decrypt private key', 'ssh', 'ssh.key_passphrase'),
    ('Received disconnect from 10.0.0.5 port 22:2: Too many authentication failures', 'ssh', 'ssh.too_many'),
    ('Permission denied, please try again.', 'ssh_password', 'ssh.password_rejected'),
    ('Invalid/incorrect password: Permission denied, please try again.', 'ssh_password', 'ssh.password_rejected'),
    ('Permission denied (publickey,gssapi-keyex,gssapi-with-mic).', 'ssh', 'ssh.key_rejected'),
    ('Permission denied, please try again.', 'ssh', 'ssh.denied'),
    ('WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!', 'ssh', 'ssh.host_key'),
    ('Host key verification failed.', 'ssh_password', 'ssh.host_key'),
    # ---- Docker / Podman
    ('Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?', 'docker', 'docker.not_running_daemon'),
    ('permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock', 'docker', 'docker.daemon'),
    ('Error response from daemon: No such container: pg16', 'docker', 'docker.no_container'),
    ('Error: no container with name or ID "pg16" found: no such container', 'podman', 'docker.no_container'),
    ('Error response from daemon: Container 1f2e is not running', 'docker', 'docker.not_running'),
    ('Failed to find required executable "docker" in paths: /usr/bin', 'docker', 'docker.cli_missing'),
    ('Failed to find required executable "podman" in paths: /usr/bin', 'podman', 'docker.cli_missing'),
    ("The command 'docker' could not be found in this WSL 2 distro. We recommend to activate the WSL integration in Docker Desktop settings.", 'docker', 'docker.cli_missing'),
    # ---- Kubernetes
    ('Failed to find required executable "kubectl" in paths', 'kubernetes', 'k8s.kubectl_missing'),
    ('Unable to connect to the server: dial tcp 10.1.1.1:6443: i/o timeout', 'kubernetes', 'k8s.unreachable'),
    ('error: You must be logged in to the server (Unauthorized)', 'kubernetes', 'k8s.auth'),
    ('Error from server (Forbidden): pods "db-0" is forbidden: User "u" cannot create resource "pods/exec"', 'kubernetes', 'k8s.forbidden'),
    ('Error from server (NotFound): pods "db-0" not found', 'kubernetes', 'k8s.no_pod'),
    ('Error from server (NotFound): namespaces "databases" not found', 'kubernetes', 'k8s.namespace'),
    ('error: unable to upgrade connection: container not found ("postgres")', 'kubernetes', 'k8s.container'),
    # ---- privilege (any method, including local)
    ('Incorrect su password', 'ssh', 'priv.su_wrong'),
    ('su: Authentication failure', 'local', 'priv.su_wrong'),
    ('Timeout (12s) waiting for privilege escalation prompt: ', 'docker', 'priv.timeout'),
    ('Missing sudo password', 'ssh', 'priv.missing_password'),
    ('su: user postgres does not exist', 'ssh', 'priv.not_allowed'),
    ('sudo: a terminal is required to read the password', 'local', 'local.become_tty'),
    # ---- the server's own tools
    ('The PostgreSQL client (psql) was not found on db1. Install it', 'ssh', 'host.client_missing'),
    ('No space left on device', 'ssh', 'host.no_space'),
    ('No systemd unit for PostgreSQL was found on db1 (tried: postgresql-16, postgresql).', 'ssh', 'host.service_missing'),
    ('No credential named "old-login". Create it under Credentials first.', 'ssh', 'portal.no_credential'),
    # ---- database
    ('psql: error: connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed: No such file or directory', 'ssh', 'db.not_running'),
    ("ERROR 2002 (HY000): Can't connect to local MySQL server through socket '/var/lib/mysql/mysql.sock' (2)", 'ssh', 'db.not_running'),
    ('psql: error: connection to server at "10.0.0.5", port 5432 failed: Connection refused', 'ssh', 'db.tcp_refused'),
    ('FATAL:  password authentication failed for user "postgres"', 'ssh', 'db.auth'),
    ("ERROR 1045 (28000): Access denied for user 'root'@'localhost' (using password: NO)", 'ssh', 'db.auth'),
    ('FATAL:  role "reporting" does not exist', 'ssh', 'db.role'),
    ('FATAL:  no pg_hba.conf entry for host "10.0.0.9", user "x", database "y"', 'ssh', 'db.hba'),
    ('FATAL:  database "orders" does not exist', 'ssh', 'db.no_database'),
    ('ERROR 1049 (42000): Unknown database \'orders\'', 'ssh', 'db.no_database'),
    ('FATAL:  sorry, too many clients already / remaining connection slots are reserved', 'ssh', 'db.too_many'),
    ('ERROR:  canceling statement due to statement timeout', 'ssh', 'db.timeout'),
    ('ERROR:  cannot execute INSERT in a read-only transaction', 'ssh', 'db.read_only'),
    # ---- portal
    ('The credential store could not be decrypted: the master key is wrong or the file was changed.', 'ssh', 'portal.store_unreadable'),
]


@pytest.mark.parametrize('text,method,code', CASES)
def test_each_failure_is_recognised(text, method, code):
    d = diagnosis.diagnose(text, method)
    assert d is not None, f'no rule matched: {text!r}'
    assert d['code'] == code, f'{text!r} -> {d["code"]}'
    assert d['title'] and d['explanation'] and d['fixes']


def test_every_rule_has_at_least_one_sample():
    covered = {c for _, _, c in CASES}
    missing = {r['code'] for r in diagnosis.all_rules()} - covered
    assert not missing, f'rules without a test sample: {sorted(missing)}'


def test_method_specific_rules_do_not_fire_for_other_methods():
    assert diagnosis.diagnose('Permission denied, please try again.', 'docker') is None
    assert diagnosis.diagnose('No such container: x', 'ssh') is None
    assert diagnosis.diagnose('Error from server (NotFound): pods "db" not found', 'ssh') is None


def test_context_fills_the_examples():
    d = diagnosis.diagnose('ssh: connect to host h port 2200: Connection timed out', 'ssh', {'address': 'db01.example.com', 'port': '2200'})
    assert 'db01.example.com' in d['explanation'] and '2200' in ' '.join(d['fixes'])


def test_unknown_text_and_empty_text_give_nothing():
    assert diagnosis.diagnose('something entirely different', 'ssh') is None
    assert diagnosis.diagnose('', 'ssh') is None and diagnosis.diagnose(None) is None


def test_rules_are_categorised_and_unique():
    rules = diagnosis.all_rules()
    assert len({r['code'] for r in rules}) == len(rules)
    assert {r['category'] for r in rules} <= {'runner', 'network', 'transport', 'privilege', 'host', 'database', 'portal'}
    assert len(rules) >= 45


def test_a_database_failure_is_never_explained_as_an_ssh_login_problem():
    text = 'psql: error: connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed: Permission denied'
    assert diagnosis.diagnose(text, 'ssh')['code'] == 'ssh.denied', 'without a limit the generic SSH rule matches'
    d = diagnosis.diagnose(text, 'ssh', categories=('database', 'privilege', 'host', 'portal'))
    assert d is None or d['category'] in ('database', 'privilege', 'host', 'portal')
