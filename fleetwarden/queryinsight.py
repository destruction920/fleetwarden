"""
Query performance, as a cloud portal's "Query Performance Insight": the statements that took the most time (from the
database's own statement statistics) and what runs right now. Reads only.

PostgreSQL: pg_stat_statements (the library loaded at start + the extension in the portal's default database).
MySQL / MariaDB: performance_schema.events_statements_summary_by_digest (on by default in MySQL; MariaDB needs
performance_schema = ON and a restart).
"""
from . import ops

ORDERS = {'total': 'Total time', 'mean': 'Average time', 'calls': 'Executions', 'rows': 'Rows', 'io': 'Disk reads', 'temp': 'Temporary data'}


def _pg_version(t, ctx):
    return int((ops._rows(t, ctx, "SELECT current_setting('server_version_num')", timeout=15) or [['0']])[0][0] or 0)


def status(t, ctx):
    """Whether statement statistics can be read, and if not, what is missing (for the "Turn on" steps)."""
    if ctx.profile['family'] == 'postgresql':
        loaded = (ops._rows(t, ctx, "SELECT current_setting('shared_preload_libraries')", timeout=15) or [['']])[0][0]
        libs = [x.strip() for x in loaded.split(',') if x.strip()]
        ext = ops._rows(t, ctx, "SELECT count(*) FROM pg_extension WHERE extname = 'pg_stat_statements'", timeout=15)[0][0] == '1'
        offered = ops._rows(t, ctx, "SELECT count(*) FROM pg_available_extensions WHERE name = 'pg_stat_statements'", timeout=15)[0][0] == '1'
        ok = 'pg_stat_statements' in libs and ext
        steps = []
        if not offered:
            steps.append('Install the PostgreSQL contrib package on the server (it brings pg_stat_statements).')
        if 'pg_stat_statements' not in libs:
            steps.append('Load the library at start: shared_preload_libraries = ' + ', '.join(libs + ['pg_stat_statements']) + ' (needs a restart).')
        if not ext:
            steps.append('Create the extension in the default database: CREATE EXTENSION pg_stat_statements.')
        return {'available': ok, 'source': 'pg_stat_statements', 'libraries': libs, 'library_loaded': 'pg_stat_statements' in libs,
                'extension': ext, 'offered': offered, 'steps': steps}
    on = (ops._rows(t, ctx, 'SELECT @@performance_schema', timeout=15) or [['0']])[0][0] in ('1', 'ON')
    return {'available': on, 'source': 'performance_schema', 'steps': [] if on else
            ['Turn on performance_schema = ON in the configuration (needs a restart).']}


def top(t, ctx, order='total', limit=25):
    """The statements that cost the most since the statistics were last reset."""
    limit = max(1, min(int(limit), 100))
    if ctx.profile['family'] == 'postgresql':
        new = _pg_version(t, ctx) >= 130000                    # total_time became total_exec_time in 13
        tot, mean, mx = ('total_exec_time', 'mean_exec_time', 'max_exec_time') if new else ('total_time', 'mean_time', 'max_time')
        by = {'total': tot, 'mean': mean, 'calls': 'calls', 'rows': 'rows', 'io': 'shared_blks_read', 'temp': 'temp_blks_written'}.get(order, tot)
        rows = ops._rows(t, ctx, (
            f"SELECT s.queryid, d.datname, r.rolname, s.calls, round(s.{tot}::numeric, 3), round(s.{mean}::numeric, 3), round(s.{mx}::numeric, 3), s.rows, "
            "s.shared_blks_hit, s.shared_blks_read, s.temp_blks_written, left(regexp_replace(s.query, '\\s+', ' ', 'g'), 3000) "
            "FROM pg_stat_statements s LEFT JOIN pg_database d ON d.oid = s.dbid LEFT JOIN pg_roles r ON r.oid = s.userid "
            f"ORDER BY s.{by} DESC NULLS LAST LIMIT {limit}"), timeout=30)
        total_all = float((ops._rows(t, ctx, f'SELECT coalesce(sum({tot}), 0) FROM pg_stat_statements', timeout=20) or [['0']])[0][0] or 0)
        out = []
        for r in rows:
            hit, read = int(r[8] or 0), int(r[9] or 0)
            out.append({'id': r[0], 'database': r[1], 'user': r[2], 'calls': int(r[3]), 'total_ms': float(r[4]), 'mean_ms': float(r[5]),
                        'max_ms': float(r[6]), 'rows': int(r[7]), 'cache_hit_percent': round(100.0 * hit / (hit + read), 2) if hit + read else None,
                        'temp_blocks': int(r[10] or 0), 'query': r[11], 'share_percent': round(100.0 * float(r[4]) / total_all, 2) if total_all else None})
        return out
    by = {'total': 'SUM_TIMER_WAIT', 'mean': 'AVG_TIMER_WAIT', 'calls': 'COUNT_STAR', 'rows': 'SUM_ROWS_SENT', 'io': 'SUM_ROWS_EXAMINED',
          'temp': 'SUM_CREATED_TMP_DISK_TABLES'}.get(order, 'SUM_TIMER_WAIT')
    rows = ops._rows(t, ctx, (
        "SELECT IFNULL(DIGEST, ''), IFNULL(SCHEMA_NAME, ''), COUNT_STAR, ROUND(SUM_TIMER_WAIT / 1000000000, 3), ROUND(AVG_TIMER_WAIT / 1000000000, 3), "
        "ROUND(MAX_TIMER_WAIT / 1000000000, 3), SUM_ROWS_SENT, SUM_ROWS_EXAMINED, SUM_CREATED_TMP_DISK_TABLES, SUM_NO_INDEX_USED, "
        "REPLACE(REPLACE(LEFT(IFNULL(DIGEST_TEXT, ''), 3000), '\\n', ' '), '\\t', ' ') "
        f"FROM performance_schema.events_statements_summary_by_digest ORDER BY {by} DESC LIMIT {limit}"), timeout=30)
    total_all = float((ops._rows(t, ctx, 'SELECT IFNULL(SUM(SUM_TIMER_WAIT) / 1000000000, 0) FROM performance_schema.events_statements_summary_by_digest',
                                 timeout=20) or [['0']])[0][0] or 0)
    return [{'id': r[0], 'database': r[1], 'user': '', 'calls': int(r[2]), 'total_ms': float(r[3]), 'mean_ms': float(r[4]), 'max_ms': float(r[5]),
             'rows': int(r[6]), 'rows_examined': int(r[7]), 'tmp_disk_tables': int(r[8]), 'no_index_used': int(r[9]), 'query': r[10],
             'share_percent': round(100.0 * float(r[3]) / total_all, 2) if total_all else None} for r in rows]


def running(t, ctx, limit=50):
    """What runs right now, longest first (not the portal's own reading)."""
    limit = max(1, min(int(limit), 200))
    if ctx.profile['family'] == 'postgresql':
        rows = ops._rows(t, ctx, (
            "SELECT pid, coalesce(usename, ''), coalesce(datname, ''), coalesce(application_name, ''), coalesce(client_addr::text, 'local'), "
            "state, coalesce(round(extract(epoch FROM now() - query_start)::numeric, 1), 0), coalesce(round(extract(epoch FROM now() - xact_start)::numeric, 1), 0), "
            "coalesce(wait_event_type || ': ' || wait_event, ''), left(regexp_replace(query, '\\s+', ' ', 'g'), 2000) "
            "FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid() AND state <> 'idle' "
            f"ORDER BY query_start NULLS LAST LIMIT {limit}"), timeout=20)
        return [{'id': r[0], 'user': r[1], 'database': r[2], 'application': r[3], 'client': r[4], 'state': r[5], 'seconds': float(r[6]),
                 'transaction_seconds': float(r[7]), 'waiting_for': r[8], 'query': r[9]} for r in rows]
    rows = ops._rows(t, ctx, (
        "SELECT ID, IFNULL(USER, ''), IFNULL(DB, ''), IFNULL(HOST, ''), IFNULL(COMMAND, ''), IFNULL(STATE, ''), TIME, "
        "REPLACE(REPLACE(LEFT(IFNULL(INFO, ''), 2000), '\\n', ' '), '\\t', ' ') FROM information_schema.PROCESSLIST "
        f"WHERE ID <> CONNECTION_ID() AND COMMAND NOT IN ('Sleep', 'Daemon', 'Binlog Dump') ORDER BY TIME DESC LIMIT {limit}"), timeout=20)
    return [{'id': r[0], 'user': r[1], 'database': r[2], 'application': '', 'client': r[3], 'state': (r[4] + (' - ' + r[5] if r[5] else '')),
             'seconds': float(r[6] or 0), 'transaction_seconds': None, 'waiting_for': '', 'query': r[7]} for r in rows]


def create_extension(t, ctx):
    """PostgreSQL: CREATE EXTENSION pg_stat_statements in the default database (after the library is loaded)."""
    client = ops.find_client(t, ctx)
    database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    r = ctx.run_db(t, ops._db_command(ctx, client, 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements', database), timeout=60)
    if r.rc != 0:
        raise ops.OpError(r.text.strip() or 'The extension could not be created.')
