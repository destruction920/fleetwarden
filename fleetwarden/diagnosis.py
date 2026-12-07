"""
Turns raw connection and runtime errors into an explanation and a list of fixes.

Every failure the portal can run into on the way to a database falls somewhere on this
path, and each step has its own failure modes:

    runner      the machine's own tools (the docker / podman / kubectl command-line programs)
    network     can the portal reach the server at all (DNS, routing, firewall, port)
    transport   the SSH / Docker / Podman / Kubernetes layer (keys, passwords, daemons, pods)
    privilege   switching to the database service account or root (su / sudo)
    host        the server's own tools (Python, the database client, the service)
    database    the database refusing or not answering
    portal      the portal's own configuration (credential store, missing inputs)

`diagnose(text, method)` returns the FIRST matching rule, most specific first, so a
precise cause is never hidden behind a generic one. Rules may be limited to some
connection methods. Matching is by substring/regex on the raw error text, which is the
only stable interface the underlying tools offer.
"""
import re
from collections import namedtuple

Rule = namedtuple('Rule', 'code category methods pattern title explanation fixes')

SSH = ('ssh', 'ssh_password')
CONTAINER = ('docker', 'podman')
ALL = None


def _r(code, category, methods, pattern, title, explanation, fixes):
    return Rule(code, category, methods, re.compile(pattern, re.IGNORECASE | re.DOTALL), title, explanation, tuple(fixes))


RULES = [
    # ------------------------------------------------------------------ portal
    _r('portal.store_unreadable', 'portal', ALL, r'credential store could not be decrypted|master key is missing',
       'The credential store cannot be opened',
       'Stored passwords are encrypted, and the key that opens them is missing or does not match the data file.',
       ['Restore master.key (or set FLEETWARDEN_MASTER_KEY to the original key) and restart the portal.',
        'If the key is lost for good, delete the credential store and create the credentials again.']),
    _r('portal.no_credential', 'portal', ALL, r'No credential named',
       'The chosen credential no longer exists', 'A server refers to a stored credential that was deleted or renamed.',
       ['Open the server\'s Properties and pick another credential, or create it again under Credentials.']),

    # ------------------------------------------------------------------ runner
    # --------------------------------------------------------- SSH: jump host
    _r('ssh.jump', 'transport', SSH, r'UNKNOWN port 65535|stdio forwarding failed|ProxyJump|Could not resolve hostname.*bastion|channel \d+: open failed|administratively prohibited|Connection to .* closed by remote host\.\r?\nConnection closed',
       'The jump host could not forward the connection', 'The portal reached the jump host but it could not open a path to {address}.',
       ['Check the jump host setting (user@host:port).', 'On the jump host, make sure SSH forwarding is allowed (AllowTcpForwarding yes) and that it can reach the server.',
        "Without a 'Jump host key file', SSH logs in to the jump host with your default key or agent, not this server's key: set the jump host key file."]),

    # ------------------------------------------------------------ SSH: network
    _r('ssh.dns', 'network', SSH, r'Could not resolve hostname|Name or service not known|nodename nor servname|Temporary failure in name resolution',
       'The server\'s name cannot be resolved', 'DNS does not know the host name {address}.',
       ['Check the host name for a typo, or use the IP address instead.', 'Make sure the machine running the portal can use the right DNS server (VPN connected?).']),
    _r('ssh.no_route', 'network', SSH, r'No route to host|Network is unreachable',
       'There is no network route to the server', 'The machine running the portal has no path to {address}.',
       ['Check that the server is powered on and on a reachable network.', 'Connect the VPN if the server is in a private network.', 'Check routes and firewalls between the portal and the server.']),
    _r('ssh.timeout', 'network', SSH, r'Connection timed out|timed out during banner exchange|Operation timed out|Timeout.{0,30}connect|Connection timeout',
       'The server did not answer in time', 'Packets to {address} port {port} are being dropped or the server is overloaded.',
       ['A firewall is the usual cause: allow TCP {port} from the portal to the server.', 'Check that the server is up and not out of memory or CPU.', 'If a jump host is set, check that it can reach the server.']),
    _r('ssh.refused', 'network', SSH, r'ssh: connect to host[^\n]*Connection refused|via ssh[^\n]*Connection refused',
       'The server refused the connection', 'The machine answered, but nothing is listening on port {port}, so the SSH service is stopped or uses another port.',
       ['Start the SSH service on the server ("sudo systemctl start sshd").', 'Check the SSH port in the connection settings; {port} may be wrong.']),
    _r('ssh.reset', 'network', SSH, r'Connection reset by peer|Connection closed by (remote host|[0-9.]+)|kex_exchange_identification|ssh_exchange_identification|banner exchange|packet_write_wait',
       'The connection was closed during login', 'The server accepted the connection and then dropped it.',
       ['The server may limit simultaneous logins (MaxStartups) or block this address with fail2ban/TCP wrappers - check its SSH log.', 'Try again in a minute; repeated failures can trigger temporary bans.']),

    # ----------------------------------------------------- SSH: authentication
    _r('ssh.key_permissions', 'transport', SSH, r'UNPROTECTED PRIVATE KEY FILE|bad permissions',
       'The private key file is readable by others', 'SSH refuses a key that other accounts on the machine can read.',
       ['Run "chmod 600 <key file>" on the machine that runs the portal (inside WSL on Windows).']),
    _r('ssh.key_missing', 'transport', SSH, r'Identity file .* not accessible|no such identity|Load key .*: (No such file|invalid format)|key_load_public|No such file or directory.*(\.pem|id_rsa|id_ed25519|\.key)',
       'The private key file cannot be read', 'The key file set for this server does not exist at that path, or it is not a private key the portal can read.',
       ['Check the "Private key file" path on the server\'s Properties page, Connection part (use Browse to pick the file).', 'Choose the private key, not the .pub file. OpenSSH keys (id_ed25519, id_rsa), PEM keys and PuTTY keys (.ppk) all work.']),
    _r('ssh.key_passphrase', 'transport', SSH, r'incorrect passphrase|bad passphrase|Enter passphrase|error in libcrypto|passphrase',
       'The key passphrase is missing or wrong', 'The private key file is protected with a passphrase, and the portal was given none, or a different one.',
       ['Enter the passphrase in "Key passphrase" on the server\'s Properties page, right under the key file.', 'If you do not know it, make a new key pair without a passphrase and put its public key on the server.']),
    _r('ssh.too_many', 'transport', SSH, r'Too many authentication failures',
       'SSH gave up after too many keys', 'An SSH agent offered several keys and the server stopped listening.',
       ['Set the exact "Private key file" for this server so only that key is offered.']),
    _r('ssh.password_rejected', 'transport', ('ssh_password',), r'Permission denied|Invalid/incorrect password|Authentication failed|please try again',
       'The server rejected the SSH password', 'The user name or password in the stored SSH login is wrong, or password logins are disabled on the server.',
       ['Check the stored credential: replace the password under Credentials.', 'Make sure the account exists and is not locked.',
        'On the server, "PasswordAuthentication yes" must be set in sshd_config.']),
    _r('ssh.key_rejected', 'transport', SSH, r'Permission denied \((publickey|gssapi|keyboard)',
       'The server rejected the SSH key', 'The key does not match anything the server accepts for user {user}.',
       ['Check the SSH user: the key must be listed in that user\'s ~/.ssh/authorized_keys.', 'Check that the right key file is set for this server.',
        'Check the server\'s SSH log (/var/log/auth.log or journalctl -u sshd) for the exact reason.']),
    _r('ssh.denied', 'transport', SSH, r'Permission denied',
       'The server denied the login', 'The server refused user {user}.',
       ['Check the user name and that the account may log in over SSH (AllowUsers, locked account, expired password).']),
    _r('ssh.host_key', 'transport', SSH, r'REMOTE HOST IDENTIFICATION HAS CHANGED|Host key verification failed',
       'The server\'s SSH identity changed', 'SSH remembers each server\'s fingerprint, and {address} now presents a different one. This can mean the server was rebuilt - or that something is impersonating it.',
       ['If the server was reinstalled, remove the old entry: "ssh-keygen -R {address}" on the machine that runs the portal.', 'If you did not expect a change, do not connect and ask your security team.']),
    # ------------------------------------------------------------------ Docker
    _r('docker.daemon', 'transport', CONTAINER, r'permission denied while trying to connect to the (docker|Docker) (daemon )?socket|Got permission denied',
       'The portal may not use Docker', 'The account running the portal is not allowed to talk to the Docker daemon.',
       ['Add that account to the "docker" group ("sudo usermod -aG docker <user>") and sign in again.']),
    _r('docker.not_running_daemon', 'transport', CONTAINER, r'Cannot connect to the (Docker|Podman) daemon|Is the docker daemon running|Cannot connect to Podman|podman.sock|unable to connect to Podman',
       'The container engine is not running', 'The portal could not reach the container engine.',
       ['Start Docker/Podman on the machine that runs the portal (Docker Desktop, "sudo systemctl start docker", or "systemctl --user start podman.socket").']),
    _r('docker.no_container', 'transport', CONTAINER, r'No such container|no container with (name or ID|the name)|Error: No such object|is not a valid container',
       'The container does not exist', 'No container called {address} was found.',
       ['Check the container name or ID ("docker ps -a" / "podman ps -a").', 'Containers are re-created with new IDs: use the container name rather than the ID.']),
    _r('docker.not_running', 'transport', CONTAINER, r'is not running|Container .* is (stopped|exited|paused)|cannot exec in a (stopped|paused) container',
       'The container is not running', 'The container {address} exists but is stopped.', ['Start it ("docker start {address}"), then try again.']),
    _r('docker.cli_missing', 'runner', CONTAINER, r'docker: (command )?not found|podman: (command )?not found|Failed to find required executable "?(docker|podman)"?|command .?docker.? could not be found|activate the WSL integration|(docker|podman) command not found',
       'The container command-line tool is missing', 'The machine running the portal has no docker/podman command.',
       ['Install Docker or Podman where the portal runs.', 'Windows with WSL: turn on Docker Desktop > Settings > Resources > WSL integration for your distribution, or use the runner container.']),

    # -------------------------------------------------------------- Kubernetes
    _r('k8s.kubectl_missing', 'runner', ('kubernetes',), r'kubectl: (command )?not found|kubectl command not found|Failed to find required executable "?kubectl"?',
       'kubectl is not installed', 'The machine running the portal has no kubectl command.', ['Install kubectl and point it at your cluster (KUBECONFIG).']),
    _r('k8s.unreachable', 'network', ('kubernetes',), r'Unable to connect to the server|connection to the server .* was refused|dial tcp .*: (i/o timeout|connect)|no configuration has been provided',
       'The cluster is not reachable', 'kubectl could not talk to the Kubernetes API server.',
       ['Check the kubectl context ("kubectl config current-context") and that the API server address is reachable (VPN).']),
    _r('k8s.auth', 'transport', ('kubernetes',), r'You must be logged in|Unauthorized|token has expired|exec plugin|error: You must',
       'The cluster rejected the login', 'The kubeconfig credentials are missing or expired.', ['Log in again (for example "aws eks update-kubeconfig", "az aks get-credentials", "oc login").']),
    _r('k8s.forbidden', 'transport', ('kubernetes',), r'Forbidden|cannot (get|create|list) resource|pods/exec is forbidden',
       'The account may not run commands in the pod', 'RBAC does not allow "pods/exec" for this identity.',
       ['Ask the cluster administrator for permission to get pods and create pods/exec in the namespace.']),
    _r('k8s.namespace', 'transport', ('kubernetes',), r'namespaces? "?[^"]*"? not found',
       'The namespace does not exist', 'The Kubernetes namespace setting does not match a namespace.', ['Check the namespace setting for this server.']),
    _r('k8s.no_pod', 'transport', ('kubernetes',), r'pods? "[^"]*" not found|NotFound[^\n]*pods',
       'The pod does not exist', 'No pod called {address} was found in the selected namespace.',
       ['Check the pod name ("kubectl get pods -n <namespace>") and the namespace setting. StatefulSet pods are stable (db-0); Deployment pods change names.']),
    _r('k8s.container', 'transport', ('kubernetes',), r'container not found|container .* is not valid|unable to upgrade connection|container .* in pod .* is waiting to start',
       'The pod\'s container is not ready', 'The pod exists but its container is not running yet or has another name.',
       ['Wait for the pod to become Ready ("kubectl get pod {address}").', 'If the pod has several containers, the first one is used.']),

    # ----------------------------------------------------------- local / generic
    _r('local.become_tty', 'privilege', ALL, r'sudo: (a terminal is required|no tty present)',
       'sudo needs a terminal', 'sudo is configured to require a terminal, which the portal does not have.',
       ['Set "Defaults !requiretty" for the portal\'s account, or use su with a stored password.']),

    # --------------------------------------------------------------- privilege
    _r('priv.su_wrong', 'privilege', ALL, r'Incorrect (su|sudo) password|su: Authentication failure|Authentication failure|Sorry, try again|incorrect password attempts|Authentication token manipulation error',
       'The password for switching accounts was rejected',
       'The portal signs in, then switches to the database account. The password it has for that was refused.',
       ['Type the password again on the server\'s Properties page, in the Permissions section, and save.',
        'With su it is the password of the database account (for example postgres). With sudo it is the password of the user the portal signs in as.']),
    _r('priv.timeout', 'privilege', ALL, r'Timeout \(\d+s\) waiting for (the \S+ password|privilege escalation) prompt|privilege escalation prompt',
       'Switching accounts timed out', 'su/sudo did not ask for a password in time.',
       ['Check that su works for the SSH user ("su - <account>" in a normal session).', 'A slow login shell (heavy .bashrc) can delay the prompt.']),
    _r('priv.missing_password', 'privilege', ALL, r'Missing (sudo|su|become) password|a password is required',
       'A password is needed to switch accounts', 'The server asked for a password to switch to the database account, and the portal has none.',
       ['Type it on the server\'s Properties page, in the Permissions section, and save. You are asked only once.']),
    _r('priv.not_allowed', 'privilege', ALL, r'is not in the sudoers file|not allowed to (execute|run)|may not run sudo|su: user .* does not exist|user does not exist',
       'The account switch is not allowed', 'The login user cannot become the database service account (or the account does not exist).',
       ['Check that the database service account exists on the server (for example postgres, mysql).', 'Allow the SSH user to use su/sudo for it.']),
    # ------------------------------------------------------------ host (tools)
    _r('host.client_missing', 'host', ALL, r'client \([^)]+\) was not found',
       'The database command-line client was not found', 'psql / mysql / mariadb is not installed in a standard location.',
       ['Install the database client tools on the server.', 'Or set "Client program" in the server\'s Advanced settings to its full path.']),
    _r('host.service_missing', 'host', ALL, r'No systemd unit for .{0,60} was found|No (systemd )?service (unit )?(was )?found|Could not find the .* service|Unit .* not found|service unit',
       'The database service was not found', 'No systemd unit for the database was found under the usual names.',
       ['Set "Service name" in the server\'s Advanced settings to the real unit name ("systemctl list-units | grep -i sql").']),
    _r('host.no_space', 'host', ALL, r'No space left on device|Disk quota exceeded',
       'The server is out of disk space', 'The portal could not write a temporary file on the server.', ['Free disk space on /tmp and the database volume.']),

    _r('db.not_running', 'database', ALL, r'No such file or directory.*\.s\.PGSQL|connection to server on socket .*failed: (No such file|Connection refused)|Can\'t connect to local (MySQL|MariaDB) server through socket|server closed the connection unexpectedly|the database system is (starting up|shutting down|in recovery)',
       'The database is not running', 'The server is reachable and the portal got in, but the database does not answer on its socket.',
       ['Start the database from the Start button. If it will not start, check its log for the cause.', 'Parameters can still be read from the configuration file while it is down.']),
    _r('db.tcp_refused', 'database', ALL, r'connection to server at .* failed: Connection refused|Can\'t connect to (MySQL|MariaDB) server on|ERROR 2003|ERROR 2002',
       'The database refused the connection', 'Nothing is listening on the database port.',
       ['Check the "Database port" setting and that the database is running and listens on the expected address.']),
    _r('db.auth', 'database', ALL, r'password authentication failed|Access denied for user|ERROR 1045|FATAL:\s+(Peer|Ident) authentication failed|authentication failed for user',
       'The database rejected the sign-in', 'The database did not accept the account or password the portal used.',
       ['If it says "Peer authentication failed": the database does not trust the local socket for this account. Under Database sign-in choose "A database user and password" (the portal then connects via 127.0.0.1).',
        'Otherwise check the saved database user and password under Database sign-in.']),
    _r('db.role', 'database', ALL, r'role "[^"]+" does not exist|Unknown user|ERROR 1396',
       'The database user does not exist', 'The login names a database account that is not there.', ['Check the "Database login" user name.']),
    _r('db.hba', 'database', ALL, r'no pg_hba\.conf entry|pg_hba\.conf rejects connection|Host .* is not allowed to connect to this (MySQL|MariaDB) server|ERROR 1130',
       'The database\'s access rules do not allow this sign-in', 'pg_hba.conf (PostgreSQL) or the user\'s allowed hosts (MySQL/MariaDB) have no rule for this account from this address.',
       ['If the local socket is blocked ("[local]" in the message): under Database sign-in choose "A database user and password"; the portal then connects via 127.0.0.1.',
        'If 127.0.0.1 is blocked as well: set "Database address" to an address the rules allow, for example the server\'s own IP.',
        'Or add a rule for the portal\'s account (pg_hba.conf, then reload; or GRANT ... @host for MySQL/MariaDB).']),
    _r('db.no_database', 'database', ALL, r'database "[^"]+" does not exist|Unknown database|ERROR 1049',
       'The database does not exist', 'The chosen database name is not on this server.', ['Check the database name, or set "Default database" in the server settings.']),
    _r('db.too_many', 'database', ALL, r'too many connections|remaining connection slots|ERROR 1040',
       'The database has no free connections', 'max_connections is reached.', ['Close idle clients, or raise max_connections (restart required).']),
    _r('db.timeout', 'database', ALL, r'canceling statement due to statement timeout|Query execution was interrupted|maximum statement time exceeded|max_statement_time|ERROR 3024|ERROR 1969',
       'The query took too long', 'The statement hit the time limit set for the query editor.', ['Run it with a longer time limit or make it cheaper (add filters, use EXPLAIN).']),
    _r('db.read_only', 'database', ALL, r'cannot execute .* in a read-only transaction|ERROR 1792|The MySQL server is running with the --read-only option',
       'The statement tried to change data', 'The query editor is read-only on purpose.', ['Use a SELECT / SHOW / EXPLAIN statement.']),
]


_BANNER_RE = re.compile(r'^(TASK|PLAY|RUNNING HANDLER) \[.*$', re.MULTILINE)


class _Safe(dict):
    def __missing__(self, key):
        return '...'


_JUMP_RULE = next(r for r in RULES if r.code == 'ssh.jump')
_JUMP_REINTERPRETED = {'ssh.timeout', 'ssh.reset', 'ssh.refused', 'ssh.no_route', 'ssh.dns'}


def diagnose(text, method=None, context=None, categories=None):
    """The best explanation for `text`, or None. `method` is a connection method value
    (ssh, ssh_password, local, docker, podman, kubernetes); `context` fills the examples.
    `categories` limits the rules to those that can apply to the step that failed (for example a failure after
    the login worked is never explained as a network or login problem)."""
    if not text:
        return None
    text = _BANNER_RE.sub('', text)   # task titles are not evidence of anything
    ctx = _Safe(address='the server', port='22', user='the login user')
    ctx.update({k: v for k, v in (context or {}).items() if v})
    for rule in RULES:
        if rule.methods is not None and method not in rule.methods:
            continue
        if categories and rule.category not in categories:
            continue
        if context and context.get('jump') and rule.code in _JUMP_REINTERPRETED and method in SSH:
            rule = _JUMP_RULE
        if rule.pattern.search(text):
            return {
                'code': rule.code, 'category': rule.category, 'title': rule.title,
                'explanation': rule.explanation.format_map(ctx), 'fixes': [f.format_map(ctx) for f in rule.fixes],
            }
    return None


def all_rules():
    """For documentation and tests."""
    return [{'code': r.code, 'category': r.category, 'methods': list(r.methods) if r.methods else 'all', 'title': r.title} for r in RULES]
