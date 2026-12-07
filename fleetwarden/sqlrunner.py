"""
SQL reader: one read-only statement, run on many databases across many servers.

Servers are worked on in parallel (one connection each); the databases of one server are queried one after
another over that connection. Every query runs in a read-only session with a time limit and a row cap
(ops.run_query), after sqlguard has accepted the statement for that server's engine.

Progress is kept in memory for the page to poll: counters, a log, and the first PREVIEW_ROWS rows. Every row
is also appended to a file on the portal's own disk (<home>/runtime/sql_runs/<id>.jsonl, at most
MAX_FILE_BYTES), from which the CSV download is built; old runs are removed after KEEP_SECONDS.
"""
import csv
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import config, engines, metrics, ops, sqlguard, transport

logger = logging.getLogger(__name__)

PREVIEW_ROWS = 500
MAX_FILE_BYTES = 1024 ** 3            # 1 GB of results per run
KEEP_SECONDS = 24 * 3600
MAX_RUNS = 30
PARALLEL_SERVERS = 6
MYSQL_SYSTEM = {'information_schema', 'performance_schema', 'mysql', 'sys'}

_runs = {}
_lock = threading.Lock()


class RunError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _folder():
    path = os.path.join(config.runtime_dir(), 'sql_runs')
    os.makedirs(path, exist_ok=True)
    return path


# ------------------------------------------------------------------ database lists
def patterns(text):
    """'%-PROD, INTERNAL-%' -> compiled case-insensitive patterns (% = any text, _ = one character)."""
    out = []
    for part in (text or '').split(','):
        part = part.strip()
        if part:
            out.append(re.compile('^' + ''.join('.*' if c == '%' else '.' if c == '_' else re.escape(c) for c in part) + '$', re.I))
    return out


def matches(name, compiled):
    return not compiled or any(p.match(name) for p in compiled)


def list_databases(server, filter_text=''):
    """{'databases': [names], 'error': None} for one server, filtered by the patterns."""
    ctx = ops.Context(server)
    if metrics.needs_password(server, ctx):
        return {'databases': [], 'error': f'The Linux password of "{ctx.service_user}" is not saved for this server (Properties, Permissions).'}
    try:
        with transport.open_for_server(server, connect_timeout=10) as t:
            rows = ops.databases(t, ctx)
    except (transport.TransportError, ops.OpError) as exc:
        return {'databases': [], 'error': exc.text[:400]}
    compiled = patterns(filter_text)
    names = [r['name'] for r in rows if not (ctx.profile['family'] == 'mysql' and r['name'].lower() in MYSQL_SYSTEM)]
    return {'databases': sorted((n for n in names if matches(n, compiled)), key=str.lower), 'error': None}


# --------------------------------------------------------------------------- runs
class Run:
    def __init__(self, user, sql, plan, options):
        self.id = uuid.uuid4().hex[:16]
        self.user, self.sql, self.plan, self.options = user, sql, plan, options
        self.status, self.started, self.finished = 'running', time.time(), None
        self.total = sum(len(p['databases']) for p in plan if p['databases']) or 0
        self.done, self.rows, self.errors = 0, 0, 0
        self.columns, self.preview, self.log = [], [], []
        self.targets = {}          # (server, database) -> {'status': queued|running|ok|error|skipped, 'rows', 'ms', 'error'}
        for p in plan:
            for db in p['databases'] or []:
                self.targets[(p['server']['name'], db)] = {'status': 'queued', 'rows': 0, 'ms': None, 'error': None}
        self.file = os.path.join(_folder(), f'{self.id}.jsonl')
        self.bytes, self.truncated = 0, False
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def note(self, level, text):
        with self.lock:
            self.log.append({'ts': time.time(), 'level': level, 'text': text})

    def add(self, server, database, columns, rows, truncated_db):
        with self.lock:
            for c in columns:
                if c not in self.columns:
                    self.columns.append(c)
            with open(self.file, 'a', encoding='utf-8') as f:
                for r in rows:
                    if self.bytes >= MAX_FILE_BYTES:
                        self.truncated = True
                        break
                    line = json.dumps({'s': server, 'd': database, 'r': dict(zip(columns, r))}, ensure_ascii=False) + '\n'
                    f.write(line)
                    self.bytes += len(line.encode('utf-8'))
                    if len(self.preview) < PREVIEW_ROWS:
                        self.preview.append({'server': server, 'database': database, 'row': dict(zip(columns, r))})
                    self.rows += 1
            if truncated_db:
                self.log.append({'ts': time.time(), 'level': 'warn', 'text': f'{server} / {database}: only the first {self.options["max_rows"]} rows were kept'})

    def mark(self, server, database, **values):
        with self.lock:
            self.targets.setdefault((server, database), {'status': 'queued', 'rows': 0, 'ms': None, 'error': None}).update(values)

    def view(self, since=0):
        with self.lock:
            return {'id': self.id, 'status': self.status, 'started': self.started, 'finished': self.finished, 'user': self.user,
                    'total': self.total, 'done': self.done, 'rows': self.rows, 'errors': self.errors,
                    'columns': list(self.columns), 'preview': list(self.preview), 'truncated': self.truncated,
                    'log': self.log[since:], 'log_total': len(self.log), 'options': self.options,
                    'targets': [{'server': s, 'database': d, **v} for (s, d), v in sorted(self.targets.items(), key=lambda x: (x[0][0].lower(), x[0][1].lower()))]}


def _server_work(run, entry):
    server = entry['server']
    name = server['name']
    ctx = ops.Context(server)
    if metrics.needs_password(server, ctx):
        n = len(entry['databases'] or [])
        with run.lock:
            run.errors += max(n, 1)
            run.done += n
        run.note('error', f'{name}: the Linux password of "{ctx.service_user}" is not saved for this server (Properties, Permissions). Skipped.')
        for db in entry['databases'] or ['(all matching)']:
            run.mark(name, db, status='skipped', error=f'The Linux password of "{ctx.service_user}" is not saved for this server.')
        return
    try:
        with transport.open_for_server(server, connect_timeout=10) as t:
            databases = entry['databases']
            if databases is None:                  # "all matching databases": list them now, on this connection
                compiled = patterns(run.options['filter'])
                found = [r['name'] for r in ops.databases(t, ctx)]
                databases = sorted((n for n in found if matches(n, compiled) and not (ctx.profile['family'] == 'mysql' and n.lower() in MYSQL_SYSTEM)), key=str.lower)
                with run.lock:
                    run.total += len(databases)
                for db in databases:
                    run.mark(name, db)
                if not databases:
                    run.note('warn', f'{name}: no database matches the filter')
            for db in databases:
                if run.stop.is_set():
                    return
                run.note('info', f'running on {name} / {db}')
                run.mark(name, db, status='running')
                res = ops.run_query(t, ctx, run.sql[ctx.profile['family']], db, run.options['timeout_s'], run.options['max_rows'], as_reader=True)
                run.mark(name, db, status='ok' if res['ok'] else 'error', rows=len(res['rows']), ms=res['elapsed_ms'], error=None if res['ok'] else res['error'])
                if res['ok']:
                    run.add(name, db, res['columns'], res['rows'], res['truncated'])
                    n = len(res['rows'])
                    run.note('ok', f'{name} / {db}: {n} row{"" if n == 1 else "s"} in {res["elapsed_ms"]} ms')
                else:
                    with run.lock:
                        run.errors += 1
                    run.note('error', f'{name} / {db}: {res["error"]}')
                with run.lock:
                    run.done += 1
    except (transport.TransportError, ops.OpError) as exc:
        left = len(entry['databases']) if entry['databases'] is not None else 1
        with run.lock:
            run.errors += 1
            run.done += left if entry['databases'] is not None else 0
        run.note('error', f'{name}: {exc.text[:300]}')
        with run.lock:
            waiting = [k for k, v in run.targets.items() if k[0] == name and v['status'] in ('queued', 'running')]
        for _, db in waiting or [(name, '(server)')]:
            run.mark(name, db, status='error', error=exc.text[:300])


def _execute(run):
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(PARALLEL_SERVERS, len(run.plan))), thread_name_prefix='sql') as pool:
            list(pool.map(lambda e: _server_work(run, e), run.plan))
    except Exception as exc:  # noqa: BLE001 - a run must always finish with a status
        logger.exception('SQL run %s crashed', run.id)
        run.note('error', f'The run stopped unexpectedly: {exc}')
    with run.lock:
        run.status = 'stopped' if run.stop.is_set() else 'done'
        run.finished = time.time()
    run.note('info', f'Finished: {run.done} databases, {run.rows} rows, {run.errors} errors' + (' (stopped)' if run.stop.is_set() else ''))


def start(user, sql_text, servers, selection, options):
    """servers: the server views to run on. selection: {server name: [databases]} or a missing entry for
    'all databases matching the filter'. Returns the Run. Raises RunError."""
    if not servers:
        raise RunError('Select at least one server.', 'servers')
    sql, families = {}, {}
    for s in servers:
        if not s['engine'].get('known'):
            raise RunError(f'{s["name"]}: the engine is not set.', 'servers')
        prof = engines.get(s['engine']['id'])
        if not s['capabilities'].get('sql_query'):
            raise RunError(f'{s["name"]}: SQL is not available for {prof["name"]}.', 'servers')
        cleaned, err = sqlguard.validate_sql(sql_text, prof)
        if err:
            raise RunError(f'{err} ({prof["name"]})', 'sql')
        sql[prof['family']] = cleaned
        families[prof['family']] = prof['name']
    plan = []
    for s in servers:
        chosen = selection.get(s['name'])
        if chosen is not None:
            for db in chosen:
                _, err = sqlguard.validate_database(db)
                if err:
                    raise RunError(f'{s["name"]}: "{db}" is not a valid database name.', 'databases')
        plan.append({'server': s, 'databases': list(chosen) if chosen is not None else None})
    run = Run(user, sql, plan, options)
    with _lock:
        _cleanup()
        _runs[run.id] = run
    run.note('info', f'Starting on {len(servers)} server(s)' + (f', {run.total} database(s)' if all(p['databases'] is not None for p in plan) else ''))
    threading.Thread(target=_execute, args=(run,), name=f'sql-{run.id}', daemon=True).start()
    return run


def get(run_id):
    with _lock:
        return _runs.get(run_id)


def _cleanup():
    now = time.time()
    for rid, r in list(_runs.items()):
        if r.status != 'running' and (now - (r.finished or now) > KEEP_SECONDS or len(_runs) > MAX_RUNS):
            try:
                os.remove(r.file)
            except OSError:
                pass
            _runs.pop(rid, None)
    for name in os.listdir(_folder()):
        path = os.path.join(_folder(), name)
        if name.endswith('.jsonl') and name[:-6] not in _runs and now - os.path.getmtime(path) > KEEP_SECONDS:
            try:
                os.remove(path)
            except OSError:
                pass


def csv_chunks(run, with_server=True, with_database=True):
    """The whole result as CSV, built from the run's file: extra columns first, then every column seen."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow((['Server'] if with_server else []) + (['Database'] if with_database else []) + run.columns)
    yield '﻿' + buf.getvalue()
    if not os.path.exists(run.file):
        return
    with open(run.file, encoding='utf-8') as f:
        batch = []
        for line in f:
            item = json.loads(line)
            batch.append(([item['s']] if with_server else []) + ([item['d']] if with_database else []) + [item['r'].get(c, '') for c in run.columns])
            if len(batch) >= 2000:
                buf = io.StringIO()
                csv.writer(buf).writerows(batch)
                yield buf.getvalue()
                batch = []
        if batch:
            buf = io.StringIO()
            csv.writer(buf).writerows(batch)
            yield buf.getvalue()
