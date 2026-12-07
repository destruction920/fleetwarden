"""
Database load, as a cloud portal's "Performance Insights": which sessions are active, what they wait for, and which
statement, user, client and database they belong to - sampled every second (by default), so the load can be shown
over time and cut by any of those.

How it samples: one database connection per server and minute reads the active sessions once per interval
(PostgreSQL: pg_stat_activity; MySQL / MariaDB: performance_schema threads and statements, or the process list when
performance_schema is off), then disconnects. Reads only. The portal's own sessions are left out.

What is kept (on the portal's disk, metrics/load.db): per minute, how many samples were taken and how many active
sessions were seen per wait / statement / user / client / database. Statement text is kept normalized: literal
values are replaced by ?, so no data values are stored.

"Average active sessions" (AAS) = sessions seen / samples taken. Above the number of CPUs, sessions queue.
"""
import hashlib
import logging
import math
import os
import re
import sqlite3
import threading
import time

from . import config, ops, transport

logger = logging.getLogger(__name__)

WINDOW = 60                     # seconds of sampling per connection
DIMENSIONS = {'wait': 'Waits', 'sql': 'Statements', 'user': 'Users', 'host': 'Clients', 'database': 'Databases'}
_COL = {'wait': 'wait', 'sql': 'sql', 'user': 'usr', 'host': 'host', 'database': 'db'}

_lock = threading.Lock()
_ready = set()
_status = {}                    # server -> {'at', 'ok', 'error', 'samples', 'source'}
_busy = set()
_next = {}                      # server -> earliest time of its next window
_thread = None
_stop = threading.Event()


# ------------------------------------------------------------------ settings
def settings():
    s = config.get_settings()
    try:
        every = int(s.get('load_sample_seconds', '1'))
    except ValueError:
        every = 1
    return {'enabled': s.get('load_sampling', 'on') == 'on', 'every': every if every in (1, 5, 10, 30) else 1}


def for_server(name):
    from . import metrics_collector
    own = (metrics_collector.overrides().get(name) or {}).get('load_sampling')
    fleet = settings()
    return {'sampling': (own == 'on') if own in ('on', 'off') else fleet['enabled'], 'sampling_source': 'server' if own in ('on', 'off') else 'fleet',
            'every': fleet['every']}


# ------------------------------------------------------------------ storage
def _path():
    folder = os.path.join(config.home(), 'metrics')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, 'load.db')


def _connect():
    path = _path()
    db = sqlite3.connect(path, timeout=15)
    if path not in _ready:
        with _lock:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS minutes (server TEXT NOT NULL, ts INTEGER NOT NULL, samples INTEGER NOT NULL, '
                       'vcpus INTEGER, PRIMARY KEY (server, ts)) WITHOUT ROWID')
            db.execute('CREATE TABLE IF NOT EXISTS load (server TEXT NOT NULL, ts INTEGER NOT NULL, wait TEXT NOT NULL, sql TEXT NOT NULL, '
                       'usr TEXT NOT NULL, host TEXT NOT NULL, db TEXT NOT NULL, n INTEGER NOT NULL, '
                       'PRIMARY KEY (server, ts, wait, sql, usr, host, db)) WITHOUT ROWID')
            db.execute('CREATE TABLE IF NOT EXISTS statements (server TEXT NOT NULL, sql TEXT NOT NULL, text TEXT NOT NULL, '
                       'last_seen INTEGER NOT NULL, PRIMARY KEY (server, sql)) WITHOUT ROWID')
            db.commit()
            _ready.add(path)
    return db


def write(server, minutes, counts, texts, vcpus=None):
    """minutes: {minute ts: samples}; counts: {(minute, wait, sql, user, host, db): n}; texts: {sql key: text}."""
    db = _connect()
    try:
        db.executemany('INSERT INTO minutes (server, ts, samples, vcpus) VALUES (?,?,?,?) '
                       'ON CONFLICT (server, ts) DO UPDATE SET samples = samples + excluded.samples, vcpus = coalesce(excluded.vcpus, vcpus)',
                       [(server, ts, n, vcpus) for ts, n in minutes.items()])
        db.executemany('INSERT INTO load (server, ts, wait, sql, usr, host, db, n) VALUES (?,?,?,?,?,?,?,?) '
                       'ON CONFLICT (server, ts, wait, sql, usr, host, db) DO UPDATE SET n = n + excluded.n',
                       [(server, *k, n) for k, n in counts.items()])
        now = int(time.time())
        db.executemany('INSERT INTO statements (server, sql, text, last_seen) VALUES (?,?,?,?) '
                       'ON CONFLICT (server, sql) DO UPDATE SET last_seen = excluded.last_seen',
                       [(server, k, v, now) for k, v in texts.items()])
        db.commit()
    finally:
        db.close()


def purge(older_than_ts, server=None):
    db = _connect()
    try:
        removed = 0
        for table in ('minutes', 'load'):
            q = f'DELETE FROM {table} WHERE ts < ?' + (' AND server = ?' if server else '')
            removed += db.execute(q, (int(older_than_ts), server) if server else (int(older_than_ts),)).rowcount
        q = 'DELETE FROM statements WHERE last_seen < ?' + (' AND server = ?' if server else '')
        db.execute(q, (int(older_than_ts), server) if server else (int(older_than_ts),))
        db.commit()
        return removed
    finally:
        db.close()


def rename_server(old, new):
    db = _connect()
    try:
        for table in ('minutes', 'load', 'statements'):
            db.execute(f'UPDATE {table} SET server = ? WHERE server = ?', (new, old))
        db.commit()
    finally:
        db.close()
    with _lock:
        _status.pop(old, None)
        _next.pop(old, None)


def delete_server(name):
    db = _connect()
    try:
        for table in ('minutes', 'load', 'statements'):
            db.execute(f'DELETE FROM {table} WHERE server = ?', (name,))
        db.commit()
    finally:
        db.close()
    with _lock:
        _status.pop(name, None)
        _next.pop(name, None)


# ------------------------------------------------------------------ sampling
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_NUMBER = re.compile(r'(?<![\w$.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b')
_LIST = re.compile(r'\b(IN\s*)\(\s*\?(?:\s*,\s*\?)+\s*\)', re.I)      # IN (?, ?, ?) -> IN (?, ...): one statement, any list length


def normalize(sql):
    """The statement with literal values replaced by ? (no data values are kept), spaces collapsed."""
    s = _LITERAL.sub('?', sql or '')
    s = _NUMBER.sub('?', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return _LIST.sub(r'\1(?, ...)', s)[:1000]


def _key(given, text):
    """A statement's key: the database's own id (PostgreSQL query id, MySQL digest), else a hash of its normalized text."""
    if given and given not in ('0', '-'):
        return given
    return 'h' + hashlib.sha1(normalize(text).encode('utf-8', 'replace'), usedforsecurity=False).hexdigest()[:16] if text else ''


def _my_wait(event, state):
    """MySQL / MariaDB: (wait class, wait) from performance_schema's current wait, else from the thread's state."""
    if event:
        parts = event.split('/')          # wait/io/file/innodb/innodb_data_file, wait/lock/metadata/sql/mdl, wait/synch/mutex/...
        kind = parts[1] if len(parts) > 1 else ''
        sub = parts[2] if len(parts) > 2 else ''
        cls = {'io': 'Network' if sub == 'socket' else 'IO', 'lock': 'Lock', 'synch': 'Synch'}.get(kind, kind.title() or 'Other')
        return f'{cls}:{"/".join(parts[2:])}'
    st = (state or '').strip()
    low = st.lower()
    if not st or low in ('executing', 'sending data', 'statistics', 'preparing', 'optimizing', 'init', 'starting', 'query end',
                         'end', 'updating', 'sorting result', 'creating sort index', 'copying to tmp table', 'removing tmp table',
                         'checking permissions', 'opening tables', 'closing tables', 'freeing items', 'cleaning up', 'system lock'):
        return 'CPU'
    if 'lock' in low:
        return f'Lock:{st}'
    if 'net' in low or 'client' in low:
        return f'Network:{st}'
    if 'waiting' in low:
        return f'Wait:{st}'
    return f'Other:{st}'


def _pg_sql(version_num):
    qid = "coalesce(query_id::text, '')" if version_num >= 140000 else "''"
    btype = "AND backend_type IN ('client backend', 'parallel worker') " if version_num >= 100000 else ''
    return ("SELECT 'S', extract(epoch FROM clock_timestamp())::bigint::text, '', '', '', '', '', '' UNION ALL "
            "SELECT 'A', '', coalesce(wait_event_type, 'CPU') || ':' || coalesce(wait_event, 'CPU'), " + qid + ", coalesce(usename, ''), "
            "coalesce(host(client_addr), 'local'), coalesce(datname, ''), left(regexp_replace(query, '\\s+', ' ', 'g'), 2000) "
            "FROM pg_stat_activity WHERE state = 'active' AND pid <> pg_backend_pid() " + btype +
            "AND coalesce(application_name, '') NOT IN ('fleetwarden-portal', 'dbfleet-portal');\n")


_MY_SKIP = "('Sleep', 'Daemon', 'Binlog Dump', 'Binlog Dump GTID', 'Slave_IO', 'Slave_SQL', 'Slave_worker', 'Killed')"


def _my_sql(ps):
    mark = "SELECT 'S', UNIX_TIMESTAMP(), '', '', '', '', '', '', '';\n"
    if ps:
        return mark + (
            "SELECT 'A', '', IFNULL((SELECT w.EVENT_NAME FROM performance_schema.events_waits_current w WHERE w.THREAD_ID = t.THREAD_ID "
            "AND w.END_EVENT_ID IS NULL AND w.EVENT_NAME <> 'idle' ORDER BY w.EVENT_ID DESC LIMIT 1), ''), IFNULL(s.DIGEST, ''), "
            "IFNULL(t.PROCESSLIST_USER, ''), IFNULL(SUBSTRING_INDEX(t.PROCESSLIST_HOST, ':', 1), ''), IFNULL(t.PROCESSLIST_DB, ''), "
            "LEFT(IFNULL(s.DIGEST_TEXT, IFNULL(s.SQL_TEXT, IFNULL(t.PROCESSLIST_INFO, ''))), 2000), IFNULL(t.PROCESSLIST_STATE, '') "
            "FROM performance_schema.threads t LEFT JOIN performance_schema.events_statements_current s "
            "ON s.THREAD_ID = t.THREAD_ID AND s.NESTING_EVENT_ID IS NULL "
            f"WHERE t.TYPE = 'FOREGROUND' AND t.PROCESSLIST_ID <> CONNECTION_ID() AND t.PROCESSLIST_COMMAND NOT IN {_MY_SKIP} "
            "AND IFNULL(t.PROCESSLIST_USER, '') NOT IN ('system user', 'event_scheduler');\n")
    return mark + (
        "SELECT 'A', '', '', '', IFNULL(USER, ''), IFNULL(SUBSTRING_INDEX(HOST, ':', 1), ''), IFNULL(DB, ''), LEFT(IFNULL(INFO, ''), 2000), "
        f"IFNULL(STATE, '') FROM information_schema.PROCESSLIST WHERE ID <> CONNECTION_ID() AND COMMAND NOT IN {_MY_SKIP} "
        "AND IFNULL(USER, '') NOT IN ('system user', 'event_scheduler');\n")


def _script_command(ctx, t):
    """A DbCommand that reads its SQL from the input (one connection for the whole window)."""
    client = ops.find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    db = ops._db_command(ctx, client, 'SELECT 1', database, readonly_seconds=30)
    one = ops.quote('SELECT 1')
    if ctx.profile['family'] == 'postgresql':
        return db.replace(f' -c {one}', '').replace(' --csv ', ' --csv -t ')
    return db.replace(f' -e {one}', '').replace(' --batch ', ' --batch --skip-column-names ')


def sample_window(t, ctx, seconds=WINDOW, every=1, state=None):
    """Samples the active sessions for `seconds`, every `every` seconds, over one connection.
    -> (minutes {ts: samples}, counts {(minute, wait, sql, user, host, db): n}, texts {sql: normalized text}, source)."""
    state = state if state is not None else {}
    family = ctx.profile['family']
    n = max(1, int(seconds // every))
    if family == 'postgresql':
        if 'version_num' not in state:
            state['version_num'] = int(ops._rows(t, ctx, "SELECT current_setting('server_version_num')", timeout=15)[0][0])
        one, pause, source = _pg_sql(state['version_num']), f'SELECT FROM pg_sleep({every});\n', 'pg_stat_activity'   # a row without columns: prints nothing
    else:
        if 'ps' not in state or state.get('ps_at', 0) < time.time() - 3600:
            state['ps'] = (ops._rows(t, ctx, 'SELECT @@performance_schema', timeout=15) or [['0']])[0][0] in ('1', 'ON')
            state['ps_at'] = time.time()
        one, pause = _my_sql(state['ps']), f'DO SLEEP({every});\n'
        source = 'performance_schema' if state['ps'] else 'process list'
    script = (one + pause) * n
    db = _script_command(ctx, t)
    # the statements go in a file the client reads (not through the input: a terminal, as su uses, stalls when a long
    # input is fed faster than the client reads it). They are read-only and hold no secret; the file is removed after.
    path = ops._stage(t, script.encode('utf-8'))
    try:
        r = ctx.run_db(t, db._replace(command=f'{db.command} < {ops.quote(path)}'), timeout=seconds + 60)
    finally:
        t.run('rm -f ' + ops.quote(path))
    if r.rc != 0:
        raise ops.OpError(re.sub(r'^(psql: error: |ERROR:\s*)', '', (r.text or '').strip()).strip()[:400] or 'The database did not answer.', 'database')
    if family == 'postgresql':
        import csv
        import io
        rows = [row for row in csv.reader(io.StringIO(r.out)) if row]
    else:
        rows = [line.split('\t') for line in r.out.splitlines() if line.strip()]
    minutes, counts, texts = {}, {}, {}
    minute = None
    for row in rows:
        if not row or row[0] not in ('S', 'A'):
            continue
        if row[0] == 'S':
            try:
                minute = int(float(row[1])) // 60 * 60
            except (ValueError, IndexError):
                minute = None
                continue
            minutes[minute] = minutes.get(minute, 0) + 1
            continue
        if minute is None:
            continue
        row = (row + [''] * 9)[:9]
        if family == 'postgresql':
            _, _, wait, given, user, host, dbname, text, _ = row
            wait = 'CPU' if wait == 'CPU:CPU' else wait
        else:
            _, _, event, given, user, host, dbname, text, st = row
            wait = _my_wait(event, st)
        sql = _key(given, text)
        if sql and sql not in texts:
            texts[sql] = normalize(text)
        k = (minute, wait, sql, user, host or 'local', dbname)
        counts[k] = counts.get(k, 0) + 1
    if not minutes:
        raise ops.OpError('No samples came back from the database.', 'database')
    return minutes, counts, texts, source


def _vcpus(t, state):
    if 'vcpus' not in state or state.get('vcpus_at', 0) < time.time() - 3600:
        try:
            out = t.run('nproc 2>/dev/null || getconf _NPROCESSORS_ONLN', timeout=15).out.strip().splitlines()
            state['vcpus'] = int(out[0]) if out and out[0].isdigit() else None
        except (transport.TransportError, IndexError, ValueError):
            state['vcpus'] = None
        state['vcpus_at'] = time.time()
    return state['vcpus']


_states = {}


def sample_server(server, seconds=WINDOW):
    """One window for one server; stores the result. -> its status entry."""
    name = server['name']
    started = time.time()
    entry = {'at': started, 'ok': False, 'error': None, 'samples': 0, 'source': None}
    with _lock:
        state = _states.setdefault(name, {})
    try:
        with transport.open_for_server(server, connect_timeout=8) as t:
            ctx = ops.Context(server)
            vcpus = _vcpus(t, state)
            minutes, counts, texts, entry['source'] = sample_window(t, ctx, seconds, for_server(name)['every'], state)
        write(name, minutes, counts, texts, vcpus)
        entry['ok'], entry['samples'] = True, sum(minutes.values())
    except (transport.TransportError, ops.OpError) as exc:
        entry['error'] = exc.text[:400]
    except Exception as exc:  # noqa: BLE001 - one server must never stop the sampler
        logger.exception('Database load: sampling %s crashed', name)
        entry['error'] = f'Unexpected error: {exc}'[:400]
    with _lock:
        _status[name] = entry
        # a failure (database stopped, password missing) is tried again after 5 minutes, not every minute
        _next[name] = time.time() + (0 if entry['ok'] else 300)
    return entry


def status(name):
    with _lock:
        return dict(_status.get(name) or {})


def _due(servers):
    now = time.time()
    with _lock:
        return [s for s in servers if s['enabled'] and s['engine'].get('known') and not s.get('conflict') and s['name'] not in _busy
                and _next.get(s['name'], 0) <= now and for_server(s['name'])['sampling']]


_slots = threading.BoundedSemaphore(16)      # at most this many servers sampled at the same time


def _run(server):
    try:
        sample_server(server)
    finally:
        with _lock:
            _busy.discard(server['name'])
        _slots.release()


def _loop(list_servers):
    # daemon threads: stopping the portal never waits for a sampling window to end (a window only reads)
    last_purge = 0
    while not _stop.is_set():
        try:
            servers = list_servers()
            for s in _due(servers):
                if not _slots.acquire(blocking=False):
                    break                                    # all slots busy: the rest wait for the next round
                with _lock:
                    _busy.add(s['name'])
                threading.Thread(target=_run, args=(s,), name=f'dbload-{s["name"]}', daemon=True).start()
            if time.time() - last_purge > 3600:
                from . import metrics_collector
                for s in servers:
                    purge(time.time() - metrics_collector.for_server(s['name'])['retention_days'] * 86400, s['name'])
                last_purge = time.time()
        except Exception:  # noqa: BLE001
            logger.exception('Database load: round failed')
        _stop.wait(5)


def start(list_servers):
    from .metrics_collector import background_allowed
    global _thread
    if not background_allowed() or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(list_servers,), name='dbload', daemon=True)
    _thread.start()
    logger.info('Database load sampling started (every %ss while on; stored in %s)', settings()['every'], _path())


def stop():
    _stop.set()


# ------------------------------------------------------------------ reading
def _filter(filters):
    where, args = '', []
    for dim, value in (filters or {}).items():
        if dim in _COL and value is not None:
            where += f' AND {_COL[dim]} = ?'
            args.append(value)
    return where, args


def load(server, since, until, group='wait', points=120, filters=None, top=8, step=None):
    """The load between `since` and `until` cut by `group`:
    {'buckets': [ts...], 'step', 'groups': [{'key', 'label', 'values': [AAS or None per bucket], 'aas'}], 'total': [...],
     'samples', 'vcpus', 'avg_aas', 'max_aas'}."""
    group = group if group in _COL else 'wait'
    since, until = int(since), int(until)
    # the time granularity: asked for (whole minutes), else about `points` points over the range
    step = max(60, int(math.ceil(step / 60.0)) * 60) if step else max(60, int(math.ceil((until - since) / max(1, points) / 60.0)) * 60)
    first = since // step * step
    buckets = list(range(first, until + 1, step))
    where, args = _filter(filters)
    col = _COL[group]
    db = _connect()
    try:
        samples = {b: n for b, n in db.execute('SELECT (ts / ?) * ?, SUM(samples) FROM minutes WHERE server = ? AND ts >= ? AND ts <= ? GROUP BY 1',
                                               (step, step, server, first, until))}
        vcpus = (db.execute('SELECT vcpus FROM minutes WHERE server = ? AND vcpus IS NOT NULL ORDER BY ts DESC LIMIT 1', (server,)).fetchone() or [None])[0]
        totals = db.execute(f'SELECT {col}, SUM(n) FROM load WHERE server = ? AND ts >= ? AND ts <= ?{where} GROUP BY 1 ORDER BY 2 DESC',
                            (server, first, until, *args)).fetchall()
        keep = [k for k, _ in totals[:top]]
        per = {}
        for b, key, n in db.execute(f'SELECT (ts / ?) * ?, {col}, SUM(n) FROM load WHERE server = ? AND ts >= ? AND ts <= ?{where} GROUP BY 1, 2',
                                    (step, step, server, first, until, *args)):
            k = key if key in keep else '__other__'
            per.setdefault(k, {})
            per[k][b] = per[k].get(b, 0) + n
        texts = dict(db.execute('SELECT sql, text FROM statements WHERE server = ?', (server,))) if group == 'sql' else {}
    finally:
        db.close()
    all_samples = sum(samples.values())
    groups = []
    for k in keep + (['__other__'] if '__other__' in per else []):
        vals = [(round(per.get(k, {}).get(b, 0) / samples[b], 3) if samples.get(b) else None) for b in buckets]
        n = sum(per.get(k, {}).values())
        groups.append({'key': None if k == '__other__' else k, 'label': 'Other' if k == '__other__' else label(group, k, texts),
                       'values': vals, 'aas': round(n / all_samples, 3) if all_samples else 0})
    total = [(round(sum(per.get(k, {}).get(b, 0) for k in per) / samples[b], 3) if samples.get(b) else None) for b in buckets]
    seen = sum(n for _, n in totals)
    return {'buckets': buckets, 'step': step, 'group': group, 'groups': groups, 'total': total, 'samples': all_samples, 'vcpus': vcpus,
            'avg_aas': round(seen / all_samples, 3) if all_samples else None,
            'max_aas': max([v for v in total if v is not None], default=None)}


def label(group, key, texts=None):
    if group == 'sql':
        return (texts or {}).get(key) or key or '(no statement text)'
    if group == 'host':
        return key or 'local'
    return key or '(none)'


def top_items(server, since, until, group='sql', filters=None, limit=25):
    """The biggest contributors for one dimension: [{'key', 'label', 'aas', 'percent', 'by_wait': {wait class: AAS}}]."""
    group = group if group in _COL else 'sql'
    col = _COL[group]
    where, args = _filter(filters)
    db = _connect()
    try:
        samples = (db.execute('SELECT SUM(samples) FROM minutes WHERE server = ? AND ts >= ? AND ts <= ?', (server, int(since) // 60 * 60, int(until))).fetchone() or [0])[0] or 0
        rows = db.execute(f'SELECT {col}, wait, SUM(n) FROM load WHERE server = ? AND ts >= ? AND ts <= ?{where} GROUP BY 1, 2',
                          (server, int(since) // 60 * 60, int(until), *args)).fetchall()
        texts = dict(db.execute('SELECT sql, text FROM statements WHERE server = ?', (server,))) if group == 'sql' else {}
    finally:
        db.close()
    agg = {}
    for key, wait, n in rows:
        a = agg.setdefault(key, {'n': 0, 'waits': {}})
        a['n'] += n
        cls = wait.split(':', 1)[0]
        a['waits'][cls] = a['waits'].get(cls, 0) + n
    grand = sum(a['n'] for a in agg.values())
    out = []
    for key, a in sorted(agg.items(), key=lambda kv: -kv[1]['n'])[:limit]:
        out.append({'key': key, 'label': label(group, key, texts), 'aas': round(a['n'] / samples, 3) if samples else 0,
                    'percent': round(100.0 * a['n'] / grand, 1) if grand else 0,
                    'by_wait': {c: round(n / samples, 3) for c, n in sorted(a['waits'].items(), key=lambda kv: -kv[1])} if samples else {}})
    return out


def info(server):
    db = _connect()
    try:
        first, last, n = db.execute('SELECT MIN(ts), MAX(ts), COUNT(*) FROM minutes WHERE server = ?', (server,)).fetchone()
    finally:
        db.close()
    return {'first': first, 'last': last, 'minutes': n}
