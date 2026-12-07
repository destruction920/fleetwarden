"""
Turns a database server's own log into entries a person can read and audit:
time, level, category, database, user, application, client and message (with DETAIL / HINT / STATEMENT lines
attached to the entry they belong to).

PostgreSQL logs are read the way the server writes them:
  * jsonlog (PostgreSQL 15+) and csvlog files carry every field: nothing is guessed;
  * the plain (stderr) log is split with the server's own `log_line_prefix`, turned into a pattern.
MySQL / MariaDB error logs have one fixed shape and are read with that.

The portal's own queries carry application_name "fleetwarden-portal" (health checks, metrics) and the SQL reader's
carry "fleetwarden-sql-reader", so the page can hide the portal's noise and an audit can tell them apart.
"""
import csv
import io
import json
import re

PORTAL_APPS = ('fleetwarden-portal', 'dbfleet-portal')      # dbfleet-portal: the name before the rename
LEVELS = ('PANIC', 'FATAL', 'ERROR', 'WARNING', 'NOTICE', 'INFO', 'LOG', 'DEBUG', 'DEBUG1', 'DEBUG2', 'DEBUG3', 'DEBUG4', 'DEBUG5')
ATTACHED = ('DETAIL', 'HINT', 'STATEMENT', 'CONTEXT', 'QUERY', 'LOCATION')
SEVERITY = {'PANIC': 'error', 'FATAL': 'error', 'ERROR': 'error', 'WARNING': 'warning', 'NOTICE': 'info', 'INFO': 'info',
            'LOG': 'info', 'NOTE': 'info', 'SYSTEM': 'info'}
_LEVEL_RE = re.compile(r'\b(' + '|'.join(LEVELS + ATTACHED) + r'):\s+')
_TS = r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\s?(?:[A-Z]{2,5}|[+-]\d{2}(?::?\d{2})?|Z))?'
_TS_RE = re.compile(r'^(' + _TS + r')\s*')
_JOURNAL_RE = re.compile(r'^(\S+)\s+\S+\s+[\w.@-]+\[\d+\]:\s?(.*)$')      # short-iso journal: time host prog[pid]: text

# ---------------------------------------------------------------- categories
_PG_CATEGORIES = [
    ('Authentication', r'password authentication failed|authentication failed for user|no pg_hba\.conf entry|pg_hba\.conf rejects|role "[^"]+" does not exist|Peer authentication failed'),
    ('Connections', r'^connection received|^connection authorized|^connection authenticated|^disconnection:|too many connections|remaining connection slots'),
    ('Slow queries', r'^duration: \d'),
    ('Statements', r'^statement: |^execute \S+: |^parse \S+: |^bind \S+: '),
    ('Locks', r'deadlock detected|still waiting for|acquired \w+Lock|lock timeout'),
    ('Checkpoints', r'^checkpoint|^restartpoint|checkpoints are occurring too frequently'),
    ('Autovacuum', r'^automatic (vacuum|analyze)|autovacuum'),
    ('Temporary files', r'^temporary file'),
    ('Server start and stop', r'database system is (ready|shut down)|database system was (shut down|interrupted)|received (fast|smart|immediate) shutdown|'
                              r'^shutting down|^starting PostgreSQL|^listening on|^redo (starts|done)|database system is starting up|'
                              r'all server processes terminated|terminating any other active server processes|server process .* was terminated'),
    ('Configuration', r'received SIGHUP|parameter "[^"]+" (changed|cannot be changed)|configuration file .* contains errors'),
    ('Replication', r'replication|wal receiver|wal sender|standby|archive command|archiver|recovery'),
    ('Scheduled jobs', r'^cron job|pg_cron'),
]
_MY_CATEGORIES = [
    ('Authentication', r'Access denied for user'),
    ('Connections', r'Aborted connection|Too many connections|Got an error reading communication packets'),
    ('Server start and stop', r'ready for connections|Shutdown complete|Starting (MySQL|MariaDB|mysqld)|Normal shutdown|Received SHUTDOWN|mysqld: Shutdown'),
    ('Storage engine', r'InnoDB'),
    ('Replication', r'[Ss]lave|[Rr]eplica|binlog|GTID'),
    ('Slow queries', r'slow query'),
]
_COMPILED = {'postgresql': [(c, re.compile(p, re.I)) for c, p in _PG_CATEGORIES],
             'mysql': [(c, re.compile(p, re.I)) for c, p in _MY_CATEGORIES]}


def categorize(entry, family):
    for cat, rx in _COMPILED.get(family, []):
        if rx.search(entry['message'] or ''):
            return cat
    return 'Errors' if entry['severity'] == 'error' else 'Warnings' if entry['severity'] == 'warning' else 'Other'


def _entry(ts=None, level='LOG', message='', **fields):
    level = (level or 'LOG').upper()
    e = {'ts': ts, 'level': level, 'severity': SEVERITY.get(level, 'debug' if level.startswith('DEBUG') else 'info'),
         'pid': None, 'user': None, 'db': None, 'app': None, 'client': None, 'sqlstate': None, 'message': message, 'extra': []}
    e.update({k: v for k, v in fields.items() if v not in (None, '', '[unknown]')})   # [unknown]: before the login finished
    return e


def _finish(entries, family):
    for e in entries:
        e['category'] = categorize(e, family)
        e['portal'] = (e.get('app') or '') in PORTAL_APPS
    return entries


# ------------------------------------------------------- log_line_prefix -> pattern
_ESCAPES = {
    't': r'(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?: [A-Za-z0-9+:-]+)?)',
    'm': r'(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+(?: [A-Za-z0-9+:-]+)?)',
    'n': r'(?P<ts>\d+\.\d+)',
    'p': r'(?P<pid>\d+)', 'P': r'(?:\d*)',
    'u': r'(?P<user>[^\s,@\]]*?)', 'd': r'(?P<db>[^\s,@\]]*?)', 'a': r'(?P<app>.*?)',
    'h': r'(?P<client>[^\s,\]]*?)', 'r': r'(?P<client>[^\s,\]]*?)',
    'l': r'\d*', 'c': r'[0-9a-f.]*', 'e': r'(?P<sqlstate>[0-9A-Z]{5})?', 'i': r'[A-Z ]*?', 'v': r'[0-9/]*', 'x': r'\d*',
    's': r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?: [A-Za-z0-9+:-]+)?', 'b': r'[\w ]*?', 'Q': r'-?\d*', 'L': r'[0-9a-fA-F.:]*',
}


def prefix_pattern(prefix):
    """The server's log_line_prefix as a pattern with named groups (ts, pid, user, db, app, client, sqlstate).
    Text after %q appears only on session lines, so it is optional."""
    if prefix is None:
        return None
    out, seen, i, optional = [], set(), 0, False
    while i < len(prefix):
        c = prefix[i]
        if c == '%' and i + 1 < len(prefix):
            k = prefix[i + 1]
            i += 2
            m = re.match(r'-?\d+', prefix[i - 1:])          # padding such as %-10u
            if m and m.group(0) != k:
                k = prefix[i - 1 + len(m.group(0))]
                i += len(m.group(0))
            if k == '%':
                out.append('%')
            elif k == 'q':
                out.append('(?:')
                optional = True
            else:
                part = _ESCAPES.get(k, r'.*?')
                for g in re.findall(r'\?P<(\w+)>', part):   # a field used twice: only the first one captures
                    if g in seen:
                        part = part.replace(f'?P<{g}>', '')
                    seen.add(g)
                out.append(part)
        else:
            out.append(re.escape(c))
            i += 1
    if optional:
        out.append(')?')
    try:
        return re.compile('^' + ''.join(out) + r'(?P<level>' + '|'.join(LEVELS + ATTACHED) + r'):\s+(?P<msg>.*)$')
    except re.error:
        return None


# ---------------------------------------------------------------- PostgreSQL
def parse_pg_stderr(lines, prefix=None):
    pat = prefix_pattern(prefix)
    entries = []
    for raw in lines:
        m = _JOURNAL_RE.match(raw)
        line = m.group(2) if m and _LEVEL_RE.search(m.group(2) or '') else raw
        g = pat.match(line) if pat else None
        if g:
            fields = {k: v for k, v in g.groupdict().items() if k not in ('level', 'msg') and v}
            level, msg = g.group('level'), g.group('msg')
        else:
            lm = _LEVEL_RE.search(line)
            if not lm:                                       # a continuation of the entry above (a long statement)
                if entries:
                    target = entries[-1]['extra'][-1] if entries[-1]['extra'] else None
                    if target:
                        target['text'] += '\n' + line
                    else:
                        entries[-1]['message'] += '\n' + line.strip()
                elif line.strip():
                    entries.append(_entry(message=line.strip()))
                continue
            head = line[:lm.start()]
            level, msg = lm.group(1), line[lm.end():]
            fields = {}
            tm = _TS_RE.match(head)
            if tm:
                fields['ts'] = tm.group(1).strip()
            elif m:
                fields['ts'] = m.group(1)
            pm = re.search(r'\[(\d+)\]', head)
            if pm:
                fields['pid'] = pm.group(1)
            for key, name in (('user', 'user'), ('db', 'db'), ('app', 'app'), ('client', 'client'), ('host', 'client'), ('database', 'db')):
                km = re.search(r'\b' + key + r'=([^\s,]*)', head)
                if km and km.group(1) and name not in fields:
                    fields[name] = km.group(1)
        if level in ATTACHED and entries and (not fields.get('pid') or fields.get('pid') == entries[-1].get('pid')):
            entries[-1]['extra'].append({'label': level.title(), 'text': msg})
            continue
        if not fields.get('ts') and entries and level in ('NOTICE', 'INFO'):
            entries[-1]['extra'].append({'label': level.title(), 'text': msg})   # output of a job, printed under it
            continue
        entries.append(_entry(fields.pop('ts', None), level, msg, **fields))
    return _finish(entries, 'postgresql')


_CSV_COLUMNS = ['log_time', 'user_name', 'database_name', 'process_id', 'connection_from', 'session_id', 'session_line_num',
                'command_tag', 'session_start_time', 'virtual_transaction_id', 'transaction_id', 'error_severity', 'sql_state_code',
                'message', 'detail', 'hint', 'internal_query', 'internal_query_pos', 'context', 'query', 'query_pos', 'location',
                'application_name', 'backend_type', 'leader_pid', 'query_id']


def _structured(rec):
    e = _entry(rec.get('timestamp') or rec.get('log_time'), rec.get('error_severity') or 'LOG', rec.get('message') or '',
               pid=str(rec.get('pid') or rec.get('process_id') or '') or None, user=rec.get('user') or rec.get('user_name'),
               db=rec.get('dbname') or rec.get('database_name'), app=rec.get('application_name'),
               client=rec.get('remote_host') or rec.get('connection_from'), sqlstate=rec.get('state_code') or rec.get('sql_state_code'))
    for key, label in (('detail', 'Detail'), ('hint', 'Hint'), ('context', 'Context'), ('statement', 'Statement'), ('query', 'Statement'),
                       ('internal_query', 'Query')):
        if rec.get(key):
            e['extra'].append({'label': label, 'text': str(rec[key])})
    if rec.get('backend_type'):
        e['backend'] = rec['backend_type']
    return e


def parse_pg_json(lines):
    entries = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue                                         # the first line of a tail can be cut in half
        if isinstance(rec, dict):
            entries.append(_structured(rec))
    return _finish(entries, 'postgresql')


def parse_pg_csv(lines):
    entries = []
    reader = csv.reader(io.StringIO('\n'.join(lines)))
    try:
        for row in reader:
            if len(row) < 14 or not re.match(r'\d{4}-\d{2}-\d{2}', row[0] or ''):
                continue                                     # a record cut by the tail
            entries.append(_structured(dict(zip(_CSV_COLUMNS, row))))
    except csv.Error:
        pass
    return _finish(entries, 'postgresql')


# --------------------------------------------------------------- MySQL / MariaDB
_MY_RE = re.compile(r'^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\s?\d{1,2}:\d{2}:\d{2}(?:\.\d+)?Z?)\s+(?P<thread>\d+)?\s*\[(?P<level>\w+)\]\s*(?:\[[^\]]*\]\s*)*(?P<msg>.*)$')


def parse_mysql(lines):
    entries = []
    for raw in lines:
        m = _JOURNAL_RE.match(raw)
        line = m.group(2) if m else raw
        g = _MY_RE.match(line)
        if g:
            lvl = g.group('level').upper()
            entries.append(_entry(g.group('ts'), {'NOTE': 'NOTE', 'SYSTEM': 'SYSTEM'}.get(lvl, lvl), g.group('msg'), pid=g.group('thread')))
        elif entries and line.strip():
            entries[-1]['message'] += '\n' + line.strip()
        elif line.strip():
            entries.append(_entry(message=line.strip()))
    return _finish(entries, 'mysql')


def parse(lines, family, fmt='stderr', prefix=None):
    if family != 'postgresql':
        return parse_mysql(lines)
    if fmt == 'jsonlog':
        return parse_pg_json(lines)
    if fmt == 'csvlog':
        return parse_pg_csv(lines)
    return parse_pg_stderr(lines, prefix)


# ------------------------------------------------- what the server is set to record
def recording(settings):
    """What the PostgreSQL logging parameters say will be in the log, for the audit panel."""
    s = settings or {}
    if not s:
        return []
    on = lambda k: str(s.get(k, '')).lower() in ('on', 'true', '1')  # noqa: E731
    ms = lambda k: int(s[k]) if str(s.get(k, '')).lstrip('-').isdigit() else None  # noqa: E731
    slow, av, temp = ms('log_min_duration_statement'), ms('log_autovacuum_min_duration'), ms('log_temp_files')

    def span(v):                                            # 600000 -> "10 min", 2500 -> "2.5 s", 250 -> "250 ms"
        if v >= 60000 and v % 60000 == 0:
            return f'{v // 60000} min'
        if v >= 1000:
            return f'{v / 1000:g} s'
        return f'{v} ms'
    items = [
        {'what': 'Connections', 'param': 'log_connections', 'on': on('log_connections'), 'value': s.get('log_connections')},
        {'what': 'Disconnections (with session length)', 'param': 'log_disconnections', 'on': on('log_disconnections'), 'value': s.get('log_disconnections')},
        {'what': 'Slow queries', 'param': 'log_min_duration_statement', 'on': slow is not None and slow >= 0,
         'value': 'off' if slow is None or slow < 0 else ('every query' if slow == 0 else f'over {span(slow)}')},
        {'what': 'Statements', 'param': 'log_statement', 'on': s.get('log_statement', 'none') != 'none',
         'value': {'none': 'none', 'ddl': 'schema changes (DDL)', 'mod': 'DDL and data changes', 'all': 'every statement'}.get(s.get('log_statement'), s.get('log_statement'))},
        {'what': 'Checkpoints', 'param': 'log_checkpoints', 'on': on('log_checkpoints'), 'value': s.get('log_checkpoints')},
        {'what': 'Lock waits', 'param': 'log_lock_waits', 'on': on('log_lock_waits'), 'value': s.get('log_lock_waits')},
        {'what': 'Autovacuum', 'param': 'log_autovacuum_min_duration', 'on': av is not None and av >= 0,
         'value': 'off' if av is None or av < 0 else ('every run' if av == 0 else f'runs over {span(av)}')},
        {'what': 'Temporary files', 'param': 'log_temp_files', 'on': temp is not None and temp >= 0,
         'value': 'off' if temp is None or temp < 0 else ('all' if temp == 0 else f'over {temp} kB')},
        {'what': 'Messages from level', 'param': 'log_min_messages', 'on': True, 'value': s.get('log_min_messages')},
        {'what': 'Failing statements from level', 'param': 'log_min_error_statement', 'on': True, 'value': s.get('log_min_error_statement')},
    ]
    return [i for i in items if i['value'] is not None]


def in_window(entries, window):
    """The entries written inside the time range. Log times are the server's own clock: times ending in Z (or +00)
    are UTC, the others local; lines without a readable time go with the entry before them."""
    if not window:
        return entries
    out, keep = [], False
    for e in entries:
        ts = str(e.get('ts') or '')
        if len(ts) >= 19 and ts[:4].isdigit():
            utc = ts.endswith('Z') or '+00' in ts[19:]
            lo, hi = window['utc'] if utc else window['local']
            keep = lo <= ts[:19].replace('T', ' ') <= hi
        if keep:
            out.append(e)
    return out


_TEMPLATE = [(re.compile(r"'[^']*'"), "'?'"), (re.compile(r'"[^"]*"'), '"?"'), (re.compile(r'\b0x[0-9a-fA-F]+\b'), '#'),
             (re.compile(r'\b\d+(\.\d+)?\b'), '#'), (re.compile(r'\s+'), ' ')]


def template(message):
    """A message with its varying parts (numbers, quoted values) replaced: messages that differ only there count together."""
    text = (message or '')[:300]
    for rx, sub in _TEMPLATE:
        text = rx.sub(sub, text)
    return text.strip()


def templates(entries, top=20):
    """The most frequent message templates: [{template, count, level, first, last, example, category}]."""
    groups = {}
    for e in entries:
        k = template(e.get('message'))
        g = groups.setdefault(k, {'template': k, 'count': 0, 'level': e.get('level'), 'first': e.get('ts'), 'last': e.get('ts'),
                                  'example': (e.get('message') or '')[:500], 'category': e.get('category')})
        g['count'] += 1
        g['last'] = e.get('ts') or g['last']
    return sorted(groups.values(), key=lambda g: -g['count'])[:top]
