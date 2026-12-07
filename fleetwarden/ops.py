"""
Native operations on a server, built on a Transport (transport/).

Each function takes a connected transport plus a Context (the server, its engine profile and the account
details) and returns plain results or raises OpError with the underlying tool's text, which diagnosis.py
explains. Nothing here knows how the server was reached.
"""
import base64
import csv
import hashlib
import hmac
import io
import ipaddress
import os
import re
import secrets
import subprocess
import time
from typing import NamedTuple, Optional

from . import confparse, credstore, engines, secrets_vault
from .transport import TransportError
from .transport.base import quote


class OpError(Exception):
    """An operation failed on the server. `text` is the tool's own message."""
    def __init__(self, text, stage=None):
        super().__init__(text)
        self.text = text
        self.stage = stage


class Context:
    """What an operation needs to know about the server it runs on."""
    def __init__(self, server):
        self.server = server
        self.profile = engines.get(server['engine']['id'])
        self.settings = {**server['inherited'], **server['settings']}
        self.method = self.settings.get('privilege_method') or 'sudo'
        self.service_user = self.settings.get('service_account') or self.profile['client']['os_user']
        found = server.get('detected') or {}
        self.port = str(self.settings.get('port') or found.get('port') or '')       # typed by hand wins over detected
        self.socket_dir = found.get('socket_dir') or ''
        self.bin_dir = found.get('bin_dir') or ''

    # ------------------------------------------------------------- passwords
    def _stored(self, key):
        name = self.settings.get(key)
        cred = credstore.get_store().reveal(name) if name else None
        return cred['password'] if cred else None

    def service_password(self):
        return self._stored('service_credential') or (secrets_vault.get_password() if secrets_vault.is_set() else None)

    def root_password(self):
        if self.method == 'sudo':            # sudo asks for the signed-in user's own password, whoever it switches to
            return self.service_password()
        return self._stored('privilege_credential') or (secrets_vault.get_root_password() if secrets_vault.is_root_set() else None)

    # ----------------------------------------------------------------- running
    def as_service(self, t, command, timeout=60, stdin=None):
        return t.run_as(self.service_user, command, timeout=timeout, stdin=stdin, method=self.method, password=self.service_password())

    def run_db(self, t, db, timeout=60, stdin=b''):
        """Runs a DbCommand as the service account, giving it its password line and then `stdin`."""
        data = (db.stdin or b'') + (stdin or b'')
        r = self.as_service(t, db.command, timeout=timeout, stdin=data or None)
        r.out = _CLIENT_NOISE.sub('', r.out)            # client warnings are not results
        return r

    def as_root(self, t, command, timeout=60, on_output=None):
        """on_output(line): each line of output as it arrives (a long package installation shows live)."""
        return t.run_as('root', command, timeout=timeout, method=self.method, password=self.root_password(), on_output=on_output)


# -------------------------------------------------------------------- discovery
_CLIENT_SCRIPT = r'''
VER={ver}
OVERRIDE={override}
if [ -n "$OVERRIDE" ]; then echo "$OVERRIDE"; exit 0; fi
for bin in {bins}; do
  for tpl in {dirs}; do
    case "$tpl" in *'{{version}}'*) [ -z "$VER" ] && continue;; esac
    d="${{tpl//\{{version\}}/$VER}}"
    if [ -x "$d/$bin" ]; then echo "$d/$bin"; exit 0; fi
  done
done
for bin in {bins}; do
  p="$(command -v "$bin" 2>/dev/null)" && {{ echo "$p"; exit 0; }}
done
exit 3
'''


def find_client(t, ctx):
    """The database command-line client's path on the server."""
    c = ctx.profile['client']
    script = _CLIENT_SCRIPT.format(
        ver=quote(ctx.server['version'] or ''), override=quote(ctx.settings.get('client_path') or ''),
        bins=' '.join(quote(b) for b in c['binaries']), dirs=' '.join(quote(d) for d in ([ctx.bin_dir] if getattr(ctx, 'bin_dir', '') else []) + c['bin_dirs']))
    r = t.run('bash -s', stdin=script.encode())
    if r.rc != 0 or not r.out.strip():
        raise OpError(f'The {ctx.profile["name"]} client ({" or ".join(c["binaries"])}) was not found on {ctx.server["name"]}. '
                      'Install it, or set the "Client program" setting to its full path.', 'client')
    return r.out.strip().splitlines()[0]


def _paths(t, ctx):
    """(data directory, configuration file) as far as they can be found."""
    version = ctx.server['version'] or ''
    found = ctx.server.get('detected') or {}
    # typed by hand wins; then what the last check found on the server; then the usual places
    data = ctx.settings.get('data_dir') or found.get('data_dir') or ''
    p = ctx.profile['paths']
    # look as the login user first (no password needed); the inside of the data folder is private to the database
    # account, so a file there is only found as that account (when its password is known)
    def exists(flag, path):
        if t.run(f'test {flag} {quote(path)}', timeout=20).rc == 0:
            return True
        try:
            return ctx.as_service(t, f'test {flag} {quote(path)}', timeout=20).rc == 0
        except (OpError, TransportError):
            return False
    if not data:
        for tpl in p['data_dirs']:
            if '{version}' in tpl and not version:
                continue
            d = tpl.replace('{version}', version)
            if exists('-d', d):
                data = d
                break
    conf = ctx.settings.get('config_file') or found.get('config_file') or ''
    if not conf:
        for tpl in p['config_files']:
            if ('{version}' in tpl and not version) or ('{data_dir}' in tpl and not data):
                continue
            f = tpl.replace('{version}', version).replace('{data_dir}', data)
            if exists('-f', f):
                conf = f
                break
    if (not conf or not data) and ctx.profile['family'] == 'postgresql':
        try:                       # last: the running database says where its files are (no check has run yet)
            row = _rows(t, ctx, "SELECT current_setting('data_directory'), current_setting('config_file')", timeout=15)[0]
            data, conf = data or row[0].rstrip('/'), conf or row[1]
        except (OpError, TransportError, IndexError):
            pass
    return data, conf


# ------------------------------------------------------------------ connection test
def connection_stages(t, ctx):
    """Yields (stage, ok, detail) for the four checks, stopping at the first failure."""
    try:
        t.check()
        yield 'reach', True, ''
    except TransportError as exc:
        yield 'reach', False, exc.text
        return
    try:
        r = ctx.as_service(t, 'whoami', timeout=30)
    except TransportError as exc:
        yield 'privilege', False, exc.text
        return
    if r.rc != 0 or r.out.strip() != ctx.service_user:
        yield 'privilege', False, r.text or f'Could not become {ctx.service_user}.'
        return
    yield 'privilege', True, ''
    for stage, fn in (('client', find_client), ('service', find_service)):
        if stage == 'service' and getattr(t, 'name', '') in ('docker', 'podman', 'kubernetes'):
            yield stage, True, ''          # a container has no system service: the container engine runs the database
            continue
        try:
            fn(t, ctx)
            yield stage, True, ''
        except OpError as exc:
            yield stage, False, exc.text
            return


# ---------------------------------------------------------------------- client calls
def _where(ctx):
    """Where the client connects: PostgreSQL through its local socket (no network login needed), on the real port."""
    port = getattr(ctx, 'port', '') or ctx.settings.get('port') or ''
    if ctx.settings.get('db_host'):             # a database address was set: connect there (no socket)
        return _tcp(ctx)
    if ctx.profile['family'] == 'postgresql':
        return ((f'-h {quote(ctx.socket_dir)} ' if getattr(ctx, 'socket_dir', '') else '') + (f'-p {quote(port)}' if port else '')).strip()
    return f'--protocol=tcp -h 127.0.0.1 -P {quote(port)}' if port else ''


def _connect_args(ctx):
    user = ctx.settings.get('admin_user')
    flag = '-U ' if ctx.profile['family'] == 'postgresql' else '-u '
    return ((flag + quote(user) + ' ' if user else '') + _where(ctx)).strip()


def _db_secret(ctx, key='db_credential'):
    """(password, user flag) of the database login credential `key`, or ('', '') when none is set."""
    name = ctx.settings.get(key)
    cred = credstore.get_store().reveal(name) if name else None
    if not cred:
        return '', ''
    user_flag = ('-U ' if ctx.profile['family'] == 'postgresql' else '-u ') + quote(cred['username'])
    return cred['password'] or '', user_flag


# Warnings database clients print on every run; through su's terminal they arrive mixed into the results.
_CLIENT_NOISE = re.compile(r'^(?:WARNING: option --ssl-verify-server-cert is disabled[^\n]*|mysql: \[Warning\] [^\n]*|'
                           r'mariadb: Deprecated program name[^\n]*|mysql: Deprecated program name[^\n]*)\r?\n', re.M)


class DbCommand(NamedTuple):
    """A database client command line and the input it must be given. The database password is never part of
    `command`: the command reads it from the first line of `stdin`, so it never shows in the server's process list."""
    command: str
    stdin: Optional[bytes] = None

    def replace(self, old, new):
        return self._replace(command=self.command.replace(old, new))


def _tcp(ctx):
    """A password login connects over TCP to the server itself: on the local socket PostgreSQL only trusts the
    Linux account of the same name (peer), so a database user with a password must come in through 127.0.0.1."""
    port = getattr(ctx, 'port', '') or ctx.settings.get('port') or str(ctx.profile['default_port'])
    host = ctx.settings.get('db_host') or '127.0.0.1'
    if ctx.profile['family'] == 'postgresql':
        return f'-h {quote(host)} -p {quote(port)}'
    return f'--protocol=tcp -h {quote(host)} -P {quote(port)}'


def _db_command(ctx, client, sql, database, *, readonly_seconds=None, login_key='db_credential', wrapper=''):
    """-> DbCommand running one statement with the right client, flags and (optional) read-only session.
    `login_key` names the database login to use (the SQL reader passes its own read-only user). `wrapper` is put
    in front of the client program (e.g. "timeout 60"). Run it with Context.run_db, which passes the input along.

    With a password login the command first reads the password from its input into the client's own environment
    variable, then execs the client: the password is in no process's command line, only in the environment of
    the client (readable by its own account and root, like a password file)."""
    password, login = _db_secret(ctx, login_key)
    if not login and login_key != 'db_credential':
        password, login = _db_secret(ctx)
    args = (login + ' ' + _tcp(ctx)).strip() if login else _connect_args(ctx)
    head = (wrapper.strip() + ' ') if wrapper.strip() else ''
    if ctx.profile['family'] == 'postgresql':
        var = 'PGPASSWORD'
        # application_name in the server's log and pg_stat_activity: the portal's checks, or the SQL reader's queries
        env = 'env PGAPPNAME=' + ('fleetwarden-sql-reader' if login_key == 'reader_credential' else 'fleetwarden-portal') + ' '
        if readonly_seconds is not None:
            opts = (f'-c default_transaction_read_only=on -c statement_timeout={int(readonly_seconds) * 1000} '
                    '-c idle_in_transaction_session_timeout=10000')
            env += f'PGOPTIONS={quote(opts)} '
        cmd = f'{head}{env}{quote(client)} -X -q -P pager=off {args} -d {quote(database)} --csv -v ON_ERROR_STOP=1 -c {quote(sql)}'
    else:
        var = 'MYSQL_PWD'
        init = 'SET SESSION TRANSACTION READ ONLY'
        if readonly_seconds is not None:
            init += ('; SET SESSION max_statement_time=%d' % readonly_seconds if ctx.profile['id'] == 'mariadb'
                     else '; SET SESSION MAX_EXECUTION_TIME=%d' % (readonly_seconds * 1000))
        cmd = f'{head}{quote(client)} {args} -D {quote(database)} --batch --init-command={quote(init)} -e {quote(sql)}'
    if not login:
        return DbCommand(cmd)                      # local socket / peer login: no password at all
    if '\n' in password or '\r' in password or '\0' in password:
        raise OpError('The database password contains a line break, so it cannot be passed to the server privately. '
                      'Choose a password without line breaks.', 'database')
    read = (f'IFS= read -r {var} || {{ echo "fleetwarden: the database password was not received" >&2; exit 125; }}; '
            f'export {var}; exec ')
    return DbCommand(read + cmd, (password + '\n').encode('utf-8'))


_PG_SETTINGS_SQL = ("SELECT name, setting, coalesce(unit,''), coalesce(category,''), coalesce(short_desc,''), vartype, "
                    "coalesce(array_to_string(enumvals, '|'), ''), coalesce(min_val,''), coalesce(max_val,''), "
                    "context, coalesce(boot_val,''), source, pending_restart "
                    "FROM pg_settings ORDER BY category, name")


# The configuration files as the server would read them now: the last line of each setting, and whether it can be
# applied. A setting that "could not be applied" waits for a restart, even if nobody reloaded since it was saved.
_PG_FILE_SQL = ("SELECT DISTINCT ON (name) name, setting, applied, coalesce(error, '') FROM pg_file_settings "
                "ORDER BY name, seqno DESC")


def _file_pending(t, ctx, client, database, rows):
    """Marks the parameters whose value in the configuration file waits for a restart (pending_restart) and adds
    that value (file_value). Needs the right to read pg_file_settings; without it nothing changes."""
    try:
        r = ctx.run_db(t, _db_command(ctx, client, _PG_FILE_SQL, database).replace(' --csv ', ' --csv -t '), timeout=60)
    except (OpError, TransportError):
        return
    if r.rc != 0:
        return
    waiting = {}
    for rec in csv.reader(io.StringIO(r.out)):
        if len(rec) >= 4 and rec[2] == 'f' and rec[3]:
            waiting[rec[0]] = rec[1]
    for row in rows:
        if row['name'] in waiting:
            row['pending_restart'] = True
            row['file_value'] = waiting[row['name']]


def backup_check(t, ctx):
    """Can backups run the way they will: the server's OWN pg_dump (same folder as the running database, so always
    the right version), run as the SSH login user (no account switch, so its output can stream back unchanged),
    signing in with the database user and password over TCP?
    -> {'tool': {'ok', 'path', 'version', 'detail'}, 'signin': {'ok', 'detail'} | None}"""
    out = {'signin': None}
    client = find_client(t, ctx)
    bin_dir = client.rsplit('/', 1)[0] if '/' in client else ''
    pg_dump = f'{bin_dir}/pg_dump' if bin_dir else 'pg_dump'
    r = t.run(f'{quote(pg_dump)} --version', timeout=20)
    m = re.search(r'(\d+)(?:\.(\d+))?', r.out or '') if r.rc == 0 else None
    server_version = str(ctx.server.get('version') or (ctx.server.get('detected') or {}).get('version') or '')
    s_major = server_version.split('.')[0]
    if not m:
        out['tool'] = {'ok': False, 'path': pg_dump, 'version': None,
                       'detail': f'{pg_dump} could not be run by the login user: {(r.text or "not found").strip()[:200]}'}
    else:
        version = f'{m.group(1)}.{m.group(2) or 0}'
        same = not s_major.isdigit() or m.group(1) == s_major
        out['tool'] = {'ok': same, 'path': pg_dump, 'version': version,
                       'detail': f'{pg_dump} {version}' + (', the same version as the database' if same and s_major.isdigit() else '')
                       + ('' if same else f': PostgreSQL {server_version} needs pg_dump {s_major}. Check "Programs folder" in Properties.')}
    if ctx.settings.get('db_credential'):
        database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
        db = _db_command(ctx, client, 'SELECT current_user', database)
        r = t.run(db.command, timeout=40, stdin=db.stdin)
        who = (r.out.strip().splitlines() or [''])[-1] if r.rc == 0 else ''
        out['signin'] = {'ok': r.rc == 0, 'detail': f'Signed in as {who}, the way a backup will.' if r.rc == 0
                         else re.sub(r'^(psql: error: )', '', r.text.strip())[:400]}
    return out


_MARIADB_VARS_SQL = ("SELECT VARIABLE_NAME, GLOBAL_VALUE, DEFAULT_VALUE, VARIABLE_TYPE, VARIABLE_COMMENT, NUMERIC_MIN_VALUE, "
                     "NUMERIC_MAX_VALUE, ENUM_VALUE_LIST, READ_ONLY FROM information_schema.SYSTEM_VARIABLES "
                     "WHERE VARIABLE_SCOPE <> 'SESSION ONLY' ORDER BY VARIABLE_NAME")
_MYSQL_VARS_SQL = ("SELECT g.VARIABLE_NAME, g.VARIABLE_VALUE, i.MIN_VALUE, i.MAX_VALUE, i.VARIABLE_SOURCE, p.VARIABLE_VALUE "
                   "FROM performance_schema.global_variables g "
                   "LEFT JOIN performance_schema.variables_info i ON i.VARIABLE_NAME = g.VARIABLE_NAME "
                   "LEFT JOIN performance_schema.persisted_variables p ON p.VARIABLE_NAME = g.VARIABLE_NAME ORDER BY 1")


def read_parameters(t, ctx):
    """-> (rows, from_file). Falls back to the configuration file when the database cannot be queried."""
    client = find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    if ctx.profile['family'] == 'postgresql':
        r = ctx.run_db(t, _db_command(ctx, client, _PG_SETTINGS_SQL, database).replace(' --csv ', ' --csv -t '), timeout=90)
        if r.rc == 0:
            rows = confparse.postgres_settings_csv(r.out)
            _file_pending(t, ctx, client, database, rows)
            return rows, False
    else:
        rich = (_MARIADB_VARS_SQL, confparse.mariadb_system_variables) if ctx.profile['id'] == 'mariadb' else (_MYSQL_VARS_SQL, confparse.mysql_variables_info)
        r = ctx.run_db(t, _db_command(ctx, client, rich[0], database).replace(' --batch ', ' --batch --skip-column-names '), timeout=90)
        if r.rc == 0 and r.out.strip():
            return rich[1](r.out), False
        r = ctx.run_db(t, _db_command(ctx, client, 'SHOW GLOBAL VARIABLES', database).replace(' --batch ', ' --batch --skip-column-names '), timeout=90)
        if r.rc == 0:
            return confparse.mysql_variables(r.out), False
    # the database did not answer: read the configuration file instead (works while the server is down)
    reason = r.text
    _, conf = _paths(t, ctx)
    if not conf:
        raise OpError(f'{ctx.profile["name"]} could not be queried on {ctx.server["name"]} ({reason[:200]}) and no configuration file was found '
                      'to fall back on. Set the "Configuration file" setting.')
    try:
        text = t.read_text(conf)
    except TransportError:
        text = ctx.as_service(t, f'cat {quote(conf)}').out
    if ctx.profile['family'] == 'postgresql':
        return confparse.parse_postgresql_conf(text), True

    def include(path, is_dir):
        cmd = f'cat {quote(path)}/*.cnf 2>/dev/null' if is_dir else f'cat {quote(path)} 2>/dev/null'
        return [ctx.as_service(t, cmd).out]
    return confparse.parse_my_cnf(text, include), True


def sign_in_check(t, ctx, as_reader=False):
    """Signs in to the database the way the portal will, and runs SELECT 1. -> (ok, message)"""
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    res = run_query(t, ctx, 'SELECT 1', database, 15, 1, as_reader=as_reader)
    return res['ok'], (res['error'] or '').strip()


READER_NAME_RE = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')


def new_password():
    """A long random password for an account only the portal signs in with."""
    return secrets.token_urlsafe(24)


def scram_verifier(password, iterations=4096):
    """The PostgreSQL SCRAM-SHA-256 verifier of a password (what CREATE ROLE ... PASSWORD stores).
    Sending the verifier instead of the password keeps the password out of process lists and server logs."""
    salt = os.urandom(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode('ascii')  # noqa: E731
    return f'SCRAM-SHA-256${iterations}:{b64(salt)}${b64(hashlib.sha256(client_key).digest())}:{b64(server_key)}'


def create_reader(t, ctx, username, password):
    """Creates a read-only database user for the SQL reader, signed in as the portal's own (administrator) access.
    Never touches an existing user: an existing name is refused. -> list of notes for the person."""
    if not READER_NAME_RE.match(username or ''):
        raise OpError('Use 1-63 lower-case letters, digits or underscores for the user name, starting with a letter or underscore.')
    client = find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    notes = []
    if ctx.profile['family'] == 'postgresql':
        verifier = scram_verifier(password)
        name = '"%s"' % username
        sql = (
            "DO $fleetwarden$ BEGIN "
            f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{username}') THEN "
            f"RAISE EXCEPTION 'A database user named {username} already exists. Choose another name.'; END IF; "
            f"EXECUTE 'CREATE ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD ''{verifier}'''; "
            f"EXECUTE 'ALTER ROLE {name} SET default_transaction_read_only = on'; "
            f"EXECUTE 'GRANT pg_monitor TO {name}'; "
            f"IF current_setting('server_version_num')::int >= 140000 THEN EXECUTE 'GRANT pg_read_all_data TO {name}'; END IF; "
            "END $fleetwarden$; SELECT current_setting('server_version_num')")
        r = ctx.run_db(t, _db_command(ctx, client, sql, database).replace(' --csv ', ' --csv -t '), timeout=60)
        if r.rc != 0:
            raise OpError(re.sub(r'^(psql: error: |ERROR:\s*)', '', r.text.strip()).strip() or 'The user could not be created.')
        version = int((r.out.strip().splitlines() or ['0'])[-1].strip() or 0)
        if version < 140000:
            notes.append('This PostgreSQL is older than 14 and has no pg_read_all_data role: grant SELECT on the tables the SQL reader may read.')
        return notes
    # MySQL / MariaDB: the statement carries the password, so it travels on standard input (through su's terminal
    # with echo off), never on a command line
    hosts = ['localhost', '127.0.0.1'] + ([ctx.settings['db_host']] if ctx.settings.get('db_host') else [])
    pw = password.replace('\\', '\\\\').replace("'", "''")
    who = ', '.join(f"'{username}'@'{h}'" for h in hosts)
    sql = ''.join(f"CREATE USER '{username}'@'{h}' IDENTIFIED BY '{pw}';\n" for h in hosts) + f'GRANT SELECT, SHOW VIEW, PROCESS ON *.* TO {who};\n'
    db = _db_command(ctx, client, 'SELECT 1', database)
    db = db._replace(command=db.command[:db.command.index(' --init-command=')] + ' --batch')
    r = ctx.run_db(t, db, timeout=60, stdin=sql.encode('utf-8'))
    if r.rc != 0:
        text = r.text.strip()
        if re.search(r'ERROR 1396', text):
            text = f'A database user named {username} already exists. Choose another name.'
        raise OpError(text or 'The user could not be created.')
    return notes


def drop_reader(t, ctx, username):
    """Removes a read-only user that create_reader made (the rollback when it cannot be used)."""
    if not READER_NAME_RE.match(username or ''):
        raise OpError('Not a user name the portal creates.')
    client = find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    if ctx.profile['family'] == 'postgresql':
        r = ctx.run_db(t, _db_command(ctx, client, f'DROP ROLE IF EXISTS "{username}"', database), timeout=60)
    else:
        hosts = ['localhost', '127.0.0.1'] + ([ctx.settings['db_host']] if ctx.settings.get('db_host') else [])
        r = _my_sql(t, ctx, 'DROP USER IF EXISTS ' + ', '.join(f"'{username}'@'{h}'" for h in hosts))
    if r.rc != 0:
        raise OpError(re.sub(r'^(psql: error: |ERROR:\s*)', '', r.text.strip()).strip() or 'The user could not be removed.')


def run_query(t, ctx, sql, database, timeout_s, max_rows, as_reader=False):
    """-> {'ok','columns','rows','truncated','error'}. as_reader: sign in as the SQL reader user when one is set."""
    started = time.monotonic()
    result = {'host': ctx.server['name'], 'engine': ctx.profile['id'], 'ok': False, 'columns': [], 'rows': [], 'truncated': False,
              'error': None, 'elapsed_ms': 0}
    try:
        client = find_client(t, ctx)
        cmd = _db_command(ctx, client, sql, database, readonly_seconds=timeout_s, login_key='reader_credential' if as_reader else 'db_credential',
                          wrapper=f'timeout {int(timeout_s) + 30}')
        r = ctx.run_db(t, cmd, timeout=int(timeout_s) + 45)
        if r.rc != 0:
            result['error'] = re.sub(r'^(psql: error: |ERROR:\s*)', '', r.text.strip()).strip() or f'client exited with code {r.rc}'
        else:
            if ctx.profile['family'] == 'postgresql':
                cols, rows = confparse.csv_result(r.out)
            else:
                cols, rows = confparse.mysql_batch_rows(r.out)
            if len(rows) > max_rows:
                rows, result['truncated'] = rows[:max_rows], True
            result.update(ok=True, columns=cols, rows=rows)
    except (OpError, TransportError) as exc:
        result['error'] = exc.text
    result['elapsed_ms'] = int((time.monotonic() - started) * 1000)
    return result


# ------------------------------------------------------------------- service control
#
# Starting and stopping works on what really runs the database, found from the running process:
#   * a system service (systemd unit) whose main process IS the database: systemctl, which needs root or sudo;
#   * a PostgreSQL cluster started by hand: pg_ctl as the database account, no root needed.
# When a unit runs it but the portal has no root rights, PostgreSQL falls back to pg_ctl (and says so).
# Whatever is used, the result is checked on the database process itself, never only on what a tool reports.

_PG_NAMES = ('postgres', 'postmaster')
_MY_NAMES = ('mysqld', 'mariadbd')


def _processes(t):
    """[(pid, ppid, name, args)] of every process on the server (read-only, needs no rights)."""
    return _parse_processes(t.run('ps -eo pid=,ppid=,stat=,comm=,args= 2>/dev/null', timeout=20).out)


def _parse_processes(text):
    out = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4 and parts[0].isdigit() and parts[1].isdigit() and not parts[2].startswith('Z'):   # a finished process is not running
            out.append((int(parts[0]), int(parts[1]), parts[3], parts[4] if len(parts) > 4 else parts[3]))
    return out


def _data_dir_of(args):
    m = re.search(r'(?:^|\s)-D\s*(\S+)|--datadir=(\S+)', args)
    return (m.group(1) or m.group(2)).rstrip('/') if m else ''


class Ambiguous(OpError):
    """Several database instances run on the server and this entry does not say which one it is."""
    def __init__(self, instances):
        ports = ', '.join(i['port'] or '?' for i in instances)
        super().__init__(f'{len(instances)} database instances run on this server (ports {ports}). Choose which one this entry is: '
                         'on the Overview page, or set its port or data folder under Advanced. Nothing was changed.', 'service')
        self.instances = instances


def instances(t, ctx, can_read=None):
    """Every database instance running on the server: [{'pid', 'data_dir', 'port', 'socket_dir', 'bin_dir', 'args'}].
    Port and data folder come from the command line; what it does not say is read from the instance's own
    postmaster.pid as the database account, when its password is available (`can_read`)."""
    if can_read is None:
        can_read = ctx.method == 'sudo' or bool(ctx.service_password())

    def mains_of(procs):
        if ctx.profile['family'] == 'postgresql':
            pg = {p[0] for p in procs if p[2] in _PG_NAMES}
            return [p for p in procs if p[2] in _PG_NAMES and p[1] not in pg]        # a postmaster is not a child of another postgres
        return [p for p in procs if p[2] in _MY_NAMES and p[1] not in {q[0] for q in procs if q[2] in _MY_NAMES}]
    mains = mains_of(_processes(t))
    if not mains and can_read:
        # servers hardened with hidepid show a user only its own processes: the database account sees the database
        try:
            r = ctx.as_service(t, 'ps -eo pid=,ppid=,stat=,comm=,args= 2>/dev/null', timeout=20)
            mains = mains_of(_parse_processes(r.out))
        except TransportError:
            pass
    out = []
    for pid, _ppid, _name, args in mains:
        exe = (args.split() or [''])[0]
        out.append({'pid': pid, 'data_dir': _data_dir_of(args), 'port': _port_in(args), 'socket_dir': '',
                    'bin_dir': exe.rsplit('/', 1)[0] if exe.startswith('/') else '', 'args': args})
    missing = [i for i in out if not i['data_dir'] or not i['port']]
    if missing and can_read and ctx.profile['family'] != 'postgresql':
        # mysqld / mariadbd change into their data folder when they start: its working directory says where it is
        try:
            r = ctx.as_service(t, ' '.join(f'echo "{i["pid"]}|$(readlink /proc/{i["pid"]}/cwd 2>/dev/null)";' for i in missing), timeout=20)
            for line in r.out.splitlines():
                parts = line.strip().split('|')
                if len(parts) == 2 and parts[0].isdigit() and parts[1].startswith('/'):
                    inst = next((i for i in out if i['pid'] == int(parts[0])), None)
                    if inst and not inst['data_dir']:
                        inst['data_dir'] = parts[1].rstrip('/')
        except TransportError:
            pass
    if missing and can_read and ctx.profile['family'] == 'postgresql':
        script = ' '.join(f'p={i["pid"]}; d=$(readlink /proc/$p/cwd 2>/dev/null); echo "$p|$d|$(sed -n 4p "$d/postmaster.pid" 2>/dev/null)|$(sed -n 5p "$d/postmaster.pid" 2>/dev/null)";'
                          for i in missing)
        try:
            r = ctx.as_service(t, script, timeout=30)
            for line in r.out.splitlines():
                parts = line.strip().split('|')
                if len(parts) == 4 and parts[0].isdigit():
                    inst = next((i for i in out if i['pid'] == int(parts[0])), None)
                    if inst:
                        inst['data_dir'] = inst['data_dir'] or parts[1].rstrip('/')
                        inst['port'] = inst['port'] or parts[2].strip()
                        inst['socket_dir'] = parts[3].strip().split(',')[0]
        except TransportError:
            pass
    if ctx.profile['family'] == 'postgresql':
        socks = _sockets(t)
        if len(out) == 1 and not out[0]['port'] and len(socks) == 1:      # one instance, one socket: they belong together
            out[0]['port'] = next(iter(socks))
        for i in out:
            if i['port'] and not i['socket_dir'] and i['port'] in socks:
                i['socket_dir'] = socks[i['port']]
    return out


def choose_instance(found, data_dir='', port=''):
    """The instance this server entry means: by data folder, else by port, else the only one. None when it is not
    running. Raises Ambiguous when several run and nothing says which."""
    data_dir, port = (data_dir or '').rstrip('/'), str(port or '')
    if data_dir:
        match = [i for i in found if i['data_dir'] == data_dir]
        if match or all(i['data_dir'] for i in found):
            return match[0] if match else None
    if port:
        match = [i for i in found if i['port'] == port]
        if match or all(i['port'] for i in found):
            return match[0] if match else None
    if len(found) <= 1:
        return found[0] if found else None
    raise Ambiguous(found)


def _same_dir(t, a, b):
    """The same folder, also when one of the two paths is a link to the other."""
    a, b = (a or '').rstrip('/'), (b or '').rstrip('/')
    if a == b:
        return True
    try:
        r = t.run(f'readlink -f {quote(a)}; readlink -f {quote(b)}', timeout=15)
    except TransportError:
        return False
    seen = [x.strip().rstrip('/') for x in r.out.splitlines() if x.strip()]
    return len(seen) == 2 and seen[0] == seen[1]


def other_cluster(t, ctx, answered_dir, answered_version=''):
    """None when the database that answers for this entry is the entry's own cluster (its data folder, when one is
    saved). Otherwise what to tell the user: e.g. two clusters (16 and 17) set to the same port, 17 holds the port,
    and this entry is the 16 one, which is not running."""
    want = (ctx.settings.get('data_dir') or '').rstrip('/')
    if not want or not answered_dir or _same_dir(t, want, answered_dir):
        return None
    name, version = ctx.profile['name'], str(ctx.server.get('version') or '')
    port = ctx.port or ctx.settings.get('port') or ''
    return (f'This entry\'s {name}{" " + version if version else ""} cluster (data folder {want}) is not running: '
            f'{"port " + str(port) if port else "its port"} is answered by another cluster '
            f'({name + " " + answered_version.split()[0].split("-")[0] + ", " if answered_version.strip() else ""}data folder {answered_dir.rstrip("/")}). '
            'Free the port and start this cluster on the server, or make this entry the other cluster.')


def database_instance(t, ctx, data_dir=''):
    """This server's running database instance (see instances()), or None when it is not running.
    Raises Ambiguous when several instances run and the entry does not say which one it is."""
    return choose_instance(instances(t, ctx), data_dir or ctx.settings.get('data_dir') or '', ctx.settings.get('port') or '')


def database_process(t, ctx, data_dir=''):
    """(pid, args) of this server's database main process, or (None, '') when it is not running."""
    inst = database_instance(t, ctx, data_dir)
    return (inst['pid'], inst['args']) if inst else (None, '')


def _unit_main_pid(t, unit):
    r = t.run(f'systemctl show -p MainPID --value {quote(unit)} 2>/dev/null', timeout=20)
    out = r.out.strip()
    return int(out) if r.rc == 0 and out.isdigit() else 0


_RUNS_PG = re.compile(r'(^|/)(postgres|postmaster|pg_ctl|pg_ctlcluster|patroni)$')
_RUNS_MY = re.compile(r'(^|/)(mysqld|mysqld_safe|mariadbd|mariadbd-safe|mysqld_multi)$')


def _runs_database(t, ctx, unit):
    """True when the unit's start command is the database server itself (or pg_ctl / Patroni)."""
    text = t.run(f'systemctl cat {quote(unit)} 2>/dev/null', timeout=20).out
    starts = [line.split('=', 1)[1].strip().lstrip('-@+!:') for line in text.splitlines() if line.strip().startswith('ExecStart=')]
    pattern = _RUNS_PG if ctx.profile['family'] == 'postgresql' else _RUNS_MY
    return any(pattern.search((s.split() or [''])[0]) for s in starts)


def database_services(t, ctx):
    """The system services on the server that run this engine's database: [{'name', 'active', 'enabled', 'data_dir', 'port'}]."""
    out, seen = [], set()
    for u in _unit_candidates(t, ctx):
        if t.run(f'systemctl cat {quote(u)} >/dev/null 2>&1').rc != 0 or not _runs_database(t, ctx, u):
            continue
        # one service under several names (RHEL: mysql and mysqld are aliases of mariadb): keep its real name once
        real = t.run(f'systemctl show -p Id --value {quote(u)} 2>/dev/null', timeout=20).out.strip()
        if real.endswith('.service'):
            u = real.removesuffix('.service')
        if u in seen:
            continue
        seen.add(u)
        hints = _unit_hints(t, u)
        out.append({'name': u, 'active': t.run(f'systemctl is-active {quote(u)} 2>/dev/null').out.strip() == 'active',
                    'enabled': t.run(f'systemctl is-enabled {quote(u)} 2>/dev/null').out.strip() in ('enabled', 'enabled-runtime', 'alias'),
                    'data_dir': hints['data_dir'], 'port': hints['port']})
    return out


def _unit_candidates(t, ctx):
    version = ctx.server['version'] or ''
    names = [tpl.replace('{version}', version) for tpl in ctx.profile['service']['unit_candidates'] if version or '{version}' not in tpl]
    r = t.run('systemctl list-units --type=service --all --no-legend --plain 2>/dev/null', timeout=20)
    pattern = 'postgres|patroni' if ctx.profile['family'] == 'postgresql' else 'mysql|maria'
    for line in r.out.splitlines():
        name = (line.split() or [''])[0].removesuffix('.service')
        if re.search(pattern, name, re.I) and name not in names:
            names.append(name)
    return names


def find_service_plan(t, ctx):
    """How to control this database: {'pid', 'data_dir', 'unit', 'how'} where how is 'systemctl' or 'pg_ctl'."""
    data_dir = ctx.settings.get('data_dir') or (ctx.server.get('detected') or {}).get('data_dir') or ''
    inst = database_instance(t, ctx, data_dir)
    pid = inst['pid'] if inst else None
    if inst:
        data_dir = data_dir or inst['data_dir']
        ctx.port = ctx.port or inst['port']
        ctx.socket_dir = getattr(ctx, 'socket_dir', '') or inst['socket_dir']
    if pid and not data_dir:                     # last resort: ask the running database where its data is
        try:
            data_dir = (_rows(t, ctx, "SELECT current_setting('data_directory')" if ctx.profile['family'] == 'postgresql' else 'SELECT @@datadir', timeout=15)[0][0] or '').rstrip('/')
        except (OpError, TransportError, IndexError):
            pass
    override = ctx.settings.get('service_name')
    unit = None
    if pid:
        candidates = ([override] if override else []) + _unit_candidates(t, ctx)
        unit = next((u for u in candidates if _unit_main_pid(t, u) == pid), None)
        if unit is None:
            owner = t.run(f'ps -o unit= -p {pid} 2>/dev/null', timeout=20).out.strip()
            unit = owner.removesuffix('.service') if owner.endswith('.service') else None
    elif override:                           # not running, but the entry names its service
        unit = override
    else:                                    # not running: the enabled database service for this data folder, if there is one
        services = [s for s in database_services(t, ctx) if s['enabled']]
        same = [s for s in services if data_dir and s['data_dir'] and s['data_dir'] == data_dir.rstrip('/')]
        pick = same or ([s for s in services if not s['data_dir'] or not data_dir] if len(services) == 1 else [])
        unit = pick[0]['name'] if pick else None
    if not data_dir and ctx.profile['family'] == 'postgresql':
        data_dir = _paths(t, ctx)[0]
    return {'pid': pid, 'data_dir': data_dir, 'unit': unit, 'how': 'systemctl' if unit else 'pg_ctl'}


def find_service(t, ctx):
    """The system service that runs the database, or a description of how it runs. Raises OpError when nothing is found."""
    plan = find_service_plan(t, ctx)
    if plan['unit']:
        return plan['unit']
    if ctx.profile['family'] == 'postgresql' and plan['data_dir']:
        return f'started by hand (pg_ctl, {plan["data_dir"]})'
    raise OpError(f'No system service for {ctx.profile["name"]} was found on {ctx.server["name"]}, and the database is not running. '
                  'Set the "Service name" setting under Advanced.', 'service')


def _pg_ctl(t, ctx, args_text, pid_args=''):
    """The pg_ctl program that belongs to the running (or installed) PostgreSQL."""
    first = (pid_args.split() or [''])[0]
    tries = [first.rsplit('/', 1)[0] + '/pg_ctl'] if first.startswith('/') else []
    try:
        tries.append(find_client(t, ctx).rsplit('/', 1)[0] + '/pg_ctl')
    except (OpError, TransportError):
        pass
    version = ctx.server['version'] or ''
    tries += [d.replace('{version}', version) + '/pg_ctl' for d in ctx.profile['client']['bin_dirs'] if version or '{version}' not in d]
    script = 'for p in ' + ' '.join(quote(x) for x in tries) + ' /usr/lib/postgresql/*/bin/pg_ctl /usr/pgsql-*/bin/pg_ctl; do [ -x "$p" ] && { echo "$p"; exit 0; }; done; command -v pg_ctl'
    found = t.run(script, timeout=20).out.strip().splitlines()
    if not found:
        raise OpError(f'pg_ctl was not found on {ctx.server["name"]}, so PostgreSQL cannot be started or stopped without the system service.', 'service')
    return found[0]


def _start_options(t, ctx, data_dir):
    """The server options an instance last ran with (postgresql.opts, without the program and data folder), so it
    starts again the same way, on the same port. The entry's own port is added when the file does not set one."""
    import shlex
    r = ctx.as_service(t, f'cat {quote(data_dir.rstrip("/") + "/postmaster.opts")} 2>/dev/null', timeout=20)
    try:
        words = shlex.split(r.out.strip())[1:] if r.rc == 0 and r.out.strip() else []
    except ValueError:
        words = []
    keep, skip = [], False
    for w in words:
        if skip:
            skip = False
            continue
        if w == '-D':
            skip = True
            continue
        if w.startswith('-D'):
            continue
        keep.append(w)
    if ctx.port and not _port_in(' '.join(keep)):
        keep += ['-p', ctx.port]
    return ' '.join(shlex.quote(w) for w in keep)


def _has_root(ctx):
    return ctx.method == 'sudo' or bool(ctx.root_password())


def _wait_for_process(t, ctx, data_dir, want_running, timeout, log, old_pid=None):
    deadline = time.monotonic() + timeout
    while True:
        # the same choice as everywhere else: by data folder when the process shows it, else by port, else the only
        # one (RHEL's mysqld carries a file capability, so the kernel hides its working folder even from its owner)
        try:
            inst = choose_instance(instances(t, ctx), data_dir, ctx.settings.get('port') or '')
        except Ambiguous:
            inst = None
        pid = inst['pid'] if inst else None
        running = pid is not None and pid != old_pid
        if running == want_running:
            return pid
        if time.monotonic() > deadline:
            return pid if want_running else pid
        time.sleep(2)


def _my_admin(t, ctx):
    """The server's own admin program (mariadb-admin on MariaDB, mysqladmin on MySQL), next to its client."""
    client = find_client(t, ctx)
    folder = client.rsplit('/', 1)[0]
    for name in (('mariadb-admin', 'mysqladmin') if ctx.profile['id'] == 'mariadb' else ('mysqladmin',)):
        if t.run(f'test -x {quote(folder + "/" + name)}', timeout=15).rc == 0:
            return folder + '/' + name
    raise OpError(f'mysqladmin was not found next to {client}.')


def _my_control(t, ctx, action, pid, data_dir, unit, log):
    """Stop / start / restart a MySQL or MariaDB server that no system service runs (or without root):
    stop  - `mysqladmin shutdown`, signed in with the database user (no Linux rights needed);
    start - the server program as the database account, detached from the session, with the options it last ran
            with (or none: it then reads its configuration file like a normal start)."""
    log(f'Managed by: {"mysqladmin and the server program" if not unit else "directly"} as {ctx.service_user}'
        + ('' if unit else ' (no system service runs it)'))
    if action in ('stop', 'restart') and pid:
        admin = _my_admin(t, ctx)
        db = _db_command(ctx, admin, 'shutdown', ctx.settings.get('default_database') or ctx.profile['client']['default_database'])
        cmd = db.command.split(' -D ')[0] + ' shutdown' if ' -D ' in db.command else db.command
        r = ctx.run_db(t, db._replace(command=cmd), timeout=ctx.profile['service']['stop_timeout_seconds'] + 30)
        if r.rc != 0:
            raise OpError((r.text or '').strip()[:800] or f'mysqladmin shutdown failed (exit code {r.rc}).')
        log('Ran: mysqladmin shutdown')
        gone = _wait_for_process(t, ctx, data_dir, False, 120, log)
        if gone is not None:
            raise OpError(f'The server is still running (process {gone}) after mysqladmin shutdown.')
    if action in ('start', 'restart'):
        known = next((i for i in ((ctx.server.get('detected') or {}).get('instances') or []) if i.get('data_dir') == (data_dir or '').rstrip('/')), {})
        args = (ctx.server.get('detected') or {}).get('args') or ''
        if not args:
            # where the server program lives: Debian/Ubuntu /usr/sbin, RHEL family /usr/libexec, tarballs .../bin
            folders = [f for f in (known.get('bin_dir'), ctx.bin_dir, '/usr/sbin', '/usr/libexec', '/usr/bin', '/usr/local/mysql/bin') if f]
            names = ('mariadbd', 'mysqld') if ctx.profile['id'] == 'mariadb' else ('mysqld',)
            tries = [f'{f}/{n}' for f in dict.fromkeys(folders) for n in names]
            args = next((p for p in tries if t.run(f'test -x {quote(p)}', timeout=15).rc == 0), tries[0])
        if not args.split()[0].startswith('/'):
            raise OpError('How this server is started is not known. Set the "Programs folder" on the Properties page.')
        line = f'cd / && setsid nohup {args} </dev/null >/dev/null 2>&1 & sleep 1'
        r = ctx.as_service(t, line, timeout=60)
        if r.rc != 0:
            raise OpError((r.text or '').strip()[:800] or 'The server program could not be started.')
        log(f'Ran: {args.split()[0].rsplit("/", 1)[-1]} (detached) as {ctx.service_user}')


def _my_wait_ready(t, ctx, timeout, log):
    """A MySQL / MariaDB process is there before it takes connections (recovery, buffer pool): wait until
    `mysqladmin ping` answers, so "started" means clients can connect."""
    try:
        admin = _my_admin(t, ctx)
    except (OpError, TransportError):
        return
    db = _db_command(ctx, admin, 'ping', ctx.settings.get('default_database') or ctx.profile['client']['default_database'])
    cmd = db.command.split(' -D ')[0] + ' ping' if ' -D ' in db.command else db.command
    deadline = time.monotonic() + max(30, min(int(timeout or 120), 600))
    while True:
        r = ctx.run_db(t, db._replace(command=cmd), timeout=30)
        if r.rc == 0:
            log('The server accepts connections.')
            return
        if time.monotonic() > deadline:
            log('The server process runs but does not accept connections yet: ' + ((r.text or '').strip()[:200] or f'exit code {r.rc}'))
            return
        time.sleep(2)


def control(t, ctx, action, log):
    """start / stop / restart / reload the database, then prove on the database process that it happened."""
    prof = ctx.profile['service']
    pg = ctx.profile['family'] == 'postgresql'
    if action == 'reload' and not prof.get('reload'):
        raise OpError(f'{ctx.profile["name"]} has no reload: restart it to apply configuration changes.')
    if t.name in ('docker', 'podman', 'kubernetes'):
        raise OpError('A container has no service manager. Start, stop or restart the container itself with its own tools.')
    plan = find_service_plan(t, ctx)
    pid, data_dir, unit = plan['pid'], plan['data_dir'], plan['unit']
    log(f'Database: {"running, process " + str(pid) if pid else "not running"}' + (f' (data folder {data_dir})' if data_dir else ''))
    choice = ctx.settings.get('control_method') or 'auto'
    how = 'systemctl' if unit else 'pg_ctl'
    if choice == 'pg_ctl':
        how = 'pg_ctl'
    elif choice == 'systemctl':
        if not unit:
            raise OpError(f'No system service runs {ctx.profile["name"]} on {ctx.server["name"]}. Choose "Automatic" or "pg_ctl" under Advanced.', 'service')
        how = 'systemctl'
    elif unit and not _has_root(ctx):
        log((f'Run by the system service {unit}' if pid else f'A system service {unit} exists')
            + f', but the portal has no root or sudo rights: {"using pg_ctl" if pg else "stopping and starting it directly"} as {ctx.service_user} instead.')
        how = 'pg_ctl'
    if how == 'pg_ctl' and not pg:
        how = 'daemon'                       # MySQL / MariaDB: mysqladmin shutdown, and the server program started detached
    if action == 'stop' and not pid:
        log('The database is already stopped.')
        return 'inactive'
    if action == 'start' and pid:
        log('The database is already running.')
        return 'active'
    if not pid and data_dir:
        other = next((i for i in instances(t, ctx) if i['data_dir'] == data_dir.rstrip('/')), None)
        if other:
            raise OpError(f'The data folder {data_dir} belongs to another instance that is running (port {other["port"] or "?"}). '
                          'Set this entry\'s own data folder under Advanced. Nothing was changed.', 'service')
    if action == 'reload' and not pid:
        raise OpError('The database is not running, so there is nothing to reload. Start it instead.')
    timeout = prof['stop_timeout_seconds'] if action in ('stop', 'restart') else prof['start_timeout_seconds']

    if how == 'daemon':
        _my_control(t, ctx, action, pid, data_dir, unit, log)
    elif how == 'systemctl':
        log(f'Managed by: system service {unit}')
        r = ctx.as_root(t, f'systemctl {action} {quote(unit)}', timeout=min(timeout, 600) + 30)
        if r.rc != 0:
            raise OpError(r.text or f'systemctl {action} {unit} failed (exit code {r.rc}).')
        log(f'Ran: systemctl {action} {unit}')
    else:
        if not data_dir:
            raise OpError('The data folder of the database was not found, so pg_ctl cannot be used. Set "Data folder" on the server\'s Properties page.', 'service')
        exe = _pg_ctl(t, ctx, '', (database_instance(t, ctx, data_dir) or {}).get('args', ''))
        log(f'Managed by: pg_ctl as {ctx.service_user}' + ('' if unit else ' (the database was started by hand, not by a system service)'))
        opts = _start_options(t, ctx, data_dir) if action == 'start' else ''
        cmd = {'stop': f'{quote(exe)} -D {quote(data_dir)} stop -m fast -w -t {timeout}',
               'start': f'{quote(exe)} -D {quote(data_dir)} start -w -t {timeout} -l /dev/null' + (f' -o {quote(opts)}' if opts else ''),
               'restart': f'{quote(exe)} -D {quote(data_dir)} restart -m fast -w -t {timeout} -l /dev/null',
               'reload': f'{quote(exe)} -D {quote(data_dir)} reload'}[action]
        r = ctx.as_service(t, cmd + ' </dev/null', timeout=timeout + 60)
        if r.rc != 0:
            raise OpError((r.text.strip() or f'pg_ctl {action} failed (exit code {r.rc}).') + ' See the Logs page for the database\'s own messages.')
        log(f'Ran: pg_ctl {action}')

    # the proof: look at the database process itself
    if action == 'reload':
        log('Done: the configuration was re-read.')
        return 'active'
    want_running = action != 'stop'
    now = _wait_for_process(t, ctx, data_dir, want_running, 30 if how == 'pg_ctl' else min(timeout, 600), log, old_pid=pid if action == 'restart' else None)
    if want_running and now is None:
        raise OpError(f'The database did not start. {"systemctl" if how == "systemctl" else "pg_ctl"} finished, but no database process is running. '
                      'See the Logs page for the reason.')
    if not want_running and now is not None:
        raise OpError(f'The database is still running (process {now}). '
                      + (f'The system service {unit} reported success but does not control this database. ' if how == 'systemctl' else '')
                      + 'Nothing was stopped.')
    if action == 'restart' and now == pid:
        raise OpError(f'The database was not restarted: the same process ({pid}) is still running.')
    if want_running and not pg:
        _my_wait_ready(t, ctx, prof['start_timeout_seconds'], log)
    log(f'Done: the database is {"running (process " + str(now) + ")" if want_running else "stopped"}.')
    return 'active' if want_running else 'inactive'


def service_state(t, ctx):
    plan = find_service_plan(t, ctx)
    return (plan['unit'] or 'pg_ctl'), ('active' if plan['pid'] else 'inactive')


# ------------------------------------------------------------- parameter editing
def _apply_pg_conf(text, params):
    """postgresql.conf text with each parameter set: replaces the active or commented line, else appends."""
    lines = text.split(chr(10))
    for name, value in params.items():
        new = "%s = '%s'" % (name, str(value).replace("'", "''"))
        pattern = re.compile(r'^#?\s*' + re.escape(name) + r'\s*=')
        for i in range(len(lines) - 1, -1, -1):
            if pattern.match(lines[i]):
                lines[i] = new
                break
        else:
            if lines and lines[-1] == '':
                lines.insert(len(lines) - 1, new)
            else:
                lines.append(new)
    return chr(10).join(lines)


def _stage(t, data):
    """Uploads bytes to a temp file the service account can read; returns its path. mktemp creates the file with a
    random name, exclusively and owned by the login, so another local user cannot plant it (or a link) in advance and
    swap what a later root command copies from it."""
    r = t.run('mktemp /tmp/fleetwarden.XXXXXXXXXX', timeout=20)
    lines = (r.out or '').strip().splitlines() if r.rc == 0 else []
    path = lines[-1].strip() if lines else ''
    if not re.fullmatch(r'/tmp/fleetwarden\.[A-Za-z0-9]{10}', path):  # nosec B108 - checks the name mktemp made
        raise OpError(f'Could not create a temporary file on the server: {(r.text or "").strip()[:200]}')
    t.put(path, data, 0o644)
    return path


def _my_literal(value):
    """A value as MySQL / MariaDB take it in SET: numbers and ON/OFF as they are, anything else as a quoted string."""
    v = str(value).strip()
    m = re.fullmatch(r'(\d+)\s*([KMGkmg])', v)               # 8M in a config file; SET wants the number of bytes
    if m:
        return str(int(m.group(1)) * 1024 ** ('KMG'.index(m.group(2).upper()) + 1))
    if re.fullmatch(r'-?\d+(\.\d+)?|ON|OFF|on|off|TRUE|FALSE|true|false|DEFAULT', v):
        return v
    return "'" + v.replace('\\', '\\\\').replace("'", "''") + "'"


def _my_sql(t, ctx, sql):
    """Runs one statement that changes something (not in a read-only session) with the server's own client."""
    client = find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    db = _db_command(ctx, client, sql, database)
    return ctx.run_db(t, db._replace(command=re.sub(r" --init-command=('[^']*'|\S+)", '', db.command)), timeout=60)


_PORTAL_BLOCK = ('# --- settings changed with FleetWarden (kept together here) ---', '# --- end of the FleetWarden settings ---')
# written before the rename to FleetWarden: still read, and replaced by the block above on the next change
_OLD_BLOCKS = (('# --- settings changed with the DB Fleet Portal (kept together here) ---', '# --- end of the DB Fleet Portal settings ---'),)


def _my_before(t, ctx, names):
    """The restore point of a MySQL / MariaDB change: what the server has now for these variables."""
    inlist = ','.join("'%s'" % n.lower().replace("'", '') for n in names)
    mysql = ctx.profile['id'] != 'mariadb'
    table = 'performance_schema.global_variables' if mysql else 'information_schema.GLOBAL_VARIABLES'
    undo = {'kind': 'mysql' if mysql else 'mariadb', 'applied': [], 'dynamic': [],
            'global': {r[0].lower(): (r[1] if len(r) > 1 else '') for r in _rows(t, ctx, f'SELECT VARIABLE_NAME, VARIABLE_VALUE FROM {table} WHERE LOWER(VARIABLE_NAME) IN ({inlist})')},
            'persisted': {}}
    if mysql:
        undo['persisted'] = {r[0].lower(): (r[1] if len(r) > 1 else '') for r in _rows(t, ctx, 'SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.persisted_variables '
                                                                                        f'WHERE LOWER(VARIABLE_NAME) IN ({inlist})')}
        datadir = ((_rows(t, ctx, 'SELECT @@datadir') or [['']])[0] or [''])[0].rstrip('/')
        if datadir:
            auto = datadir + '/mysqld-auto.cnf'
            undo['auto_cnf'] = auto
            if ctx.as_service(t, f'test -f {quote(auto)}', timeout=20).rc == 0:
                copy = f'{auto}.fleetwarden_bkp_{time.strftime("%Y%m%d_%H%M%S")}'
                r = ctx.as_service(t, f'cp -p {quote(auto)} {quote(copy)}', timeout=30)
                if r.rc != 0:
                    raise OpError((r.text or '').strip()[:400] or f'Could not back up {auto}')
                undo['auto_backup'] = copy
                undo['log'] = f'Backup: {copy}'
            else:
                undo['log'] = f'Backup: none needed ({auto} does not exist yet)'
    return undo


def _my_revert(t, ctx, undo, log):
    """Puts the variables a change already set back to their earlier values (the server is running)."""
    problems = []
    for name in reversed(undo['applied']):
        key = name.lower()
        if name in undo['dynamic'] and key in undo['global']:
            r = _my_sql(t, ctx, f'SET GLOBAL `{name}` = {_my_literal(undo["global"][key])}')
            if r.rc != 0:
                problems.append(f'{name}: {r.text.strip()[:200]}')
                continue
        if undo['kind'] == 'mysql':
            _my_sql(t, ctx, f'RESET PERSIST IF EXISTS `{name}`')
            if key in undo['persisted']:
                r = _my_sql(t, ctx, f'SET PERSIST_ONLY `{name}` = {_my_literal(undo["persisted"][key])}')
                if r.rc != 0:
                    problems.append(f'{name}: {r.text.strip()[:200]}')
                    continue
        log(f'Put back: {name} = {undo["global"].get(key, "(as before)")}')
    if problems:
        raise OpError('Some values could not be put back: ' + '; '.join(problems))


def _my_set_parameters(t, ctx, params, log):
    """MySQL 8: SET PERSIST (applied at once and kept across restarts); a variable the server refuses to change
    while running is saved with SET PERSIST_ONLY and takes effect at the next restart.
    MariaDB (no SET PERSIST): SET GLOBAL for the dynamic ones, and every change is also written to the server's
    configuration file (a block the portal keeps together), so it survives a restart; that needs the right to
    write the file (root or sudo). A failure part way puts back what was already set.
    -> (reload_only, restart_required, restore point): nothing waits for a reload on these engines."""
    undo = _my_before(t, ctx, params)
    if undo.get('log'):
        log(undo['log'])
    try:
        return _my_apply(t, ctx, params, log, undo)
    except (OpError, TransportError) as exc:
        if not undo['applied'] and not undo.get('backup'):
            raise
        reason = getattr(exc, 'text', None) or str(exc)
        log(f'Failed: {reason}')
        try:
            roll_back_parameters(t, ctx, undo, log)
        except (OpError, TransportError) as exc2:
            raise OpError(f'{reason} Putting back the values already set also failed: {getattr(exc2, "text", None) or exc2}')
        raise OpError(f'Rolled back: {reason} The values already set were put back; nothing was changed.')


def _my_apply(t, ctx, params, log, undo):
    restart = []
    if ctx.profile['id'] != 'mariadb':
        for name, value in params.items():
            r = _my_sql(t, ctx, f'SET PERSIST `{name}` = {_my_literal(value)}')
            if r.rc == 0:
                undo['applied'].append(name)
                undo['dynamic'].append(name)
                log(f'Applied and saved: {name} = {value}')
                continue
            if re.search(r'read.only|1238', r.text, re.I):
                r2 = _my_sql(t, ctx, f'SET PERSIST_ONLY `{name}` = {_my_literal(value)}')
                if r2.rc != 0:
                    raise OpError(f'{name}: {r2.text.strip()[:400]}')
                undo['applied'].append(name)
                log(f'Saved for the next restart (it cannot change while the server runs): {name} = {value}')
                restart.append(name)
                continue
            raise OpError(f'{name}: {r.text.strip()[:400]}')
        log('Needs a restart: %s' % (restart or 'nothing'))
        return [], restart, undo
    # ---- MariaDB
    names = ','.join("'%s'" % n.upper().replace("'", "") for n in params)
    flags = {row[0].lower(): row[1].upper() for row in _rows(t, ctx, f'SELECT VARIABLE_NAME, READ_ONLY FROM information_schema.SYSTEM_VARIABLES WHERE VARIABLE_NAME IN ({names})') if len(row) > 1}
    unknown = [n for n in params if n.lower() not in flags]
    if unknown:
        raise OpError(f'The server has no variable named {unknown[0]}.')
    for name, value in params.items():
        if flags[name.lower()] == 'YES':
            restart.append(name)
            continue
        r = _my_sql(t, ctx, f'SET GLOBAL `{name}` = {_my_literal(value)}')
        if r.rc != 0:
            raise OpError(f'{name}: {r.text.strip()[:400]}')
        undo['applied'].append(name)
        undo['dynamic'].append(name)
        log(f'Applied: {name} = {value}')
    _, conf = _paths(t, ctx)
    if not conf:
        if restart:
            raise OpError('No configuration file was found, so changes that need a restart cannot be saved. Set "Configuration file" on the Properties page.')
        log('Not kept after a restart: no configuration file was found (set "Configuration file" on the Properties page).')
        return [], [], undo
    try:
        backup, root, info = _my_write_block(t, ctx, conf, params, log)
        undo.update(conf=conf, backup=backup, root=root, sha_before=info['sha_before'], integrity=info)
    except OpError as exc:
        if restart:
            raise
        log(f'Applied, but NOT kept after a restart: {exc.text}')
    log('Needs a restart: %s' % (restart or 'nothing'))
    return [], restart, undo


def _my_write_block(t, ctx, conf, params, log):
    """Writes the changed settings into the portal's block at the end of the configuration file ([mysqld]
    section: read by every MySQL and MariaDB version - [mariadbd] is not read before MariaDB 10.4 - and at the end, so
    it wins over what comes before), after a backup copy. As the database account when it may write
    the file, otherwise as root (root password or sudo)."""
    as_svc = ctx.as_service(t, f'test -w {quote(conf)}', timeout=20).rc == 0
    run = (lambda c, **k: ctx.as_service(t, c, **k)) if as_svc else (lambda c, **k: ctx.as_root(t, c, **k))
    if not as_svc and not _has_root(ctx):
        raise OpError(f'{conf} can only be written by root: save the root password, or use sudo (Properties, Permissions).')
    from . import filecheck
    text = filecheck.read(t, lambda tt, c, **k: run(c, **k), conf)      # exact bytes, checksum proven
    start, end = _PORTAL_BLOCK
    block = {}
    for s_mark, e_mark in (*_OLD_BLOCKS, _PORTAL_BLOCK):
        if s_mark in text and e_mark in text:
            head, rest = text.split(s_mark, 1)
            inner, tail = rest.split(e_mark, 1)
            for line in inner.splitlines():
                m = re.match(r'^\s*([A-Za-z0-9_.-]+)\s*=\s*(.*)$', line)
                if m:
                    block[m.group(1).replace('-', '_').lower()] = m.group(2)
            text = head.rstrip('\n') + tail
    markers = {start, end, *(x for pair in _OLD_BLOCKS for x in pair)}
    for name, value in params.items():
        block[name.lower()] = str(value).strip()
    new = text.rstrip('\n') + '\n\n' + start + '\n[mysqld]\n' + ''.join(f'{k} = {v}\n' for k, v in sorted(block.items())) + end + '\n'
    # only the portal's block may differ afterwards (its markers, its section line, its settings, blank lines)
    keys = set(block)

    def allowed(sign, line):
        s = line.strip()
        m = re.match(r'^([A-Za-z0-9_.-]+)\s*=', s)
        return (not s or s in markers or s in ('[mysqld]', '[mariadbd]') or (m is not None and m.group(1).replace('-', '_').lower() in keys))
    info = filecheck.replace(t, lambda tt, c, **k: run(c, **k), conf, new, allowed, log, describe="the portal's block")
    log(f'Kept in {conf} (the FleetWarden block at its end)')
    _my_check_read(t, params, log)
    return info['backup'], not as_svc, info


def _my_check_read(t, params, log):
    """Asks the server's own configuration reader (my_print_defaults --mysqld: the groups this version of the server
    reads, in its order) whether it now sees each value, and says so when it does not: the value would be lost at the
    next restart. Only informs - a server started with its own --defaults-file reads other files."""
    try:
        # MariaDB: --mysqld = every group this server version reads; MySQL 9 has no --mysqld: its groups by name
        r = t.run('p=$(command -v my_print_defaults || command -v mariadb-print-defaults) && { "$p" --mysqld 2>/dev/null || "$p" mysqld server 2>/dev/null; }', timeout=30)
    except TransportError:
        return
    if r.rc != 0 or not r.out.strip():
        return
    seen = {}
    for line in r.out.splitlines():
        m = re.match(r'^--([A-Za-z0-9_.-]+)(?:=(.*))?$', line.strip())
        if m:
            seen[m.group(1).replace('-', '_').lower()] = (m.group(2) or '').strip()
    missing = [n for n, v in params.items() if seen.get(n.replace('-', '_').lower()) != str(v).strip()]
    if missing:
        log('WARNING: the server\'s own configuration reader does not see ' + ', '.join(missing) + ' with the new value '
            '(a file read later sets it again, or the server reads a different file): it may be lost at the next restart.')


def set_parameters(t, ctx, params, log):
    """Edits the configuration file (backup first). Never reloads or restarts: applying is a separate step.
    PostgreSQL checks the new file at once (postgres -C); when it refuses it, the file is put back.
    -> (reload_only, restart_required, restore point for roll_back_parameters)."""
    if ctx.profile['family'] != 'postgresql':
        return _my_set_parameters(t, ctx, params, log)
    _, conf = _paths(t, ctx)
    if not conf:
        raise OpError('No %s configuration file was found on %s. Set the "Configuration file" setting.' % (ctx.profile['name'], ctx.server['name']))
    log('Configuration file: ' + conf)
    from . import filecheck
    svc = lambda tt, c, **k: ctx.as_service(tt, c, **k)  # noqa: E731
    current = filecheck.read(t, svc, conf)       # exact bytes, checksum proven
    # only the lines of these parameters may differ afterwards (both files compared in full; anything else: put back)
    names = [re.compile(r'^#?\s*' + re.escape(n) + r'\s*=', re.I) for n in params]
    info = filecheck.replace(t, svc, conf, _apply_pg_conf(current, params),
                             lambda sign, line: any(p.match(line) for p in names) or (sign == '+' and not line.strip()),
                             log, describe='the lines of ' + ', '.join(params))
    backup = info['backup']
    for name, value in params.items():
        log('Set %s = %s' % (name, value))
    undo = {'kind': 'postgresql', 'conf': conf, 'backup': backup, 'root': False, 'sha_before': info['sha_before'], 'integrity': info}
    ok, text = _pg_check_file(t, ctx, conf, next(iter(params)))
    if ok is False:
        log('PostgreSQL refuses the new settings: ' + text)
        roll_back_parameters(t, ctx, undo, log)
        raise OpError('Rolled back: PostgreSQL does not accept the new settings (%s). The configuration file was put back as it was; '
                      'nothing was applied.' % text)
    log('Checked: PostgreSQL reads the new configuration without errors.' if ok else 'The new settings could not be checked before applying them (%s).' % text)
    # which of these need a restart? The server knows (pg_settings.context); when it is down, assume all do.
    restart = list(params)
    reload_only = []
    try:
        client = find_client(t, ctx)
        names = ','.join("'%s'" % n.replace("'", "''") for n in params)
        q = _db_command(ctx, client, 'SELECT name, context FROM pg_settings WHERE name IN (%s)' % names,
                        ctx.settings.get('default_database') or ctx.profile['client']['default_database'])
        r = ctx.run_db(t, q.replace(' --csv ', ' -At -F , '), timeout=60)
        if r.rc == 0:
            contexts = dict(line.split(',', 1) for line in r.out.strip().splitlines() if ',' in line)
            restart = [n for n in params if contexts.get(n) == 'postmaster' or n not in contexts]
            reload_only = [n for n in params if n not in restart]
    except (OpError, TransportError):
        pass
    log('Needs a restart: %s' % (restart or 'nothing'))
    log('Needs a reload: %s' % (reload_only or 'nothing'))
    log('The file is updated. Nothing is applied to the running server yet.')
    return reload_only, restart, undo


def _pg_check_file(t, ctx, conf, name):
    """Asks PostgreSQL itself whether it accepts its configuration as it is now: `postgres -C <name>` reads every
    configuration file the way a start does and stops at the first wrong value, without touching the running server.
    -> (True, value) | (False, PostgreSQL's message) | (None, why it could not be checked)."""
    data_dir, _ = _paths(t, ctx)
    if not data_dir:
        return None, 'the data folder is not known'
    try:
        exe = _pg_ctl(t, ctx, '', (database_instance(t, ctx, data_dir) or {}).get('args', '')).rsplit('/', 1)[0] + '/postgres'
    except (OpError, TransportError):
        return None, 'the postgres program was not found'
    if t.run(f'test -x {quote(exe)}', timeout=15).rc != 0:
        return None, 'the postgres program was not found'
    r = ctx.as_service(t, f'{quote(exe)} -D {quote(data_dir)} -c config_file={quote(conf)} -C {quote(name)} </dev/null', timeout=60)
    text = ' '.join(x.strip() for x in (r.text or '').splitlines() if x.strip())
    if r.rc == 0:
        return True, text
    msgs = re.findall(r'(?:FATAL|ERROR|LOG):\s*(.*?)(?=\s*(?:FATAL|ERROR|LOG|DETAIL|HINT):|$)', text)
    return False, '; '.join(m for m in msgs if 'contains errors' not in m) or text[:400] or f'exit code {r.rc}'


def roll_back_parameters(t, ctx, undo, log, start=False):
    """Puts the settings back as they were just before a change, from the restore point the change took:
    PostgreSQL and MariaDB - the copy of the configuration file; MySQL - the variables' earlier values (and the copy
    of mysqld-auto.cnf while the server is down). Then the running server re-reads them, or (start=True: a restart
    with the new settings failed) the database is started again with the old ones."""
    kind = undo['kind']
    log('Rolling back: putting the previous settings back')
    running = bool(find_service_plan(t, ctx)['pid'])
    if undo.get('backup'):
        from . import filecheck
        run = ctx.as_root if undo.get('root') else ctx.as_service
        filecheck.restore(t, lambda tt, c, **k: run(tt, c, **k), undo['backup'], undo['conf'], undo.get('sha_before'), log)
    if kind == 'mysql' and not running and undo.get('auto_cnf'):
        auto, copy = undo['auto_cnf'], undo.get('auto_backup')
        r = ctx.as_service(t, f'cat {quote(copy)} > {quote(auto)}' if copy else f'rm -f {quote(auto)}', timeout=30)
        if r.rc != 0:
            raise OpError((r.text or '').strip()[:400] or f'Could not restore {auto}')
        log(f'Restored {auto} from {copy}' if copy else f'Removed {auto} (it did not exist before the change)')
    if running:
        if kind == 'postgresql':
            control(t, ctx, 'reload', log)
        else:
            _my_revert(t, ctx, undo, log)
    elif start:
        control(t, ctx, 'start', log)
    log('Rolled back: the database uses the previous settings.' if running or start else 'Rolled back: the previous settings are in place.')


# ------------------------------------------------------------ read-only views of a server
def _rows(t, ctx, sql, timeout=40):
    """Runs one read-only statement as the database account and returns its rows as lists of text."""
    client = find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    if ctx.profile['family'] == 'postgresql':
        cmd = _db_command(ctx, client, sql, database, readonly_seconds=timeout).replace(' --csv ', ' --csv -t ')
    else:
        cmd = _db_command(ctx, client, sql, database, readonly_seconds=timeout).replace(' --batch ', ' --batch --skip-column-names ')
    r = ctx.run_db(t, cmd, timeout=timeout + 15)
    if r.rc != 0:
        raise OpError(re.sub(r'^(psql: error: |ERROR:\s*)', '', r.text.strip()).strip() or 'The database did not answer.', 'database')
    if ctx.profile['family'] == 'postgresql':
        return [row for row in csv.reader(io.StringIO(r.out)) if row]
    return [line.split('\t') for line in r.out.splitlines() if line.strip()]


def databases(t, ctx):
    """The databases on the server: name, owner, encoding, collation, size in bytes, open connections."""
    if ctx.profile['family'] == 'postgresql':
        rows = _rows(t, ctx, "SELECT d.datname, pg_get_userbyid(d.datdba), pg_encoding_to_char(d.encoding), d.datcollate, "
                             "pg_database_size(d.oid), (SELECT count(*) FROM pg_stat_activity a WHERE a.datid = d.oid) "
                             "FROM pg_database d WHERE NOT d.datistemplate ORDER BY d.datname")
        return [{'name': r[0], 'owner': r[1], 'encoding': r[2], 'collation': r[3], 'size': int(float(r[4] or 0)), 'connections': int(float(r[5] or 0))} for r in rows]
    rows = _rows(t, ctx, "SELECT s.schema_name, s.default_character_set_name, s.default_collation_name, COALESCE(SUM(t.data_length + t.index_length), 0), "
                         "COUNT(t.table_name) FROM information_schema.schemata s LEFT JOIN information_schema.tables t ON t.table_schema = s.schema_name "
                         "GROUP BY s.schema_name, s.default_character_set_name, s.default_collation_name ORDER BY s.schema_name")
    return [{'name': r[0], 'owner': '', 'encoding': r[1], 'collation': r[2], 'size': int(float(r[3] or 0)), 'tables': int(float(r[4] or 0))} for r in rows]


def _cidr(address, netmask):
    """10.0.0.0 + 255.255.255.0 -> 10.0.0.0/24 (what people write in the rules file)."""
    if not address or not netmask or '/' in address:
        return address
    try:                      # the mask's bits (also IPv6: ::1 + ffff:...:ffff -> ::1/128)
        return f'{address}/{bin(int(ipaddress.ip_address(netmask))).count("1")}'
    except ValueError:
        return address


def networking(t, ctx):
    """What the database listens on and who it lets in, read live. Nothing is changed."""
    out = {'settings': [], 'rules': [], 'listening': [], 'rules_kind': ''}
    if ctx.profile['family'] == 'postgresql':
        wanted = ('listen_addresses', 'port', 'ssl', 'max_connections', 'password_encryption')
        names = ', '.join("'%s'" % w for w in wanted)
        out['settings'] = [{'name': r[0], 'value': r[1]} for r in _rows(t, ctx, f'SELECT name, setting FROM pg_settings WHERE name IN ({names}) ORDER BY name')]
        out['rules_kind'] = 'Client authentication rules (pg_hba.conf)'
        try:
            rules = _rows(t, ctx, "SELECT line_number, type, array_to_string(database, ', '), array_to_string(user_name, ', '), "
                                  "coalesce(address, ''), coalesce(netmask, ''), auth_method FROM pg_hba_file_rules WHERE error IS NULL ORDER BY line_number")
            out['rules'] = [{'line': r[0], 'type': r[1], 'database': r[2], 'user': r[3], 'address': _cidr(r[4], r[5]) or 'local socket',
                             'method': r[6]} for r in rules]
        except OpError:
            out['rules'] = []          # older PostgreSQL versions have no pg_hba_file_rules view
    else:
        wanted = ('bind_address', 'port', 'max_connections', 'require_secure_transport', 'have_ssl', 'skip_networking')
        names = ', '.join("'%s'" % w for w in wanted)
        out['settings'] = [{'name': r[0], 'value': r[1] if len(r) > 1 else ''} for r in _rows(t, ctx, f'SHOW GLOBAL VARIABLES WHERE Variable_name IN ({names})')]
        out['rules_kind'] = 'Accounts and the hosts they may connect from'
        out['rules'] = [{'user': r[0], 'address': r[1], 'method': r[2] if len(r) > 2 else ''}
                        for r in _rows(t, ctx, 'SELECT user, host, plugin FROM mysql.user ORDER BY user, host')]
    port = next((x['value'] for x in out['settings'] if x['name'] == 'port'), '')
    r = t.run('(ss -ltnH 2>/dev/null || netstat -ltn 2>/dev/null) | awk \'{print $4}\' ', timeout=20)
    if r.rc == 0 and port:
        out['listening'] = sorted({line.strip() for line in r.out.splitlines() if line.strip().endswith(':' + port)})
    return out


# --------------------------------------------------------------- network access rules (changes, with rollback)
HBA_TYPES = ('local', 'host', 'hostssl', 'hostnossl', 'hostgssenc', 'hostnogssenc')
HBA_METHODS = ('trust', 'reject', 'scram-sha-256', 'md5', 'password', 'gss', 'sspi', 'ident', 'peer', 'pam', 'ldap', 'radius', 'cert', 'bsd')
_HBA_WORD = re.compile(r'^[^\s#"]{1,200}$')
_HBA_OPTIONS = re.compile(r'^(\s*[A-Za-z_]+=[^\s#"]+)*\s*$')
_HBA_READ = ("SELECT line_number, type, array_to_string(database, ','), array_to_string(user_name, ','), coalesce(address, ''), "
             "coalesce(netmask, ''), coalesce(auth_method, ''), coalesce(array_to_string(options, ' '), ''), coalesce(error, '') "
             "FROM pg_hba_file_rules ORDER BY line_number")


def hba_rule_text(r):
    """One pg_hba.conf line (also how a rule is shown in the activity log)."""
    cols = [r['type'], r['database'], r['user']] + ([] if r['type'] == 'local' else [r['address']]) + [r['method']]
    return '\t'.join(cols) + (f'\t{r["options"]}' if r.get('options') else '')


def check_hba_rules(rules):
    """The rules a person wrote, checked before anything is written. -> clean list (raises OpError)."""
    if not isinstance(rules, list) or not rules:
        raise OpError('Keep at least one rule: with none, nobody can connect (the portal neither).')
    if len(rules) > 500:
        raise OpError('At most 500 rules.')
    out = []
    for n, r in enumerate(rules, 1):
        r = {k: str((r or {}).get(k) or '').strip() for k in ('type', 'database', 'user', 'address', 'method', 'options')}
        if r['type'] not in HBA_TYPES:
            raise OpError(f'Rule {n}: the type must be one of {", ".join(HBA_TYPES)}.')
        if r['method'] not in HBA_METHODS:
            raise OpError(f'Rule {n}: the method must be one of {", ".join(HBA_METHODS)}.')
        for k, label in (('database', 'database'), ('user', 'user')):
            if not _HBA_WORD.match(r[k]):
                raise OpError(f'Rule {n}: enter the {label} (all, a name, or names separated by commas, without spaces).')
        if r['type'] == 'local':
            r['address'] = ''
        else:
            if not _HBA_WORD.match(r['address']):
                raise OpError(f'Rule {n}: enter the address (for example 10.0.0.0/8, 192.168.1.5/32, ::1/128, all or samenet).')
            if '/' in r['address']:
                try:
                    ipaddress.ip_network(r['address'], strict=False)
                except ValueError:
                    raise OpError(f'Rule {n}: {r["address"]} is not an address range (for example 10.0.0.0/8).') from None
        if not _HBA_OPTIONS.match(r['options']):
            raise OpError(f'Rule {n}: options look like name=value, separated by spaces.')
        out.append(r)
    return out


def read_hba_rules(t, ctx):
    """The rules in pg_hba.conf as the server reads them, with any line it cannot use. -> (path, rules, errors)"""
    if ctx.profile['family'] != 'postgresql':
        raise OpError('Only PostgreSQL has pg_hba.conf.')
    path = (_rows(t, ctx, 'SHOW hba_file', timeout=20) or [['']])[0][0]
    try:
        rows = _rows(t, ctx, _HBA_READ, timeout=30)
    except OpError as exc:
        raise OpError('The access rules can be changed from the portal on PostgreSQL 10 and newer (it checks them with '
                      f'pg_hba_file_rules): {exc.text}') from exc
    rules, errors = [], []
    for r in rows:
        if r[8]:
            errors.append(f'line {r[0]}: {r[8]}')
            continue
        rules.append({'type': r[1], 'database': r[2], 'user': r[3], 'address': _cidr(r[4], r[5]) if r[1] != 'local' else '',
                      'method': r[6], 'options': r[7]})
    return path, rules, errors


def set_hba_rules(t, ctx, rules, based_on, log):
    """Replaces the rules in pg_hba.conf: backup copy, the new file checked by the server itself (pg_hba_file_rules),
    reload, and a new sign-in by the portal. Anything wrong -> the previous file is put back and loaded again.
    `based_on`: the rules as the person saw them; when the file changed since, nothing is written.
    -> (rules before, rules after)."""
    rules = check_hba_rules(rules)
    path, before, errors = read_hba_rules(t, ctx)
    if errors:
        raise OpError('pg_hba.conf already has lines the server cannot use; fix them on the server first: ' + '; '.join(errors[:5]))
    if based_on is not None and [hba_rule_text(r) for r in before] != [str(x) for x in based_on]:
        raise OpError('pg_hba.conf was changed since this page read it. Read it again and redo the change.')
    from . import filecheck
    current = filecheck.read(t, lambda tt, c, **k: ctx.as_service(tt, c, **k), path)    # exact bytes, checksum proven
    header = []
    for line in current.splitlines():       # the comments at the top of the file stay
        if line.strip() and not line.lstrip().startswith('#'):
            break
        header.append(line)
    stamp = time.strftime('%Y%m%d_%H%M%S')
    backup = f'{path}.fleetwarden_bkp_{stamp}'      # (named the same way by filecheck.backup)
    text = '\n'.join(header).rstrip('\n') + ('\n' if header else '') + \
        f'# Rules written by FleetWarden ({time.strftime("%Y-%m-%d %H:%M")}); the previous file is {backup}\n' + \
        '# TYPE\tDATABASE\tUSER\tADDRESS\tMETHOD\n' + ''.join(hba_rule_text(r) + '\n' for r in rules)
    from . import filecheck
    svc = lambda tt, c, **k: ctx.as_service(tt, c, **k)  # noqa: E731
    # only rule lines (and comments: the header the portal writes) may differ; anything else -> the original back
    info = filecheck.replace(t, svc, path, text, lambda sign, line: (not line.strip()) or line.lstrip().startswith('#')
                             or line.split()[0] in HBA_TYPES, log, describe='the access rules', copy=backup)
    backup, sha_before = info['backup'], info['sha_before']

    def put_back(reason):
        log(f'Rolling back: {reason}')
        filecheck.restore(t, svc, backup, path, sha_before, log)
        try:
            control(t, ctx, 'reload', log)
        except (OpError, TransportError) as exc:
            raise OpError(f'{reason} Putting the previous file back also needs a reload, which failed: {getattr(exc, "text", exc)}. '
                          f'The previous file is {backup}.') from exc
        raise OpError(f'Rolled back: {reason} The previous rules are in force again.')

    log(f'Written: {path} ({len(rules)} rules)')
    try:
        _, _, errors = read_hba_rules(t, ctx)                  # the server reads the file as it would on reload
    except OpError as exc:
        put_back(f'The new file could not be checked: {exc.text}')
    if errors:
        put_back('The server cannot use these rules: ' + '; '.join(errors[:5]) + '.')
    log('Checked by the server: every rule can be used')
    try:
        control(t, ctx, 'reload', log)
    except (OpError, TransportError) as exc:
        put_back(f'The reload failed: {getattr(exc, "text", exc)}')
    ok, msg = sign_in_check(t, ctx)                            # a new connection, under the new rules
    if not ok:
        put_back(f'With the new rules the portal could not sign in any more ({msg[:300]}).')
    log('The portal signs in with the new rules')
    return before, rules


_MY_HOST = re.compile(r'^[A-Za-z0-9_.%:/-]{1,255}$')


def set_account_host(t, ctx, user, old_host, new_host, log):
    """MySQL / MariaDB: where an account may connect from ('user'@'host'). RENAME USER keeps its password and grants.
    The portal then signs in again; if it cannot (it changed its own account), the account is renamed back."""
    if ctx.profile['family'] == 'postgresql':
        raise OpError('PostgreSQL uses pg_hba.conf rules for this.')
    if not user or "'" in user or '\\' in user or len(user) > 80:
        raise OpError('Not an account name the portal can change.')
    for h in (old_host, new_host):
        if not _MY_HOST.match(h or ''):
            raise OpError('A host looks like %, localhost, 10.0.0.%, 10.0.0.0/255.0.0.0 or a host name.')
    if old_host == new_host:
        raise OpError('The host is the same.')
    found = _rows(t, ctx, f"SELECT count(*) FROM mysql.user WHERE user = '{user}' AND host = '{old_host}'", timeout=20)
    if not found or found[0][0] != '1':
        raise OpError(f"'{user}'@'{old_host}' does not exist any more. Read the page again.")
    r = _my_sql(t, ctx, f"RENAME USER '{user}'@'{old_host}' TO '{user}'@'{new_host}'")
    if r.rc != 0:
        raise OpError(r.text.strip() or 'The account could not be changed.')
    log(f"Changed: '{user}'@'{old_host}' -> '{user}'@'{new_host}'")
    ok, msg = sign_in_check(t, ctx)
    if not ok:
        log(f'Rolling back: the portal could not sign in any more ({msg[:300]})')
        back = _my_sql(t, ctx, f"RENAME USER '{user}'@'{new_host}' TO '{user}'@'{old_host}'")
        if back.rc != 0:
            raise OpError(f'The portal could not sign in after the change, and renaming the account back failed: {back.text.strip()}')
        raise OpError(f"Rolled back: with '{user}'@'{new_host}' the portal could not sign in any more ({msg[:200]}). "
                      f"The account is '{user}'@'{old_host}' again.")
    log('The portal signs in after the change')


def _tail(t, ctx, path, lines):
    cmd = f'tail -n {int(lines)} {quote(path)}'
    r = t.run(cmd, timeout=30)
    if r.rc != 0:
        r = ctx.as_service(t, cmd, timeout=30)
    return r


LOG_RANGE_CAP = 50000        # lines read at most for a time range (the newest of them)


def log_window(t, since, until):
    """The time range in the server's own clock (log times are written in it): local and UTC, as text that sorts
    like the times in the log (YYYY-MM-DD HH:MM:SS)."""
    fmt = "'+%Y-%m-%d %H:%M:%S'"
    r = t.run(f'date -d @{int(since)} {fmt}; date -d @{int(until)} {fmt}; date -u -d @{int(since)} {fmt}; date -u -d @{int(until)} {fmt}', timeout=15)
    v = [x.strip() for x in r.out.splitlines() if x.strip()]
    if r.rc != 0 or len(v) < 4:
        raise OpError('The server could not convert the time range (date -d).')
    return {'local': [v[0], v[1]], 'utc': [v[2], v[3]], 'since': int(since), 'until': int(until)}


def _read_range(t, ctx, path, since):
    """The lines of the log file `path` and of the files beside it written since `since` (a log that rotates daily
    or by size), oldest first, at most LOG_RANGE_CAP of the newest lines."""
    folder, name = path.rsplit('/', 1) if '/' in path else ('.', path)
    ext = name.rsplit('.', 1)[-1] if '.' in name else 'log'
    cmd = (f'find {quote(folder)} -maxdepth 1 -type f -name {quote("*." + ext)} -newermt @{int(since)} -printf "%T@ %p\\n" 2>/dev/null '
           f'| sort -n | cut -d" " -f2- | while IFS= read -r f; do cat "$f"; done | tail -n {LOG_RANGE_CAP}')
    r = t.run(cmd, timeout=90)
    if r.rc != 0 or not r.out.strip():
        r = ctx.as_service(t, cmd, timeout=90)
    if r.rc == 0 and not r.out.strip():                     # nothing written in the range: still the newest lines
        r = _tail(t, ctx, path, 200)
    return r


def server_logs(t, ctx, lines=200, since=None, until=None):
    """The newest lines of the database server's own log.
    -> {'source', 'lines', 'format': stderr|csvlog|jsonlog, 'settings': the server's logging parameters (PostgreSQL)}.
    PostgreSQL: a jsonlog or csvlog file is preferred (every field is exact); its logging parameters say how to read
    the plain log (log_line_prefix) and what the log can contain."""
    lines = max(10, min(int(lines), 5000))
    candidates, settings = [], {}
    if ctx.profile['family'] == 'postgresql':
        try:                                            # one query: the logging parameters and the data folder
            settings = {r[0]: r[1] for r in _rows(t, ctx, "SELECT name, setting FROM pg_settings WHERE name LIKE 'log%' OR name = 'data_directory'") if len(r) > 1}
        except OpError:
            pass
        data_dir = settings.pop('data_directory', '')
        dests = [d.strip() for d in settings.get('log_destination', 'stderr').split(',')]
        formats = [d for d in ('jsonlog', 'csvlog') if d in dests] + ['stderr']     # only formats this server writes (and knows)
        try:                                            # one query: the current file of each of them
            files = dict(r[:2] for r in _rows(t, ctx, ' UNION ALL '.join(f"SELECT '{f}', coalesce(pg_current_logfile('{f}'), '')" for f in formats)) if len(r) > 1)
            for fmt in formats:
                path = files.get(fmt)
                if path:
                    candidates.append((path if path.startswith('/') else data_dir.rstrip('/') + '/' + path, fmt))
        except OpError:
            pass
        found = t.run('ls -t /var/log/postgresql/*.log /var/lib/pgsql/*/data/log/*.log /var/lib/postgresql/*/main/log/*.log 2>/dev/null | head -n 1', timeout=20).out.strip()
        if found:
            candidates.append((found, 'stderr'))
    else:
        try:
            row = _rows(t, ctx, 'SELECT @@log_error')[0]
            if row and row[0] and row[0] not in ('stderr', ''):
                candidates.append(row[0] if row[0].startswith('/') else '/var/lib/mysql/' + row[0].lstrip('./'))
        except (OpError, IndexError):
            pass
        found = t.run('ls -t /var/log/mysql/*.log /var/log/mysqld.log /var/log/mariadb/*.log 2>/dev/null | head -n 1', timeout=20).out.strip()
        if found:
            candidates.append(found)
    window = log_window(t, since, until) if since else None
    for item in candidates:
        path, fmt = item if isinstance(item, tuple) else (item, 'stderr')
        r = _read_range(t, ctx, path, since) if window else _tail(t, ctx, path, lines)
        if r.rc == 0:
            return {'source': path, 'lines': r.out.splitlines(), 'format': fmt, 'settings': settings, 'window': window}
    if getattr(t, 'name', '') in ('docker', 'podman'):          # a container's log is its output, which the engine keeps
        p = subprocess.run([t.cli, 'logs', '--tail', str(lines), t.container], capture_output=True, timeout=30)
        if p.returncode == 0:
            text = (p.stdout + p.stderr).decode('utf-8', 'replace')
            return {'source': f'{t.name} logs {t.container}', 'lines': text.splitlines(), 'format': 'stderr', 'settings': settings}
    try:
        unit = find_service(t, ctx)
        cmd = (f'journalctl -u {quote(unit)} --since @{int(since)} --until @{int(until)} -n {LOG_RANGE_CAP} --no-pager -o short-iso' if window
               else f'journalctl -u {quote(unit)} -n {lines} --no-pager -o short-iso')
        r = t.run(cmd, timeout=30)
        if r.rc != 0 or not r.out.strip():
            r = ctx.as_root(t, cmd, timeout=30)
        if r.rc == 0 and r.out.strip():
            return {'source': f'System journal ({unit})', 'lines': r.out.splitlines(), 'format': 'stderr', 'settings': settings, 'window': window}
    except (OpError, TransportError):
        pass
    raise OpError('No database log was found on this server. The portal looked at the log file the database reports, the usual log folders and the system journal.')


def log_mark(t, ctx):
    """Where the database's log is now (taken before a restart), so the errors of what follows can be told apart
    from older lines: the last line of its log file, and the server's clock (for the system journal)."""
    now = t.run('date +%s', timeout=15).out.strip()
    mark = {'source': '', 'last': None, 'since': now if now.isdigit() else ''}
    try:
        logs = server_logs(t, ctx, 50)
        mark.update(source=logs['source'], last=logs['lines'][-1] if logs['lines'] else '')
    except (OpError, TransportError):
        pass
    return mark


_STARTUP_ERROR = re.compile(r'(?:\b(?:FATAL|PANIC)\b:?|\[ERROR\])\s*(?:\[[^\]]*\]\s*)*(.+)$')


def _error_messages(lines, limit):
    out = []
    for line in lines:
        m = _STARTUP_ERROR.search(line)
        if m:
            msg = m.group(1).strip().strip('"').strip()
            if msg and not re.match(r'(?i)aborting|database system is shut down', msg) and msg not in out:
                out.append(msg[:300])
    return out[-limit:]


def errors_since(t, ctx, mark, limit=3):
    """The database's own error messages written since log_mark (why a start failed). -> list of messages.
    Its log file first; a server that fails very early (a bad option, a library it cannot load) writes before its
    log file is open, to the service's output, which the system journal keeps."""
    if not mark:
        return []
    found = []
    if mark.get('last') is not None:
        try:
            logs = server_logs(t, ctx, 400)
            lines = logs['lines']
            if logs['source'] == mark['source'] and mark['last'] in lines:
                lines = lines[len(lines) - lines[::-1].index(mark['last']):]
            found = _error_messages(lines, limit)
        except (OpError, TransportError):
            pass
    if not found and mark.get('since'):
        try:
            unit = find_service(t, ctx)
        except (OpError, TransportError):
            unit = None
        if unit:
            cmd = f'journalctl -u {quote(unit)} --since @{mark["since"]} --no-pager -o cat 2>/dev/null'
            try:
                r = t.run(cmd, timeout=30)
                if (r.rc != 0 or not r.out.strip()) and _has_root(ctx):
                    r = ctx.as_root(t, cmd, timeout=30)
                found = _error_messages(r.out.splitlines(), limit) if r.rc == 0 else []
            except (OpError, TransportError):
                pass
    return found


# ------------------------------------------------------------ what the portal finds by itself
def _port_in(args):
    m = re.search(r'(?:^|\s)-p\s*(\d{2,5})\b|(?:-c\s*|--)port[= ](\d{2,5})\b', args)
    return (m.group(1) or m.group(2)) if m else ''


def _unit_hints(t, unit):
    """Data folder, port and program folder written in a system service's definition (readable by anyone)."""
    text = t.run(f'systemctl cat {quote(unit)} 2>/dev/null', timeout=20).out
    env = dict(re.findall(r'^Environment="?([A-Z_]+)=([^"\s]+)', text, re.M))
    start = next((line.split('=', 1)[1].strip().lstrip('-@+!') for line in text.splitlines() if line.startswith('ExecStart=')), '')
    exe = start.split()[0] if start else ''
    data = _data_dir_of(start.replace('${PGDATA}', env.get('PGDATA', '')).replace('$PGDATA', env.get('PGDATA', ''))) or env.get('PGDATA', '')
    return {'data_dir': data.rstrip('/'), 'port': env.get('PGPORT', '') or _port_in(start), 'bin_dir': exe.rsplit('/', 1)[0] if exe.startswith('/') else ''}


def _sockets(t):
    """{port: folder} of the PostgreSQL sockets on the server. Socket files can be listed by anyone."""
    r = t.run('for d in /var/run/postgresql /run/postgresql /tmp; do ls -a "$d" 2>/dev/null | sed "s|^|$d/|"; done', timeout=20)
    out = {}
    for line in r.out.splitlines():
        m = re.match(r'^(.*)/\.s\.PGSQL\.(\d+)$', line.strip())
        if m and m.group(2) not in out:
            out[m.group(2)] = m.group(1)
    return out


def _version_in(*paths):
    for p in paths:
        m = re.search(r'/(?:pgsql[-/]|postgresql/?|pg|mysql-|mariadb-)(\d{1,2}(?:\.\d+)?)(?:/|$)', p or '')
        if m:
            return m.group(1)
    return ''


def detect(t, ctx, can_query=True):
    """Where things are on this server, found without being told:
    {'port', 'socket_dir', 'bin_dir', 'data_dir', 'config_file', 'client_path', 'service_name', 'version'}.
    A value set by hand always wins. Everything that can be is read without any password: the running database's
    command line, its socket file, and the system service's definition. The database is asked only if `can_query`."""
    s, family = ctx.settings, ctx.profile['family']
    found = {'port': '', 'socket_dir': '', 'bin_dir': '', 'version': '', 'data_dir': s.get('data_dir') or '',
             'config_file': s.get('config_file') or '', 'client_path': '', 'service_name': s.get('service_name') or ''}
    running = instances(t, ctx, can_read=can_query)
    found['instances'] = [{k: i[k] for k in ('pid', 'port', 'data_dir', 'bin_dir')} for i in running]
    try:
        chosen = choose_instance(running, found['data_dir'], s.get('port') or '')
        found['ambiguous'] = False
    except Ambiguous:
        chosen, found['ambiguous'] = None, True
    pid = chosen['pid'] if chosen else None
    found['running'] = bool(chosen)
    if chosen:
        found['bin_dir'] = chosen['bin_dir']
        found['data_dir'] = found['data_dir'] or chosen['data_dir']
        found['port'] = chosen['port']
        found['socket_dir'] = chosen['socket_dir']
    if found['ambiguous']:                    # several instances and no way to tell which: do not guess anything
        return found
    unit = None
    try:
        plan = find_service_plan(t, ctx)
        unit = plan['unit']
    except (OpError, TransportError):
        plan = {}
    if unit:
        hints = _unit_hints(t, unit)
        found['data_dir'] = found['data_dir'] or hints['data_dir']
        found['port'] = found['port'] or hints['port']
        found['bin_dir'] = found['bin_dir'] or hints['bin_dir']
    if family == 'postgresql' and not found['socket_dir']:
        socks = _sockets(t)
        if found['port'] and found['port'] in socks:
            found['socket_dir'] = socks[found['port']]
        elif not found['port'] and len(socks) == 1 and chosen and len(running) == 1:     # only when it can only be this one
            found['port'], found['socket_dir'] = next(iter(socks.items()))
    # a data folder saved by hand says which cluster this entry is (with two clusters, the programs found may be the
    # other one's)
    found['version'] = (_version_in(found['data_dir'], found['bin_dir']) if s.get('data_dir') and not chosen
                        else _version_in(found['bin_dir'], found['data_dir']))
    if family == 'postgresql' and not found['version'] and found['bin_dir']:
        # Fedora, Amazon Linux, SUSE: /usr/bin and /var/lib/pgsql/data carry no version; the program says it
        try:
            v = re.search(r'\)\s*(\d+)(?:\.(\d+))?', t.run(f'{quote(found["bin_dir"].rstrip("/") + "/postgres")} --version 2>/dev/null', timeout=15).out or '')
            if v:
                found['version'] = v.group(1) if int(v.group(1)) >= 10 else f'{v.group(1)}.{v.group(2) or 0}'
        except TransportError:
            pass
    # from here on, use what was found
    ctx.bin_dir, ctx.socket_dir = found['bin_dir'], found['socket_dir']
    ctx.port = str(s.get('port') or found['port'] or '')
    try:
        found['client_path'] = find_client(t, ctx)
    except (OpError, TransportError):
        pass
    if can_query and found['client_path'] and family != 'postgresql' and chosen and (not found['port'] or not found['data_dir'] or not found['version']):
        try:
            row = _rows(t, ctx, 'SELECT @@port, @@datadir, @@version', timeout=15)[0]
            found['port'] = found['port'] or str(row[0]).strip()
            found['data_dir'] = found['data_dir'] or row[1].rstrip('/')
            found['version'] = found['version'] or row[2].split('-')[0]
            ctx.port = str(s.get('port') or found['port'] or '')
        except (OpError, TransportError, IndexError):
            pass
    if can_query and found['client_path'] and not (found['data_dir'] and found['config_file']):
        try:
            sql = "SELECT current_setting('data_directory'), current_setting('config_file')" if family == 'postgresql' else "SELECT @@datadir, ''"
            row = _rows(t, ctx, sql, timeout=15)[0]
            found['data_dir'] = found['data_dir'] or row[0].rstrip('/')
            found['config_file'] = found['config_file'] or (row[1] if len(row) > 1 else '')
        except (OpError, TransportError, IndexError):
            pass
    taken = {i['data_dir'] for i in running if i['data_dir'] and (not chosen or i['pid'] != chosen['pid'])}
    if not found['data_dir'] or not found['config_file']:
        try:
            data, conf = _paths(t, ctx)
            if data in taken:              # that folder belongs to another instance running on this server
                data, conf = '', ''
            found['data_dir'], found['config_file'] = found['data_dir'] or data, found['config_file'] or conf
        except TransportError:
            pass
    if not found['config_file'] and found['data_dir'] and family == 'postgresql':
        found['config_file'] = found['data_dir'] + '/postgresql.conf'
    if chosen:
        found['args'] = chosen.get('args') or ''          # how it was started: used to start it the same way again
    if not found['service_name'] and getattr(t, 'name', '') not in ('docker', 'podman', 'kubernetes'):
        found['service_name'] = unit or (('started by hand (pg_ctl)' if family == 'postgresql' else 'started by hand') if pid else '')
    return found


