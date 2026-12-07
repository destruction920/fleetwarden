"""
Readers for configuration files and client output, used when the portal asks a server for its settings.

  * PostgreSQL postgresql.conf   (active lines only, last definition wins)
  * MySQL / MariaDB my.cnf       ([mysqld]/[server]/[mariadb], follows !include one level deep via a callback)
  * `mysql --batch` output       (tab separated with backslash escapes)

They return rows in the portal's normalised parameter shape. File values are NOT necessarily what the
server is running with (ALTER SYSTEM, SET PERSIST and command-line options override files), which is why
file rows carry a category that says so.
"""
import csv
import io
import re

FILE_CATEGORY = 'config file (server unreachable - may not reflect ALTER SYSTEM, SET PERSIST or command-line options)'


def _row(name, value, unit='', category='', description='', vartype='', enumvals=None, min_val='', max_val='',
         context='', default=None, source='', pending_restart=False):
    """One parameter. `apply` says how a change takes effect: 'dynamic' (a reload), 'static' (a restart) or
    'readonly' (cannot be changed); '' when unknown (read from a file while the database is down)."""
    apply = {'postmaster': 'static', 'internal': 'readonly'}.get(context, 'dynamic' if context else '')
    return {'name': name, 'value': value, 'unit': unit, 'category': category, 'description': description,
            'vartype': vartype, 'enumvals': enumvals or [], 'min_val': min_val, 'max_val': max_val,
            'apply': apply, 'default': default, 'source': source, 'pending_restart': bool(pending_restart),
            'modified': default is not None and source not in ('', 'default', 'override') and value != default}


def parse_postgresql_conf(text):
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\s*(?:=|\s)\s*(.*)$", line)
        if not m:
            continue
        name, rest = m.group(1), m.group(2).strip()
        if name in ('include', 'include_if_exists', 'include_dir'):
            continue
        if rest.startswith("'"):
            end = re.search(r"(?<!')'(?!')", rest[1:])
            value = rest[1:1 + end.start()].replace("''", "'") if end else rest[1:]
        else:
            value = re.split(r'\s+#', rest, maxsplit=1)[0].strip()
        values[name] = value
    return [_row(n, v, category=FILE_CATEGORY) for n, v in sorted(values.items())]


def parse_my_cnf(text, include=None, _depth=0):
    """include(path_or_dir, is_dir) -> list of (text) for !include / !includedir lines (optional)."""
    sections = {'mysqld', 'server', 'mariadb'}
    options, active = {}, False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in '#;':
            continue
        m = re.match(r'^!(include|includedir)\s+(\S+)', line)
        if m:
            if include and _depth < 2:
                for sub in include(m.group(2), m.group(1) == 'includedir'):
                    for r in parse_my_cnf(sub, include, _depth + 1):
                        options[r['name']] = r['value']
            continue
        m = re.match(r'^\[(.+)\]$', line)
        if m:
            active = m.group(1).strip().lower() in sections
            continue
        if not active:
            continue
        key, sep, value = line.partition('=')
        key = key.strip().replace('-', '_')
        value = value.split(' #')[0].strip().strip('"\'') if sep else 'ON'
        if key:
            options[key] = value
    return [_row(n, v, category=FILE_CATEGORY) for n, v in sorted(options.items())]


_ESCAPES = {'t': '\t', 'n': '\n', 'r': '\r', '0': '\0', '\\': '\\', 'b': '\b', 'Z': '\x1a'}


def _unescape(text):
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == '\\' and i + 1 < len(text) and text[i + 1] in _ESCAPES:
            out.append(_ESCAPES[text[i + 1]])
            i += 2
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def mysql_batch_rows(text, header=True):
    """(columns, rows) from `mysql --batch` output."""
    lines = [ln for ln in text.split('\n') if ln != '']
    if not lines:
        return [], []
    cells = [[_unescape(c) for c in ln.split('\t')] for ln in lines]
    return (cells[0], cells[1:]) if header else ([], cells)


def _category(name):
    prefix = name.split('_', 1)[0].lower()
    return prefix if '_' in name and prefix else 'general'


# Variables a MySQL / MariaDB server only reports (they describe the build or the machine): never editable.
MY_READONLY = re.compile(r'^(version|version_\w+|have_\w+|hostname|protocol_version|license|lower_case_file_system|'
                         r'system_time_zone|large_page_size|large_files_support|server_uuid|basedir|character_sets_dir|'
                         r'plugin_dir|pid_file|socket|port|datadir|tmpdir|log_bin_basename|log_bin_index|relay_log_basename|'
                         r'relay_log_index|core_file|errmsg|in_transaction|last_insert_id|identity|warning_count|error_count)$')
_MY_CATEGORIES = [('InnoDB', r'^innodb_'), ('Replication and binary log', r'^(binlog|log_bin|log_replica|log_slave|sync_binlog|gtid|relay_log|'
                  r'replica|slave|rpl|master|source|server_id|enforce_gtid)'), ('Logging', r'^(log_|general_log|slow_|long_query)'),
                  ('Connections', r'^(max_connect|max_user_connect|connect_|wait_timeout|interactive_timeout|thread|back_log|net_|bind_address|skip_name)'),
                  ('Memory and caches', r'^(key_buffer|sort_buffer|join_buffer|read_buffer|read_rnd|tmp_table|max_heap|table_open|table_definition|query_cache)'),
                  ('Security', r'^(ssl_|tls_|require_secure|validate_password|default_authentication|password_|secure_)'),
                  ('Performance schema', r'^performance_schema'), ('Character sets', r'^(character_set|collation)'),
                  ('Time', r'^(time_zone|default_week|lc_time|explicit_defaults)'), ('Statements', r'^(sql_mode|max_allowed_packet|max_execution|max_statement|autocommit|transaction)')]


def my_category(name):
    for cat, pattern in _MY_CATEGORIES:
        if re.search(pattern, name):
            return cat
    return 'Other'


_MY_TYPES = {'BOOLEAN': 'enum', 'ENUM': 'enum', 'DOUBLE': 'real', 'VARCHAR': 'string', 'SET': 'string', 'FLAGSET': 'string'}


def mariadb_system_variables(text):
    """Rows from information_schema.SYSTEM_VARIABLES (MariaDB): name, global value, default, type, comment, min, max,
    allowed values, read-only. A read-only variable can still be set in the configuration file: it is static."""
    _, rows = mysql_batch_rows(text, header=False)
    out = []
    for r in rows:
        cell = lambda i, r=r: r[i] if len(r) > i and r[i] != 'NULL' else ''  # noqa: E731
        name, value, default, vtype = r[0].lower(), cell(1), cell(2), cell(3).upper()
        kind = _MY_TYPES.get(vtype.split()[0] if vtype else '', 'integer' if 'INT' in vtype else 'string')
        enum = ['ON', 'OFF'] if vtype == 'BOOLEAN' else ([x for x in cell(7).split(',') if x] if kind == 'enum' else [])
        context = 'internal' if MY_READONLY.match(name) else ('postmaster' if cell(8).upper() == 'YES' else 'user')
        out.append(_row(name, value, '', my_category(name), cell(4), kind, enum, cell(5), cell(6), context=context,
                        default=default, source='default' if value == default else 'configuration'))
    return out


def mysql_variables_info(text):
    """Rows from MySQL 8's performance_schema (name, value, min, max, source, persisted value). MySQL does not say
    which variables are read-only: the portal finds out when one is saved (SET PERSIST is refused, then it is saved
    for the next restart). A persisted value that differs from the running one waits for a restart."""
    _, rows = mysql_batch_rows(text, header=False)
    out = []
    for r in rows:
        cell = lambda i, r=r: r[i] if len(r) > i and r[i] != 'NULL' else ''  # noqa: E731
        name, value, persisted = r[0].lower(), cell(1), cell(5)
        lo, hi = cell(2), cell(3)
        numeric = lo not in ('', '0') or hi not in ('', '0')
        row = _row(name, value, '', my_category(name), '', 'integer' if numeric and value.lstrip('-').isdigit() else
                   ('enum' if value in ('ON', 'OFF') else 'string'), ['ON', 'OFF'] if value in ('ON', 'OFF') else [],
                   lo if numeric else '', hi if numeric else '', context='internal' if MY_READONLY.match(name) else '',
                   source=cell(4).lower(), pending_restart=bool(persisted) and persisted != value)
        row['modified'] = cell(4).upper() not in ('', 'COMPILED')
        if row['pending_restart']:
            row['file_value'] = persisted
        out.append(row)
    return out


def mysql_variables(text):
    """Rows from `SHOW GLOBAL VARIABLES` without a header."""
    _, rows = mysql_batch_rows(text, header=False)
    return [_row(r[0], r[1] if len(r) > 1 else '', category=_category(r[0])) for r in rows]


def postgres_settings_csv(text):
    """Rows from `psql --csv -t` of the pg_settings query (nine columns, no header)."""
    out = []
    for r in csv.reader(io.StringIO(text)):
        if not r:
            continue
        cell = lambda i, r=r: r[i] if len(r) > i else ''  # noqa: E731
        out.append(_row(r[0], cell(1), cell(2), cell(3), cell(4), cell(5), cell(6).split('|') if cell(6) else [], cell(7), cell(8),
                        context=cell(9), default=cell(10) if len(r) > 10 else None, source=cell(11), pending_restart=cell(12) == 't'))
    return out


def csv_result(text):
    """(columns, rows) of a `psql --csv` or converted result with a header row."""
    data = list(csv.reader(io.StringIO(text)))
    return (data[0], data[1:]) if data else ([], [])
