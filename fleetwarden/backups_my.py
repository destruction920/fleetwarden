"""
Backups of MySQL and MariaDB servers (the PostgreSQL ones are in backups.py; the page, the folder, the manifest,
checks and the list are shared).

Same rules as for PostgreSQL: the server's OWN tools (mysqldump / mariadb-dump, mariadb-backup or xtrabackup), the
database user's password passed privately on standard input, the output streamed over SSH into a file on the
machine that runs the portal. Compression is done here while the data arrives, so it needs no tool on the server
and a failed dump is never hidden behind a compressor that succeeded.

Kinds
  database  one database:  dump --single-transaction (consistent and non-blocking for InnoDB tables)
  all       every user (CREATE USER and GRANT statements) and every database, one file each
  cluster   the whole instance, online and physical: mariadb-backup (MariaDB) or xtrabackup (MySQL, when installed),
            streamed as xbstream. It reads the data folder, so it runs as the database account through sudo.
"""
import gzip
import hashlib
import os
import re
import time

from . import ops
from .transport.base import quote

SYSTEM_DBS = {'information_schema', 'performance_schema', 'sys', 'mysql'}
_NAME = re.compile(r'^[A-Za-z0-9_$.-]{1,64}$')


def options(major, engine_id):
    return {
        'formats': [{'id': 'sql', 'label': 'SQL dump', 'ext': '.sql', 'compress': True,
                     'about': 'A SQL script with the tables, data, routines, triggers and events, restored with the mysql client. Consistent without locking InnoDB tables (--single-transaction).'}],
        'compressions': [{'id': 'none', 'label': 'None'}, {'id': 'gzip', 'label': 'gzip (done on this machine)', 'levels': [1, 9], 'default_level': 6}],
        'contents': [{'id': 'all', 'label': 'Everything'}, {'id': 'schema', 'label': 'Structure only (--no-data)'}, {'id': 'data', 'label': 'Data only (--no-create-info)'}],
        'kinds': [{'id': 'database', 'label': 'Single database'}, {'id': 'all', 'label': 'All databases and users'},
                  {'id': 'cluster', 'label': f'Full instance, online ({"mariadb-backup" if engine_id == "mariadb" else "xtrabackup"}, needs sudo)'}],
        'family': 'mysql',
    }


def _names(text, field, error):
    out = [x.strip() for x in str(text or '').split(',') if x.strip()]
    for x in out:
        if not _NAME.match(x):
            raise error(f'"{x}" is not a valid table name.', field)
    return out


def clean_spec(spec, error):
    kind = spec.get('kind')
    if kind not in ('database', 'all', 'cluster'):
        raise error('Choose what to back up.', 'kind')
    out = {'kind': kind, 'format': 'sql'}
    if kind == 'database':
        db = str(spec.get('database') or '').strip()
        if not _NAME.match(db):
            raise error('Choose the database.', 'database')
        out['database'] = db
    comp = spec.get('compression') or 'none'
    if comp not in ('none', 'gzip'):
        raise error('MySQL and MariaDB backups can be compressed with gzip (on this machine) or not at all.', 'compression')
    level = int(spec.get('level') or 6) if comp == 'gzip' else None
    if level is not None and not 1 <= level <= 9:
        raise error('gzip level must be 1 to 9.', 'level')
    out.update(compression=comp, level=level)
    if kind == 'cluster':
        return out
    content = spec.get('content') or 'all'
    if content not in ('all', 'schema', 'data'):
        raise error('Choose what to include.', 'content')
    out['content'] = content
    out['include_tables'] = _names(spec.get('include_tables'), 'include_tables', error) if kind == 'database' else []
    out['exclude_tables'] = _names(spec.get('exclude_tables'), 'exclude_tables', error) if kind == 'database' else []
    out['clean_create'] = bool(spec.get('clean_create'))
    return out


def _dump_tool(t, ctx):
    client = ops.find_client(t, ctx)
    folder = client.rsplit('/', 1)[0]
    names = ('mariadb-dump', 'mysqldump') if ctx.profile['id'] == 'mariadb' else ('mysqldump',)
    for n in names:
        if t.run(f'test -x {quote(folder + "/" + n)}', timeout=15).rc == 0:
            return folder, folder + '/' + n
    raise ops.OpError(f'The dump program ({" or ".join(names)}) was not found next to {client}.')


def dump_args(spec, db, engine_id):
    args = ['--verbose', '--single-transaction', '--quick', '--routines', '--triggers', '--events', '--hex-blob', '--default-character-set=utf8mb4']
    if engine_id == 'mysql':
        args.append('--set-gtid-purged=OFF')          # a dump to restore anywhere, not into a replica set
    args += {'all': [], 'schema': ['--no-data'], 'data': ['--no-create-info', '--skip-triggers']}[spec.get('content') or 'all']
    if spec.get('clean_create'):
        args += ['--add-drop-database', '--databases', db]
    else:
        args.append(db)
    args += spec.get('include_tables') or []
    args += [f'--ignore-table={db}.{x}' for x in spec.get('exclude_tables') or []]
    return args


def command_preview(spec, folder, user, engine_id, database='<database>'):
    conn = f'--protocol=tcp -h 127.0.0.1 -P <port> -u {user}'
    tool = 'mariadb-dump' if engine_id == 'mariadb' else 'mysqldump'
    gz = ' | gzip (on this machine)' if spec['compression'] == 'gzip' else ''
    if spec['kind'] == 'cluster':
        prog = 'mariadb-backup' if engine_id == 'mariadb' else 'xtrabackup'
        return f'sudo -u <database account> {folder}/{prog} --backup --stream=xbstream --target-dir=/tmp {conn}  > instance.xbstream{".gz" if gz else ""}{gz}'
    line = f'{folder}/{tool} {conn} ' + ' '.join(quote(a) for a in dump_args(spec, database, engine_id)) + f'  > {database}.sql{".gz" if gz else ""}{gz}'
    if spec['kind'] == 'all':
        line = 'SHOW CREATE USER / SHOW GRANTS for every user  > users.sql\n' + line.replace(database, '<each database>')
    return line


class _Writer:
    """Writes what arrives to a file (gzip-compressed on the way when asked), with size and SHA-256 of the file."""

    def __init__(self, path, level, progress):
        self.raw = open(path, 'wb')
        self.sha, self.size, self.seen, self.last, self.progress = hashlib.sha256(), 0, 0, 0, progress
        outer = self

        class _Hashing:
            def write(self, b):
                outer.raw.write(b)
                outer.sha.update(b)
                outer.size += len(b)
                return len(b)

            def flush(self):
                outer.raw.flush()
        self.out = gzip.GzipFile(fileobj=_Hashing(), mode='wb', compresslevel=level) if level else _Hashing()
        self.tail = b''
        self.label, self.ticked = os.path.basename(path), 0
        from . import backups
        self.note = backups.note
        self.note(self.label, 0)

    def __call__(self, data):
        self.out.write(data)
        self.seen += len(data)
        if time.monotonic() - self.ticked >= 1:
            self.ticked = time.monotonic()
            self.note(self.label, self.seen)
        self.tail = (self.tail + data)[-512:]
        if self.seen - self.last >= 64 * 1024 * 1024:
            self.last = self.seen
            self.progress(self.seen)

    def close(self):
        if isinstance(self.out, gzip.GzipFile):
            self.out.close()
        self.raw.close()


def _stream(t, cmd, stdin, path, level, log, label, human):
    w = _Writer(path, level, lambda n: log(f'{label}: {human(n)} so far'))
    from .backups import ToolOutput
    said = ToolOutput(log)
    try:
        r = t.stream(cmd, w, stdin=stdin, idle_timeout=1800, err_sink=said)
    finally:
        said.flush()
        w.close()
    if r.rc != 0:
        try:
            os.remove(path)
        except OSError:
            pass
        raise ops.OpError((r.err or '').strip()[:1500] or f'The backup program stopped with exit code {r.rc}.')
    log(f'{label}: {human(w.size)}, SHA-256 {w.sha.hexdigest()}')
    return {'name': os.path.basename(path), 'size': w.size, 'sha256': w.sha.hexdigest(), 'complete': b'Dump completed' in w.tail}


def _pw(password):
    if '\n' in password or '\r' in password:
        raise ops.OpError('The database password contains a line break, so it cannot be passed to the server privately.')
    return (password + '\n').encode('utf-8')


_READ = 'IFS= read -r MYSQL_PWD || { echo "fleetwarden: the database password was not received" >&2; exit 125; }; export MYSQL_PWD; '


def run(t, ctx, server, spec, username, password, target, manifest, log, human):
    """Takes the backup into `target` (a folder here) and fills manifest['files']."""
    eid = ctx.profile['id']
    conn = f'{ops._tcp(ctx)} -u {quote(username)}'
    gz = spec['level'] if spec['compression'] == 'gzip' else None
    ext = '.sql' + ('.gz' if gz else '')
    folder, tool = _dump_tool(t, ctx)
    version = t.run(f'{quote(tool)} --version', timeout=20).out.strip()
    log(f"Using the server's own tools: {version or tool}")
    manifest['tool_version'] = version
    manifest['command'] = command_preview(spec, folder, username, eid, spec.get('database', '<database>'))
    if spec['kind'] == 'cluster':
        _physical(t, ctx, folder, conn, password, target, manifest, gz, log, human)
        return
    if spec['kind'] == 'all':
        log('Users and their rights (SHOW CREATE USER, SHOW GRANTS)')
        manifest['files'].append(_users(t, ctx, os.path.join(target, 'users.sql'), log))
        dbs = [r[0] for r in ops._rows(t, ctx, 'SHOW DATABASES') if r and r[0] and r[0].lower() not in SYSTEM_DBS]
    else:
        dbs = [spec['database']]
    for db in dbs:
        fname = re.sub(r'[^A-Za-z0-9._-]', '_', db) + ext
        log(f'Backing up database {db}')
        cmd = _READ + f'exec {quote(tool)} {conn} ' + ' '.join(quote(a) for a in dump_args(spec, db, eid))
        f = _stream(t, cmd, _pw(password), os.path.join(target, fname), gz, log, fname, human)
        if not f.pop('complete'):
            raise ops.OpError(f'The dump of {db} did not finish ("Dump completed" is missing at its end).')
        manifest['files'].append(f)


def _users(t, ctx, path, log):
    """Every account (except the server's own) as CREATE USER and GRANT statements, to restore them anywhere."""
    users = [r for r in ops._rows(t, ctx, "SELECT user, host FROM mysql.user WHERE user NOT IN ('mysql.sys','mysql.session','mysql.infoschema','mariadb.sys','') ORDER BY user, host") if len(r) > 1]
    lines = ['-- users and their rights, taken by FleetWarden', '']
    for user, host in users:
        who = "'%s'@'%s'" % (user.replace("'", "''"), host.replace("'", "''"))
        for stmt in (f'SHOW CREATE USER {who}', f'SHOW GRANTS FOR {who}'):
            try:
                for row in ops._rows(t, ctx, stmt):
                    lines.append(row[0].replace('CREATE USER ', 'CREATE USER IF NOT EXISTS ', 1) + ';')
            except ops.OpError as exc:
                lines.append(f'-- {stmt}: {exc.text.strip()[:200]}')
        lines.append('')
    data = '\n'.join(lines).encode('utf-8')
    with open(path, 'wb') as f:
        f.write(data)
    log(f'users.sql: {len(users)} account(s)')
    return {'name': 'users.sql', 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def _physical(t, ctx, folder, conn, password, target, manifest, gz, log, human):
    if t.name == 'ssh' and ctx.method != 'sudo':
        raise ops.OpError('A full instance backup reads the data folder as the database account and streams it unchanged, '
                          'which needs sudo. Choose sudo under Properties, Permissions (with su the stream would be altered by the terminal).')
    prog = 'mariadb-backup' if ctx.profile['id'] == 'mariadb' else 'xtrabackup'
    path = f'{folder}/{prog}'
    if t.run(f'test -x {quote(path)} || command -v {prog}', timeout=15).rc != 0:
        raise ops.OpError(f'{prog} is not installed on this server, so a physical backup is not possible here. '
                          + ('Install Percona XtraBackup (the version matching this MySQL), or take an "All databases and users" backup.'
                             if prog == 'xtrabackup' else 'Install the mariadb-backup package, or take an "All databases and users" backup.'))
    inner = _READ + f'exec {quote(path)} --backup --stream=xbstream --target-dir=/tmp {conn.replace("-h ", "--host=").replace(" -P ", " --port=").replace(" -u ", " --user=").replace("--protocol=tcp ", "")}'
    stdin = _pw(password)
    if t.name == 'ssh':
        # sudo reads a password line only when it asks for one: find out first, so the database password that
        # follows is never taken by sudo, nor sudo's taken as the database password
        needs = t.run('sudo -n true', timeout=20).rc != 0
        sudo_pw = (ctx.service_password() or getattr(t, 'password', None)) if needs else None
        if needs and not sudo_pw:
            raise ops.OpError('sudo asks for a password here: save it under Properties, Permissions.')
        if sudo_pw:
            cmd = f'cd / && sudo -S -p "" -u {quote(ctx.service_user)} -- sh -c {quote(inner)}'
            stdin = (sudo_pw + '\n').encode('utf-8') + stdin
        else:
            cmd = f'cd / && sudo -n -u {quote(ctx.service_user)} -- sh -c {quote(inner)}'
    else:
        cmd = inner
    name = 'instance.xbstream' + ('.gz' if gz else '')
    log(f'Taking an online physical backup of the whole instance ({prog})')
    f = _stream(t, cmd, stdin, os.path.join(target, name), gz, log, name, human)
    f.pop('complete', None)
    manifest['files'].append(f)


def verify_file(full, name):
    """(ok, detail) for a file of a MySQL / MariaDB backup: readable, and a dump that really finished."""
    if name.endswith('.xbstream') or name.endswith('.xbstream.gz'):
        opener = gzip.open if name.endswith('.gz') else open
        with opener(full, 'rb') as f:
            head = f.read(8)
            for _ in iter(lambda: f.read(1024 * 1024), b''):
                pass
        return head.startswith(b'XBSTCK01'), 'Checksum matches; an xbstream archive.' if head.startswith(b'XBSTCK01') else 'Not an xbstream archive.'
    if name == 'users.sql':
        return True, 'Checksum matches.'
    opener = gzip.open if name.endswith('.gz') else open
    tail = b''
    with opener(full, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            tail = (tail + block)[-512:]
    ok = b'Dump completed' in tail
    return ok, 'Checksum matches; the dump is complete.' if ok else 'The dump is incomplete ("Dump completed" is missing at its end).'


def restore_hint(name, port, user, engine_id):
    cli = 'mariadb' if engine_id == 'mariadb' else 'mysql'
    if name.startswith('instance.xbstream'):
        prog = 'mariadb-backup' if engine_id == 'mariadb' else 'xtrabackup'
        unzip = f'gunzip -c {name} | ' if name.endswith('.gz') else f'cat {name} | '
        return f'{unzip}mbstream -x -C <empty folder>  then  {prog} --prepare --target-dir=<that folder>  then stop the server and {prog} --copy-back --target-dir=<that folder>'
    if name.endswith('.gz'):
        return f'gunzip -c {name} | {cli} -h <host> -P {port} -u {user} -p' + ('' if name == 'users.sql.gz' else ' <database>')
    target = '' if name == 'users.sql' else ' <database>'
    return f'{cli} -h <host> -P {port} -u {user} -p{target} < {name}'
