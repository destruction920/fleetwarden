"""
The catalogue of settings a server can carry.

This is the single source of truth for "what can an administrator configure on a
server, what is it called and what does it do". The browser renders its forms from
this list (GET /api/v1/catalog), and the API validates every value against it, so a
new option is one entry here and nothing else.

Each entry is stored on the server under its key.
"""
import re

# type: text | number | path | select | identifier
# scope: 'server' (one server) and/or 'fleet' (default for every server)
SETTINGS = [
    # ---- Connection: how the portal signs in
    {'key': 'ssh_user', 'group': 'Connection', 'label': 'Username',
     'description': 'The account the portal signs in with on the server.',
     'type': 'identifier', 'scope': ['server', 'fleet'], 'methods': ['ssh']},
    {'key': 'ssh_credential', 'group': 'Connection', 'label': 'Saved login',
     'description': 'A saved username and password. Pick one, or create a new one.',
     'type': 'credential', 'kind': 'ssh_password', 'scope': ['server', 'fleet'], 'methods': ['ssh_password']},
    {'key': 'ssh_port', 'group': 'Connection', 'label': 'Port',
     'description': 'The port the server accepts SSH connections on. Usually 22.',
     'type': 'number', 'min': 1, 'max': 65535, 'placeholder': '22', 'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password']},
    {'key': 'ssh_key', 'group': 'Connection', 'label': 'Private key file',
     'description': 'The key file that proves who the portal is: an OpenSSH key (for example id_ed25519) or a PuTTY key (.ppk). If you leave this empty, the portal uses your default SSH key or a running SSH agent.',
     'type': 'path', 'local_file': True, 'scope': ['server', 'fleet'], 'methods': ['ssh']},
    {'key': 'ssh_key_passphrase', 'group': 'Connection', 'label': 'Key passphrase',
     'description': 'Only if the key file is protected with a passphrase. It is stored encrypted and never shown again.',
     'type': 'credential', 'kind': 'privilege_password', 'scope': ['server'], 'methods': ['ssh']},
    {'key': 'namespace', 'group': 'Connection', 'label': 'Namespace',
     'description': 'The Kubernetes namespace that holds the pod. Leave empty to use the current one.',
     'type': 'identifier', 'scope': ['server', 'fleet'], 'methods': ['kubernetes']},
    # ---- Connection: reaching a private network
    {'key': 'ssh_jump', 'group': 'Jump server', 'label': 'Jump server',
     'description': 'Only needed when the server sits on a private network that can be reached only through another machine (a jump server, also called a bastion). Enter it as user@host or user@host:port. Leave empty to connect directly.',
     'type': 'jump', 'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password']},
    {'key': 'ssh_jump_key', 'group': 'Jump server', 'label': 'Jump server key file',
     'description': 'The key file used to sign in to the jump server. Leave empty to use your default SSH key or agent.',
     'type': 'path', 'local_file': True, 'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password']},
    # ---- Connection: permissions
    {'key': 'privilege_method', 'group': 'Permissions', 'label': 'Run database tasks using',
     'description': "Database tasks run as the operating-system account that owns the database. 'sudo' lets the signed-in user do that with its own sudo rights, so no extra password is stored. 'su' switches to that account using its password.",
     'type': 'select', 'default': 'sudo',
     'options': [{'value': 'sudo', 'label': 'sudo'}, {'value': 'su', 'label': 'su'}],
     'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password', 'local', 'docker', 'podman', 'kubernetes']},
    {'key': 'service_account', 'group': 'Permissions', 'label': 'Linux account of the database',
     'description': 'The operating-system (Linux) account on the server that runs the database and owns its files. It is a login of the server itself, not a user inside the database. Leave empty to use the usual one for this engine.',
     'type': 'identifier', 'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password', 'local', 'docker', 'podman', 'kubernetes']},
    {'key': 'control_method', 'group': 'Database', 'label': 'Start and stop with',
     'description': "Automatic: the portal looks at what runs the database. A system service is used when the portal has root or sudo rights; otherwise PostgreSQL is started and stopped with pg_ctl as the database's Linux account, which needs no root. pg_ctl: always pg_ctl (PostgreSQL only). System service: always systemctl (needs root or sudo).",
     'type': 'select', 'default': 'auto',
     'options': [{'value': 'auto', 'label': 'Automatic'}, {'value': 'pg_ctl', 'label': 'pg_ctl (no root needed)'}, {'value': 'systemctl', 'label': 'System service (root or sudo)'}],
     'scope': ['server', 'fleet'], 'methods': ['ssh', 'ssh_password', 'local']},
    # ---- Credentials (stored encrypted; see credstore.py)
    {'key': 'service_credential', 'group': 'Credentials', 'label': 'Account password',
     'description': "The password the chosen method needs. With su: the database account's password. With sudo: the signed-in user's password, and only if sudo asks for one.",
     'type': 'credential', 'kind': 'privilege_password', 'scope': ['server', 'fleet']},
    {'key': 'privilege_credential', 'group': 'Credentials', 'label': 'Administrator (root) password',
     'description': 'Needed only to start, stop or restart the database when tasks run with su. If you leave it empty, the portal asks for it when it is needed.',
     'type': 'credential', 'kind': 'privilege_password', 'scope': ['server', 'fleet']},
    {'key': 'db_host', 'group': 'Database sign-in', 'label': 'Database address',
     'description': 'Optional, usually left empty: the portal then connects to the database at 127.0.0.1 (localhost) on the server. Fill it in only if the database does not accept connections from 127.0.0.1 (for example no 127.0.0.1 rule in pg_hba.conf): enter an address it does accept, such as the IP address of the server itself.',
     'type': 'identifier', 'scope': ['server']},
    {'key': 'reader_credential', 'group': 'Database sign-in', 'label': 'SQL reader user',
     'description': 'A read-only database user (with its password) that the SQL reader signs in with, so queries never run as the administrator. Recommended. Without it, the SQL reader uses the portal\'s own access, still in read-only sessions.',
     'type': 'credential', 'kind': 'database_login', 'scope': ['server', 'fleet']},
    {'key': 'db_credential', 'group': 'Database sign-in', 'label': 'Database password',
     'description': 'Only if the database asks for a password when the portal runs queries. Most servers do not need one.',
     'type': 'credential', 'kind': 'database_login', 'scope': ['server', 'fleet']},
    # ---- Advanced: the portal detects these itself
    {'key': 'port', 'group': 'Database', 'label': 'Database port',
     'description': 'The port this database instance listens on. Filled in from the server; change it only if it is wrong.',
     'type': 'number', 'min': 1, 'max': 65535, 'scope': ['server']},
    {'key': 'service_name', 'group': 'Database', 'label': 'Service name',
     'description': 'Leave empty: the portal finds the service itself. Fill it in only if detection fails.',
     'type': 'identifier', 'scope': ['server']},
    {'key': 'data_dir', 'group': 'Database', 'label': 'Data folder',
     'description': 'The folder that holds this instance\'s data (PGDATA for PostgreSQL). Needed to start and stop it with pg_ctl, and to tell instances apart.',
     'type': 'path', 'scope': ['server']},
    {'key': 'config_file', 'group': 'Detection', 'label': 'Configuration file',
     'description': 'Leave empty to detect it. Fill it in only if detection fails.',
     'type': 'path', 'scope': ['server']},
    {'key': 'client_path', 'group': 'Database', 'label': 'Command-line client',
     'description': 'Leave empty to detect it. Fill it in only if the database client is installed in an unusual place.',
     'type': 'path', 'scope': ['server']},
    {'key': 'admin_user', 'group': 'Database sign-in', 'label': 'Database user',
     'description': 'The database account used to read parameters and run queries. Leave empty to use the standard administrator account.',
     'type': 'identifier', 'scope': ['server', 'fleet']},
    {'key': 'default_database', 'group': 'Database sign-in', 'label': 'Default database',
     'description': 'The database the query editor opens, unless another is chosen.',
     'type': 'identifier', 'scope': ['server', 'fleet']},
]

# How the portal reaches a server.
CONNECTION_METHODS = [
    {'value': 'ssh', 'label': 'SSH',
     'description': 'A Linux server reached over SSH, signing in with a key file or the SSH agent.',
     'address': {'label': 'Host name or IP address', 'placeholder': 'db01.example.com',
                 'hint': 'The address of the server. Leave empty to use the server name.'}},
    {'value': 'ssh_password', 'label': 'SSH with password',
     'description': 'A Linux server reached over SSH, signing in with a saved username and password.',
     'address': {'label': 'Host name or IP address', 'placeholder': 'db01.example.com',
                 'hint': 'The address of the server. Leave empty to use the server name.'}},
    {'value': 'local', 'label': 'This machine',
     'description': 'The database runs on the same machine as the portal. No network login is used.', 'address': None},
    {'value': 'docker', 'label': 'Docker container',
     'description': 'The database runs inside a Docker container on the machine that runs the portal. Needs the Docker command-line tool there.',
     'address': {'label': 'Container name or ID', 'placeholder': 'container name', 'hint': 'As shown by "docker ps".'}},
    {'value': 'podman', 'label': 'Podman container',
     'description': 'The database runs inside a Podman container on the machine that runs the portal.',
     'address': {'label': 'Container name or ID', 'placeholder': 'container name', 'hint': 'As shown by "podman ps".'}},
    {'value': 'kubernetes', 'label': 'Kubernetes pod',
     'description': 'The database runs in a Kubernetes pod. Uses the kubectl configuration of the machine that runs the portal.',
     'address': {'label': 'Pod name', 'placeholder': 'pod name', 'hint': 'As shown by "kubectl get pods".'}},
]
# Offered in the form so people can see what is planned, but not selectable yet.
PLANNED_METHODS = []
METHOD_BY_VALUE = {m['value']: m for m in CONNECTION_METHODS}

BY_KEY = {s['key']: s for s in SETTINGS}
# first-class server fields that are not "settings" but are stored beside them
CORE_VARS = {'engine', 'version', 'address', 'connection'}

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$')
ADDRESS_RE = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9.\-:]{0,251}[A-Za-z0-9])?$')
IDENT_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.@\-]{0,63}$')
VERSION_RE = re.compile(r'^[0-9][0-9A-Za-z.\-]{0,15}$')
PATH_RE = re.compile(r'^(/|~/|[A-Za-z]:[\\/]|\\\\)[^\s\x00-\x1f]*$')
CUSTOM_KEY_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
CUSTOM_VALUE_RE = re.compile(r'^[^\s\x00-\x1f]{1,255}$')
JUMP_RE = re.compile(r'^[A-Za-z0-9_.@\-]+(:[0-9]{1,5})?(,[A-Za-z0-9_.@\-]+(:[0-9]{1,5})?)*$')


class ValidationError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


def validate_setting(key, value):
    """Returns the normalised text to store, or raises ValidationError."""
    spec = BY_KEY.get(key)
    if spec is None:
        raise ValidationError(key, f'Unknown setting "{key}".')
    text = str(value).strip()
    if text == '':
        raise ValidationError(key, f'{spec["label"]} cannot be empty. Remove the setting instead.')
    kind = spec['type']
    if kind == 'number':
        if not text.isdigit() or not spec['min'] <= int(text) <= spec['max']:
            raise ValidationError(key, f'{spec["label"]} must be a number from {spec["min"]} to {spec["max"]}.')
        return str(int(text))
    if kind == 'credential':
        return text   # the API resolves it against the credential store
    if kind == 'jump' and not JUMP_RE.match(text):
        raise ValidationError(key, f'{spec["label"]} looks like user@host or user@host:port (several hops separated by commas, no spaces).')
    if kind == 'identifier' and not IDENT_RE.match(text):
        raise ValidationError(key, f'{spec["label"]} may contain only letters, digits and . _ @ - (no spaces).')
    if kind == 'path' and not PATH_RE.match(text):
        raise ValidationError(key, f'{spec["label"]} must be an absolute path (for example /home/me/key, ~/key or C:/Keys/key) without spaces.')
    if kind == 'select' and text not in {o['value'] for o in spec['options']}:
        raise ValidationError(key, f'{spec["label"]} must be one of: ' + ', '.join(o['value'] for o in spec['options']) + '.')
    return text


def validate_method(value):
    text = str(value).strip()
    if text not in METHOD_BY_VALUE:
        raise ValidationError('connection', 'Connection method must be one of: ' + ', '.join(METHOD_BY_VALUE) + '.')
    return text


def public_methods():
    return {'methods': list(CONNECTION_METHODS), 'planned': PLANNED_METHODS}


def public_catalog():
    return [dict(s) for s in SETTINGS]
