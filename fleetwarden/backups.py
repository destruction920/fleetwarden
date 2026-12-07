"""
Backups of PostgreSQL servers, kept on the machine that runs the portal.

Always with the database server's OWN tools (pg_dump, pg_dumpall, pg_basebackup, pg_restore from the folder of the
running instance), so the version always matches whatever version that server runs. They run as the SSH login user,
sign in with the server's database user and password over TCP (the password is read from standard input, never on
a command line), and their output streams through the SSH connection into a file here. Nothing is installed on the
server and, except for the directory format (many files, see below), nothing is stored there.

One folder per backup:  <backup folder>/<server>/<YYYYMMDD-HHMMSS>_<kind>[_<database>]/
holding the backup file(s) and manifest.json (what, how, who, when, sizes, SHA-256 checksums, the exact command).

Kinds
  database  one database with pg_dump (custom, directory, tar or plain format)
  all       every database (pg_dump each, same options) plus roles and tablespaces (pg_dumpall --globals-only)
  cluster   the whole instance, online and physical, with pg_basebackup (tar, WAL included: -X fetch)
"""
import hashlib
import json
import os
import re
import shutil
import threading
import time

from . import backups_my, config, ops
from .transport.base import quote

FORMATS = [
    {'id': 'custom', 'flag': '-Fc', 'label': 'Custom (-Fc)', 'ext': '.dump', 'compress': True,
     'about': 'Recommended. One compressed file; restore everything or single schemas and tables, in any order, with pg_restore.'},
    {'id': 'directory', 'flag': '-Fd', 'label': 'Directory (-Fd)', 'ext': '.dir.tar', 'compress': True, 'parallel': True,
     'about': 'Fastest for big databases: several tables at once (-j). Written to a temporary folder on the server first, then copied here and removed there.'},
    {'id': 'tar', 'flag': '-Ft', 'label': 'Tar (-Ft)', 'ext': '.tar', 'compress': False,
     'about': 'A tar archive, restored with pg_restore. Not compressed.'},
    {'id': 'plain', 'flag': '-Fp', 'label': 'Plain SQL (-Fp)', 'ext': '.sql', 'compress': True,
     'about': 'A readable SQL script, restored with psql. Cannot restore single tables.'},
]
FORMAT = {f['id']: f for f in FORMATS}
CONTENT = {'all': [], 'schema': ['--schema-only'], 'data': ['--data-only']}
_NAME_RE = re.compile(r'^[A-Za-z0-9_.*$"-]{1,128}$')          # schema / table patterns as pg_dump takes them
_running = set()
_lock = threading.Lock()
# live progress of running backups, for the page: server -> {'id', 'file', 'bytes', 'started', 'at'}
_live = {}
_here = threading.local()            # which backup the current job thread is writing


def note(label, size):
    """Called by the writers while data arrives (at most about once a second)."""
    key = getattr(_here, 'key', None)
    if key:
        server, backup_id, started = key
        _live[server] = {'id': backup_id, 'file': label, 'bytes': size, 'started': started, 'at': time.time()}


class BackupError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


# ------------------------------------------------------------------ folder
def folder():
    """The backup folder on this machine, or None when it is not set."""
    return (config.get_settings().get('backup_dir') or '').strip() or None


def _server_folder(server_name):
    base = folder()
    if not base:
        raise BackupError('Choose the backup folder first (on this page, "Backup folder").', 'folder')
    path = os.path.normpath(os.path.join(base, re.sub(r'[^A-Za-z0-9._-]', '_', server_name)))
    os.makedirs(path, exist_ok=True)
    return path


# ------------------------------------------------------------------ options
def compressions(major):
    """What the server's pg_dump can compress with: gzip always, lz4 and zstd from PostgreSQL 16."""
    out = [{'id': 'none', 'label': 'None'}, {'id': 'gzip', 'label': 'gzip', 'levels': [1, 9], 'default_level': 6}]
    if major and major >= 16:
        out += [{'id': 'lz4', 'label': 'lz4 (fast)', 'levels': [1, 12], 'default_level': 1},
                {'id': 'zstd', 'label': 'zstd (small)', 'levels': [1, 19], 'default_level': 3}]
    return out


def options(major, engine_id='postgresql'):
    if engine_id in ('mysql', 'mariadb'):
        return backups_my.options(major, engine_id)
    return {'formats': FORMATS, 'compressions': compressions(major),
            'contents': [{'id': 'all', 'label': 'Everything'}, {'id': 'schema', 'label': 'Schema only (-s)'}, {'id': 'data', 'label': 'Data only (-a)'}],
            'kinds': [{'id': 'database', 'label': 'Single database'}, {'id': 'all', 'label': 'All databases and roles'},
                      {'id': 'cluster', 'label': 'Full cluster, online (physical)'}]}


def _names(text, field):
    out = [x.strip() for x in str(text or '').split(',') if x.strip()]
    for x in out:
        if not _NAME_RE.match(x):
            raise BackupError(f'"{x}" is not a valid name or pattern.', field)
    return out


def clean_spec(spec, major, engine_id='postgresql'):
    """Checks what the page asked for. -> the spec with only known, valid values."""
    if engine_id in ('mysql', 'mariadb'):
        return backups_my.clean_spec(spec, BackupError)
    kind = spec.get('kind')
    if kind not in ('database', 'all', 'cluster'):
        raise BackupError('Choose what to back up.', 'kind')
    out = {'kind': kind}
    if kind == 'database':
        db = str(spec.get('database') or '').strip()
        if not db or not re.match(r'^[A-Za-z0-9_][A-Za-z0-9_\-.$]{0,62}$', db):
            raise BackupError('Choose the database.', 'database')
        out['database'] = db
    comp = spec.get('compression') or 'none'
    allowed = {c['id']: c for c in compressions(major)}
    if comp not in allowed:
        raise BackupError(f'This server\'s pg_dump cannot compress with {comp}.', 'compression')
    level = spec.get('level')
    if comp != 'none':
        lo, hi = allowed[comp]['levels']
        level = int(level if level not in (None, '') else allowed[comp]['default_level'])
        if not lo <= level <= hi:
            raise BackupError(f'{comp} level must be {lo} to {hi}.', 'level')
    out.update(compression=comp, level=level if comp != 'none' else None)
    if kind == 'cluster':
        if comp not in ('none', 'gzip'):
            raise BackupError('A full cluster backup can be compressed with gzip only.', 'compression')
        return out
    fmt = spec.get('format') or 'custom'
    if fmt not in FORMAT:
        raise BackupError('Choose a format.', 'format')
    if comp != 'none' and not FORMAT[fmt]['compress']:
        raise BackupError(f'The {FORMAT[fmt]["label"]} format cannot be compressed.', 'compression')
    content = spec.get('content') or 'all'
    if content not in CONTENT:
        raise BackupError('Choose what to include.', 'content')
    jobs = int(spec.get('jobs') or 1)
    if not 1 <= jobs <= 16:
        raise BackupError('Parallel jobs must be 1 to 16.', 'jobs')
    if jobs > 1 and fmt != 'directory':
        raise BackupError('Parallel jobs need the Directory format.', 'jobs')
    out.update(format=fmt, content=content, jobs=jobs,
               include_schemas=_names(spec.get('include_schemas'), 'include_schemas'), exclude_schemas=_names(spec.get('exclude_schemas'), 'exclude_schemas'),
               include_tables=_names(spec.get('include_tables'), 'include_tables'), exclude_tables=_names(spec.get('exclude_tables'), 'exclude_tables'),
               no_owner=bool(spec.get('no_owner')), no_privileges=bool(spec.get('no_privileges')),
               clean_create=bool(spec.get('clean_create')) and fmt == 'plain')
    return out


# ------------------------------------------------------------------ commands
def _login(ctx):
    """(user, password, connection args) of the server's database user, over TCP to the server itself."""
    name = ctx.settings.get('db_credential')
    from . import credstore
    cred = credstore.get_store().reveal(name) if name else None
    if not cred:
        raise BackupError('Backups sign in with the database user and password: set them under Properties, Database sign-in.')
    if '\n' in cred['password'] or '\r' in cred['password']:
        raise BackupError('The database password contains a line break, so it cannot be passed to the server privately.')
    return cred['username'], cred['password'], f'{ops._tcp(ctx)} -U {quote(cred["username"])}'


def _with_password(cmd, password):
    """The command reads PGPASSWORD from its first input line: the password is never on a command line."""
    read = ('IFS= read -r PGPASSWORD || { echo "fleetwarden: the database password was not received" >&2; exit 125; }; '
            'export PGPASSWORD PGAPPNAME=fleetwarden-backup; ')
    return read + cmd, (password + '\n').encode('utf-8')


def _compress_args(spec, major):
    comp, level = spec['compression'], spec.get('level')
    if comp == 'none':
        return ['-Z', '0'] if spec.get('format') in ('custom', 'directory') else []
    if major and major >= 16:
        return [f'--compress={comp}:{level}']
    return ['-Z', str(level)]


def dump_args(spec, major, database):
    fmt = FORMAT[spec['format']]
    args = ['--verbose', fmt['flag'], *CONTENT[spec['content']], *_compress_args(spec, major)]
    for flag, key in (('-n', 'include_schemas'), ('-N', 'exclude_schemas'), ('-t', 'include_tables'), ('-T', 'exclude_tables')):
        for x in spec.get(key) or []:
            args += [flag, x]
    if spec.get('no_owner'):
        args.append('-O')
    if spec.get('no_privileges'):
        args.append('-x')
    if spec.get('clean_create'):
        args += ['--clean', '--if-exists', '--create']
    if spec.get('jobs', 1) > 1:
        args += ['-j', str(spec['jobs'])]
    return args + ['-d', database]


def command_preview(spec, major, bin_dir, user, database='<database>', engine_id='postgresql'):
    """What will run, as text for the page (never with a password)."""
    if engine_id in ('mysql', 'mariadb'):
        return backups_my.command_preview(spec, bin_dir, user, engine_id, database)
    tcp = '-h 127.0.0.1 -p <port>'
    if spec['kind'] == 'cluster':
        z = ' -z' if spec['compression'] == 'gzip' else ''
        return f'{bin_dir}/pg_basebackup {tcp} -U {user} -D - -Ft -X fetch -c fast{z}  > base.tar{".gz" if z else ""}'
    parts = ' '.join(quote(a) for a in dump_args(spec, major, database))
    if spec['format'] == 'directory':
        line = f'{bin_dir}/pg_dump {tcp} -U {user} {parts} -f <server temp folder>  (then copied here as one .tar)'
    else:
        line = f'{bin_dir}/pg_dump {tcp} -U {user} {parts}  > {database}{_file_ext(spec)}'
    if spec['kind'] == 'all':
        line = f'{bin_dir}/pg_dumpall {tcp} -U {user} --globals-only  > globals.sql\n' + line.replace(database, '<each database>')
    return line


def _file_ext(spec):
    ext = FORMAT[spec['format']]['ext']
    if spec['format'] == 'plain' and spec['compression'] != 'none':
        ext += {'gzip': '.gz', 'lz4': '.lz4', 'zstd': '.zst'}[spec['compression']]
    return ext


# ------------------------------------------------------------------ running
class _Writer:
    """Writes what arrives to a file, counting bytes and computing SHA-256 on the way."""

    def __init__(self, path, progress=None):
        self.f = open(path, 'wb')
        self.sha, self.size, self.progress, self.last = hashlib.sha256(), 0, progress, 0
        self.label, self.ticked = os.path.basename(path), 0
        note(self.label, 0)

    def __call__(self, data):
        self.f.write(data)
        self.sha.update(data)
        self.size += len(data)
        if time.monotonic() - self.ticked >= 1:
            self.ticked = time.monotonic()
            note(self.label, self.size)
        if self.progress and self.size - self.last >= 64 * 1024 * 1024:
            self.last = self.size
            self.progress(self.size)

    def close(self):
        self.f.close()


def _human(n):
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


class ToolOutput:
    """The backup tool's own messages (its --verbose output on standard error), cut into lines and written to the
    backup's log as they come: every table it dumps, every step it takes."""

    def __init__(self, log):
        self.log, self.buf, self.count = log, b'', 0

    def __call__(self, chunk):
        self.buf += chunk
        *lines, self.buf = self.buf.split(b'\n')
        for line in lines:
            self._line(line)

    def _line(self, raw):
        text = raw.decode('utf-8', 'replace').rstrip('\r').strip()
        if text:
            self.count += 1
            self.log(text)

    def flush(self):
        if self.buf:
            self._line(self.buf)
            self.buf = b''


def _stream_to(t, cmd, password, path, log, label):
    command, stdin = _with_password(cmd, password)
    w = _Writer(path, lambda n: log(f'{label}: {_human(n)} so far'))
    said = ToolOutput(log)
    try:
        r = t.stream(command, w, stdin=stdin, idle_timeout=1800, err_sink=said)
    finally:
        said.flush()
        w.close()
    if r.rc != 0:
        try:
            os.remove(path)
        except OSError:
            pass
        raise ops.OpError((r.err or '').strip()[:1500] or f'The backup program stopped with exit code {r.rc}.')
    log(f'{label}: {_human(w.size)}, SHA-256 {w.sha.hexdigest()}')
    return {'name': os.path.basename(path), 'size': w.size, 'sha256': w.sha.hexdigest()}


def _server_major(t, bin_dir):
    r = t.run(f'{quote(bin_dir + "/pg_dump")} --version', timeout=20)
    m = re.search(r'(\d+)', r.out or '') if r.rc == 0 else None
    if not m:
        raise ops.OpError(f'The server\'s pg_dump ({bin_dir}/pg_dump) could not be run by the login user: {(r.text or "").strip()[:300]}')
    return int(m.group(1)), (r.out or '').strip()


def _databases(t, ctx):
    rows = ops._rows(t, ctx, "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY datname")
    return [r[0] for r in rows if r and r[0]]


def _size(t, ctx, database=None):
    if ctx.profile['family'] == 'mysql':
        sql = ("SELECT coalesce(sum(data_length + index_length), 0) FROM information_schema.tables"
               + (f" WHERE table_schema = '{database}'" if database else ''))
    else:
        sql = (f"SELECT pg_database_size('{database}')" if database
               else 'SELECT sum(pg_database_size(datname))::bigint FROM pg_database')
    try:
        return int(ops._rows(t, ctx, sql)[0][0] or 0)
    except (ops.OpError, ValueError, IndexError):
        return 0


def run(t, ctx, server, spec, user, log):
    """Takes the backup described by `spec` (see clean_spec). -> the manifest."""
    with _lock:
        if server['name'] in _running:
            raise ops.OpError('A backup of this server is already running.')
        _running.add(server['name'])
    try:
        return _run(t, ctx, server, spec, user, log)
    except BackupError as exc:                      # shown like any failed operation, with its own words
        raise ops.OpError(exc.message) from exc
    finally:
        with _lock:
            _running.discard(server['name'])


def _what(spec):
    return {'database': f'database {spec.get("database")}', 'all': 'all databases', 'cluster': 'the full server (online, physical)'}[spec['kind']]


def _run(t, ctx, server, spec, user, log):
    """Every attempt gets its folder, its manifest and its log from the first step, so a backup that fails early
    (no sign-in, no space) is listed with its reason too."""
    stamp = time.strftime('%Y%m%d-%H%M%S')
    name = f'{stamp}_{spec["kind"]}' + (f'_{spec["database"]}' if spec['kind'] == 'database' else '')
    target = os.path.join(_server_folder(server['name']), re.sub(r'[^A-Za-z0-9._-]', '_', name))
    os.makedirs(target)
    lines = []

    def rec(text):
        """One line of this backup's own log (kept in backup.log and the manifest) and of the operation."""
        lines.append([time.time(), str(text)])
        log(text)
    _here.key = (server['name'], os.path.basename(target), time.time())
    manifest = {'id': os.path.basename(target), 'server': server['name'], 'kind': spec['kind'], 'spec': spec, 'by': user,
                'started': time.time(), 'pg_version': server.get('version') or '', 'tool_version': '',
                'host': server.get('address') or '', 'files': [], 'status': 'running', 'verified': None, 'command': '', 'log': lines}
    _write_manifest(target, manifest)
    my = ctx.profile['family'] == 'mysql'
    try:
        engine = f'{server["engine"]["name"]} {server.get("version") or ""}'.strip()
        rec(f'Backup of {_what(spec)} on {server["name"]} ({engine}) started by {user or "?"}')
        rec('Options: ' + ', '.join(f'{k}={v}' for k, v in spec.items() if v not in (None, '', [], False)))
        rec(f'Saving to {target}')
        username, password, conn = _login(ctx)
        rec(f'Signing in to the database as {username}')
        client = ops.find_client(t, ctx)
        bin_dir = client.rsplit('/', 1)[0]
        major = None
        if not my:
            major, manifest['tool_version'] = _server_major(t, bin_dir)
            rec(f'Using the server\'s own tools: {manifest["tool_version"]} in {bin_dir}')
            manifest['command'] = command_preview(spec, major, bin_dir, username, spec.get('database', '<database>'))
            rec('Command: ' + manifest['command'].replace('\n', ' ; '))
        estimate = _size(t, ctx, spec.get('database'))
        free = shutil.disk_usage(target).free
        rec(f'Database size about {_human(estimate)}; free space here {_human(free)}')
        if estimate and free < estimate * 0.5:
            raise ops.OpError(f'Not enough free space in {folder()}: {_human(free)} free, the database is about {_human(estimate)}.')
        if my:
            backups_my.run(t, ctx, server, spec, username, password, target, manifest, rec, _human)
            rec('Command: ' + (manifest.get('command') or '').replace('\n', ' ; '))
        elif spec['kind'] == 'cluster':
            z = ' -z' if spec['compression'] == 'gzip' else ''
            fname = 'base.tar' + ('.gz' if z else '')
            rec('Taking an online physical backup of the whole cluster (pg_basebackup)')
            manifest['files'].append(_stream_to(t, f'{quote(bin_dir + "/pg_basebackup")} {conn} --verbose -D - -Ft -X fetch -c fast{z}',
                                                password, os.path.join(target, fname), rec, fname))
        else:
            if spec['kind'] == 'all':
                rec('Roles and tablespaces (pg_dumpall --globals-only)')
                try:
                    manifest['files'].append(_stream_to(t, f'{quote(bin_dir + "/pg_dumpall")} {conn} --verbose --globals-only', password,
                                                        os.path.join(target, 'globals.sql'), rec, 'globals.sql'))
                except ops.OpError as exc:
                    if 'pg_authid' not in exc.text:
                        raise
                    rec('No right to read role passwords: taking the roles without their passwords (--no-role-passwords)')
                    manifest['files'].append(_stream_to(t, f'{quote(bin_dir + "/pg_dumpall")} {conn} --verbose --globals-only --no-role-passwords', password,
                                                        os.path.join(target, 'globals.sql'), rec, 'globals.sql'))
                dbs = _databases(t, ctx)
                rec(f'Databases: {", ".join(dbs)}')
            else:
                dbs = [spec['database']]
            for db in dbs:
                fname = re.sub(r'[^A-Za-z0-9._-]', '_', db) + _file_ext(spec)
                args = ' '.join(quote(a) for a in dump_args(spec, major, db))
                rec(f'Backing up database {db} ({FORMAT[spec["format"]]["label"]})')
                if spec['format'] == 'directory':
                    manifest['files'].append(_directory_dump(t, bin_dir, conn, args, password, os.path.join(target, fname), rec, fname, db))
                else:
                    manifest['files'].append(_stream_to(t, f'{quote(bin_dir + "/pg_dump")} {conn} {args}', password,
                                                        os.path.join(target, fname), rec, fname))
        manifest['status'] = 'done'
    except Exception as exc:
        manifest['status'], manifest['error'] = 'failed', (getattr(exc, 'text', None) or getattr(exc, 'message', None) or str(exc))[:1500]
        rec(f'FAILED: {manifest["error"]}')
        raise
    finally:
        _here.key = None
        _live.pop(server['name'], None)
        manifest['finished'] = time.time()
        manifest['seconds'] = round(manifest['finished'] - manifest['started'], 1)
        manifest['size'] = sum(f['size'] for f in manifest['files'])
        if manifest['status'] == 'done':
            rec(f'Done: {len(manifest["files"])} file(s), {_human(manifest["size"])} in {manifest["seconds"]} s')
        _write_manifest(target, manifest)
        _write_log(target, lines)
    return manifest


def _write_log(target, lines):
    """backup.log next to the backup files: the whole story of this backup, readable without the portal."""
    with open(os.path.join(target, 'backup.log'), 'w', encoding='utf-8') as f:
        for ts, text in lines:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts)) + '  ' + text.replace('\n', '\n                     ') + '\n')


def _directory_dump(t, bin_dir, conn, args, password, path, log, label, db):
    """Directory format writes many files, so it goes to a private temporary folder on the server first, is sent
    here as one tar stream, and the temporary folder is removed whatever happens."""
    r = t.run('mktemp -d /tmp/fleetwarden_backup.XXXXXX', timeout=20)
    tmp = r.out.strip()
    if r.rc != 0 or not tmp.startswith('/tmp/fleetwarden_backup.'):  # nosec B108 - checks the name mktemp made
        raise ops.OpError(f'Could not create a temporary folder on the server: {r.text}')
    try:
        free = t.run(f"df -Pk {quote(tmp)} | awk 'NR==2 {{print $4}}'", timeout=20).out.strip()
        log(f'Writing the directory backup to {tmp} on the server first ({_human(int(free) * 1024) if free.isdigit() else "?"} free there)')
        command, stdin = _with_password(f'{quote(bin_dir + "/pg_dump")} {conn} {args} -f {quote(tmp + "/" + db)}', password)
        said = ToolOutput(log)
        try:
            r = t.stream(command, lambda b: None, stdin=stdin, idle_timeout=24 * 3600, err_sink=said)
        finally:
            said.flush()
        if r.rc != 0:
            raise ops.OpError((r.err or '').strip()[-1500:] or f'pg_dump stopped with exit code {r.rc}.')
        w = _Writer(path, lambda n: log(f'{label}: {_human(n)} copied'))
        try:
            rr = t.stream(f'tar -C {quote(tmp)} -cf - {quote(db)}', w, idle_timeout=1800)
        finally:
            w.close()
        if rr.rc != 0:
            raise ops.OpError(f'Copying the backup from the server failed: {rr.err.strip()[:500]}')
        log(f'{label}: {_human(w.size)}, SHA-256 {w.sha.hexdigest()[:16]}...')
        return {'name': os.path.basename(path), 'size': w.size, 'sha256': w.sha.hexdigest()}
    finally:
        t.run(f'rm -rf {quote(tmp)}', timeout=120)
        log(f'Removed {tmp} from the server')


# ------------------------------------------------------------------ the list
def _write_manifest(target, manifest):
    tmp = os.path.join(target, 'manifest.json.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, os.path.join(target, 'manifest.json'))


def _path_of(server_name, backup_id):
    if not re.match(r'^[A-Za-z0-9._-]+$', backup_id or ''):
        raise BackupError('Unknown backup.')
    path = os.path.join(_server_folder(server_name), backup_id)
    if not os.path.isfile(os.path.join(path, 'manifest.json')):
        raise BackupError('This backup does not exist (any more).')
    return path


def list_backups(server_name):
    if not folder():
        return []
    base = os.path.join(folder(), re.sub(r'[^A-Za-z0-9._-]', '_', server_name))
    out = []
    for name in sorted(os.listdir(base), reverse=True) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, name, 'manifest.json'), encoding='utf-8') as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if m.get('status') == 'running' and name.split('_')[0] and server_name not in _running:
            m['status'] = 'failed'                     # the portal stopped while it ran
            m.setdefault('error', 'The portal stopped while this backup was running.')
        m['path'] = os.path.normpath(os.path.join(base, name))
        m['log_lines'] = len(m.pop('log', None) or [])
        live = _live.get(server_name)
        if m.get('status') == 'running' and live and live['id'] == m.get('id'):
            m['progress'] = live
        out.append(m)
    return out


def get(server_name, backup_id):
    with open(os.path.join(_path_of(server_name, backup_id), 'manifest.json'), encoding='utf-8') as f:
        return json.load(f)


def delete(server_name, backup_id):
    path = _path_of(server_name, backup_id)
    shutil.rmtree(path)


def verify(t, ctx, server_name, backup_id, log):
    """Checks every file: the checksum here, and that the server's own tools can read it (pg_restore --list for
    custom and tar, tar listing for directory and cluster backups). Nothing is restored."""
    path = _path_of(server_name, backup_id)
    m = get(server_name, backup_id)
    client = ops.find_client(t, ctx)
    bin_dir = client.rsplit('/', 1)[0]
    results = []
    for f in m['files']:
        full = os.path.join(path, f['name'])
        sha = hashlib.sha256()
        with open(full, 'rb') as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b''):
                sha.update(block)
        if sha.hexdigest() != f['sha256']:
            results.append({'file': f['name'], 'ok': False, 'detail': 'The checksum does not match: the file changed or is damaged.'})
            continue
        name = f['name']
        if ctx.profile['family'] == 'mysql':
            ok, detail = backups_my.verify_file(full, name)
            results.append({'file': name, 'ok': ok, 'detail': detail})
            log(f'{name}: {"ok" if ok else "PROBLEM"}')
            continue
        if name.endswith(('.dump', '.tar')) and not name.endswith('.dir.tar') and not name.startswith('base.tar'):
            check, what = f'{quote(bin_dir + "/pg_restore")} --list', 'objects'
        elif name.endswith(('.dir.tar', 'base.tar')):
            check, what = 'tar -tf -', 'files'
        elif name.startswith('base.tar') and name.endswith('.gz'):
            check, what = 'tar -tzf -', 'files'
        else:
            results.append({'file': name, 'ok': True, 'detail': 'Checksum matches.'})
            continue
        lines = []
        with open(full, 'rb') as fh:
            r = t.stream(check, lines.append, source=fh, idle_timeout=600)
        count = b''.join(lines).count(b'\n')
        ok = r.rc == 0 and count > 0
        results.append({'file': name, 'ok': ok, 'detail': f'Checksum matches; readable by the server\'s tools ({count} {what}).' if ok
                        else f'Not readable: {(r.err or "").strip()[:300]}'})
        log(f'{name}: {"ok" if ok else "NOT readable"}')
    m['verified'] = {'at': time.time(), 'ok': all(x['ok'] for x in results), 'results': results}
    now = time.time()
    m.setdefault('log', []).append([now, f'Check: {"all files are intact and readable" if m["verified"]["ok"] else "PROBLEMS FOUND"}'])
    m['log'] += [[now, f'Check: {x["file"]}: {x["detail"]}'] for x in results]
    _write_manifest(path, m)
    _write_log(path, m['log'])
    return m['verified']


def restore_hint(m, port, user, engine_id='postgresql'):
    """How to restore it by hand (the portal never restores by itself). Text only."""
    if engine_id in ('mysql', 'mariadb'):
        return [backups_my.restore_hint(f['name'], port, user, engine_id) for f in m['files']]
    out = []
    for f in m['files']:
        n = f['name']
        if n == 'globals.sql':
            out.append(f'psql -h <host> -p {port} -U {user} -d postgres -f globals.sql')
        elif n.startswith('base.tar'):
            out.append('Stop the target instance, empty its data folder, then: tar -x' + ('z' if n.endswith('.gz') else '')
                       + f'f {n} -C <data folder>  (and start it)')
        elif n.endswith('.dir.tar'):
            out.append(f'tar -xf {n}  then  pg_restore -h <host> -p {port} -U {user} -d <database> -j 4 --clean --if-exists <extracted folder>')
        elif n.endswith('.dump') or n.endswith('.tar'):
            out.append(f'pg_restore -h <host> -p {port} -U {user} -d <database> --clean --if-exists {n}')
        else:
            unzip = {'.gz': 'gunzip -c', '.lz4': 'lz4 -dc', '.zst': 'zstd -dc'}
            ext = os.path.splitext(n)[1]
            out.append(f'{unzip[ext]} {n} | psql -h <host> -p {port} -U {user} -d <database>' if ext in unzip
                       else f'psql -h <host> -p {port} -U {user} -d <database> -f {n}')
    return out


# ------------------------------------------------------------ what a physical (full cluster) backup needs
def physical_requirements(t, ctx):
    """Checked on the server before a full cluster / instance backup, without changing anything.
    -> {'ok', 'checks': [{'name', 'ok', 'detail', 'blocking'}]}. Not blocking: information only.

    PostgreSQL (pg_basebackup): wal_level replica or logical, a free WAL sender, a user with REPLICATION (or a
    superuser), a replication line in pg_hba.conf. Archive mode is NOT needed: the backup carries the WAL it needs
    (-X fetch) and restores the cluster as it was when the backup finished; archiving only adds restoring to a
    later moment (point in time).
    MySQL / MariaDB (xtrabackup / mariadb-backup): the program, sudo, and the backup privileges."""
    checks = []

    def add(name, ok, detail, blocking=True):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail, 'blocking': blocking})

    def one(sql):
        rows = ops._rows(t, ctx, sql, timeout=20)
        return rows[0] if rows else []
    if ctx.profile['family'] == 'postgresql':
        try:
            row = one("SELECT current_setting('wal_level'), current_setting('max_wal_senders'), "
                      "(SELECT count(*) FROM pg_stat_replication), current_setting('archive_mode'), "
                      "coalesce(current_setting('archive_command', true), ''), "
                      "(SELECT rolsuper OR rolreplication FROM pg_roles WHERE rolname = current_user), current_user, "
                      "coalesce(current_setting('wal_keep_size', true), current_setting('wal_keep_segments', true), '0')")
        except ops.OpError as exc:
            add('Database sign-in', False, f'The settings could not be read: {exc.text}')
            return {'ok': False, 'checks': checks}
        wal_level, senders, used, archive_mode, archive_cmd, may_replicate, user, keep = (row + [''] * 8)[:8]
        add('wal_level', wal_level in ('replica', 'logical'), f'{wal_level}: ' + (
            'enough for a base backup.' if wal_level in ('replica', 'logical')
            else 'a base backup needs replica or logical. Change wal_level (Server parameters) and restart the database.'))
        free = int(senders or 0) - int(used or 0)
        add('WAL sender free', free >= 1, f'max_wal_senders = {senders}, in use {used}: ' + (
            'one is free for the backup.' if free >= 1 else 'none is free. Raise max_wal_senders (needs a restart) or wait for a replica to disconnect.'))
        add('Replication right', may_replicate == 't', f'{user} ' + (
            'may take base backups (superuser or REPLICATION).' if may_replicate == 't'
            else f'has neither REPLICATION nor superuser. Run: ALTER ROLE {user} REPLICATION; or use a database login that has it.'))
        try:
            rules = ops._rows(t, ctx, "SELECT type, coalesce(address, ''), auth_method FROM pg_hba_file_rules "
                                      "WHERE error IS NULL AND 'replication' = ANY(database) AND type <> 'local' "
                                      f"AND ('all' = ANY(user_name) OR '{user}' = ANY(user_name)) ORDER BY line_number", timeout=20)
            usable = [r for r in rules if len(r) > 2 and r[2] != 'reject']
            add('pg_hba.conf replication line', bool(usable),
                ('Allows it: ' + '; '.join(f'{r[0]} replication {r[1] or "any"} {r[2]}' for r in usable[:3])) if usable
                else f'No line lets {user} make a replication connection over TCP. Add for example: host replication {user} 127.0.0.1/32 scram-sha-256 '
                     '(then reload the configuration).')
        except ops.OpError:
            add('pg_hba.conf replication line', True, 'Could not be read with this login (needs a superuser); the backup will show it if the line is missing.', blocking=False)
        on = archive_mode in ('on', 'always') and archive_cmd not in ('', '(disabled)')
        add('Archive mode (optional)', True, ('on: with the archived WAL, the cluster can also be restored to a moment after this backup.' if on else
             f'{archive_mode}: not needed for this backup, which restores the cluster as it was when it finished. Turn on archiving only for '
             'restoring to a later moment (point-in-time recovery).'), blocking=False)
        quiet = keep in ('0', '0MB', '0kB', '')
        add('WAL kept during the backup', True, (f'wal_keep_size = {keep}.' if not quiet else
             'wal_keep_size is 0. The WAL written during the backup is copied at its end (-X fetch); on a very busy server set '
             'wal_keep_size (e.g. 1GB) so it is still there.'), blocking=False)
    else:
        mariadb = ctx.profile['id'] == 'mariadb'
        prog = 'mariadb-backup' if mariadb else 'xtrabackup'
        found = t.run(f'command -v {prog} || ls /usr/bin/{prog} 2>/dev/null', timeout=15).out.strip()
        add(prog, bool(found), f'Installed: {found.splitlines()[0]}' if found else
            (f'Not installed. Install the {prog} package' if mariadb else 'Not installed. Install Percona XtraBackup (the version matching this MySQL)')
            + ', or take an "All databases and users" backup.')
        add('sudo', t.name != 'ssh' or ctx.method == 'sudo', 'The portal uses sudo.' if ctx.method == 'sudo' else
            'A physical backup reads the data folder and streams it unchanged, which needs sudo (with su the terminal would alter the stream). '
            'Choose sudo under Properties, Permissions.')
        try:
            grants = ' '.join(r[0] for r in ops._rows(t, ctx, 'SHOW GRANTS', timeout=20)).upper()
            need = ['RELOAD', 'PROCESS', 'LOCK TABLES'] + (['BINLOG MONITOR'] if mariadb else ['BACKUP_ADMIN', 'REPLICATION CLIENT'])
            missing = [g for g in need if g not in grants] if 'ALL PRIVILEGES ON *.*' not in grants else []
            add('Backup privileges', not missing, 'The database login has them.' if not missing else
                f'The database login lacks: {", ".join(missing)}. Grant them ON *.* to it.')
            log_bin = one('SELECT @@log_bin')
            add('Binary log (optional)', True, ('on: changes after this backup can be replayed from the binary logs (point in time).' if (log_bin or ['0'])[0] in ('1', 'ON')
                else 'off: not needed for this backup, which restores the instance as it was when it finished.'), blocking=False)
        except ops.OpError as exc:
            add('Backup privileges', False, f'Could not be read: {exc.text}')
    return {'ok': all(c['ok'] for c in checks if c['blocking']), 'checks': checks}
