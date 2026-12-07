"""
What the troubleshooting guides read from the database right now (like a cloud portal's "Troubleshooting guides").
The charts of a guide come from the portal's own metrics; these are the parts only the database can tell, read live
and read-only: long transactions, who blocks whom, what sessions wait for, who is connected, vacuum and what holds
it back (PostgreSQL), purge lag and lock waits (MySQL / MariaDB), memory and temporary-data settings.
"""
from . import ops

SECTIONS = ('long_transactions', 'blocking', 'waits', 'connections', 'memory_settings', 'temp', 'autovacuum', 'vacuum_blockers')


def _pg(ctx):
    return ctx.profile['family'] == 'postgresql'


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def long_transactions(t, ctx):
    """Open transactions, oldest first (they hold locks; on PostgreSQL they also stop vacuum)."""
    if _pg(ctx):
        rows = ops._rows(t, ctx, (
            "SELECT pid, coalesce(usename, ''), coalesce(datname, ''), coalesce(application_name, ''), coalesce(client_addr::text, 'local'), "
            "coalesce(state, ''), round(extract(epoch FROM now() - xact_start)::numeric, 1), coalesce(round(extract(epoch FROM now() - state_change)::numeric, 1), 0), "
            "coalesce(age(backend_xmin)::text, ''), coalesce(wait_event_type || ': ' || wait_event, ''), left(regexp_replace(query, '\\s+', ' ', 'g'), 1500) "
            "FROM pg_stat_activity WHERE xact_start IS NOT NULL AND pid <> pg_backend_pid() AND backend_type = 'client backend' "
            "ORDER BY xact_start LIMIT 25"), timeout=20)
        return [{'id': r[0], 'user': r[1], 'database': r[2], 'application': r[3], 'client': r[4], 'state': r[5], 'seconds': _num(r[6]),
                 'in_state_seconds': _num(r[7]), 'xmin_age': r[8], 'waiting_for': r[9], 'query': r[10]} for r in rows]
    rows = ops._rows(t, ctx, (
        "SELECT t.trx_mysql_thread_id, IFNULL(p.USER, ''), IFNULL(p.DB, ''), IFNULL(p.HOST, ''), t.trx_state, "
        "TIMESTAMPDIFF(SECOND, t.trx_started, NOW()), t.trx_rows_locked, t.trx_rows_modified, "
        "REPLACE(REPLACE(LEFT(IFNULL(t.trx_query, IFNULL(p.INFO, '')), 1500), '\\n', ' '), '\\t', ' ') "
        "FROM information_schema.INNODB_TRX t LEFT JOIN information_schema.PROCESSLIST p ON p.ID = t.trx_mysql_thread_id "
        "ORDER BY t.trx_started LIMIT 25"), timeout=20)
    return [{'id': r[0], 'user': r[1], 'database': r[2], 'client': r[3], 'state': r[4], 'seconds': _num(r[5]), 'rows_locked': r[6],
             'rows_modified': r[7], 'query': r[8]} for r in rows]


def blocking(t, ctx):
    """Sessions waiting for a lock, and the session holding it."""
    if _pg(ctx):
        rows = ops._rows(t, ctx, (
            "SELECT a.pid, coalesce(a.usename, ''), coalesce(a.datname, ''), round(extract(epoch FROM now() - a.query_start)::numeric, 1), "
            "left(regexp_replace(a.query, '\\s+', ' ', 'g'), 800), b.pid, coalesce(b.usename, ''), coalesce(b.state, ''), "
            "coalesce(round(extract(epoch FROM now() - b.xact_start)::numeric, 1), 0), left(regexp_replace(b.query, '\\s+', ' ', 'g'), 800) "
            "FROM pg_stat_activity a CROSS JOIN LATERAL unnest(pg_blocking_pids(a.pid)) AS bp(pid) JOIN pg_stat_activity b ON b.pid = bp.pid "
            "ORDER BY a.query_start LIMIT 50"), timeout=20)
        return [{'waiting_id': r[0], 'waiting_user': r[1], 'database': r[2], 'waiting_seconds': _num(r[3]), 'waiting_query': r[4],
                 'blocking_id': r[5], 'blocking_user': r[6], 'blocking_state': r[7], 'blocking_transaction_seconds': _num(r[8]),
                 'blocking_query': r[9]} for r in rows]
    tail = ("SELECT r.trx_mysql_thread_id, TIMESTAMPDIFF(SECOND, r.trx_wait_started, NOW()), "
            "REPLACE(REPLACE(LEFT(IFNULL(r.trx_query, ''), 800), '\\n', ' '), '\\t', ' '), b.trx_mysql_thread_id, "
            "TIMESTAMPDIFF(SECOND, b.trx_started, NOW()), REPLACE(REPLACE(LEFT(IFNULL(b.trx_query, ''), 800), '\\n', ' '), '\\t', ' ') ")
    try:      # MySQL 8+: performance_schema.data_lock_waits
        rows = ops._rows(t, ctx, tail + (
            "FROM performance_schema.data_lock_waits w JOIN information_schema.INNODB_TRX b ON b.trx_id = w.BLOCKING_ENGINE_TRANSACTION_ID "
            "JOIN information_schema.INNODB_TRX r ON r.trx_id = w.REQUESTING_ENGINE_TRANSACTION_ID LIMIT 50"), timeout=20)
    except ops.OpError:   # MariaDB (and MySQL 5.7): information_schema.INNODB_LOCK_WAITS
        rows = ops._rows(t, ctx, tail + (
            "FROM information_schema.INNODB_LOCK_WAITS w JOIN information_schema.INNODB_TRX b ON b.trx_id = w.blocking_trx_id "
            "JOIN information_schema.INNODB_TRX r ON r.trx_id = w.requesting_trx_id LIMIT 50"), timeout=20)
    return [{'waiting_id': r[0], 'waiting_seconds': _num(r[1]), 'waiting_query': r[2], 'blocking_id': r[3],
             'blocking_transaction_seconds': _num(r[4]), 'blocking_query': r[5]} for r in rows]


def waits(t, ctx):
    """What the working sessions are doing right now, grouped (CPU = running, not waiting)."""
    if _pg(ctx):
        rows = ops._rows(t, ctx, (
            "SELECT coalesce(wait_event_type, 'CPU'), coalesce(wait_event, 'running'), count(*) FROM pg_stat_activity "
            "WHERE state = 'active' AND backend_type = 'client backend' AND pid <> pg_backend_pid() GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 30"), timeout=20)
        return [{'type': r[0], 'event': r[1], 'sessions': int(r[2])} for r in rows]
    rows = ops._rows(t, ctx, (
        "SELECT COMMAND, IFNULL(NULLIF(STATE, ''), 'running'), COUNT(*) FROM information_schema.PROCESSLIST "
        "WHERE COMMAND NOT IN ('Sleep', 'Daemon') AND ID <> CONNECTION_ID() GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 30"), timeout=20)
    return [{'type': r[0], 'event': r[1], 'sessions': int(r[2])} for r in rows]


def connections(t, ctx):
    """Who is connected: by user, database, application, client address and state."""
    if _pg(ctx):
        rows = ops._rows(t, ctx, (
            "SELECT coalesce(usename, ''), coalesce(datname, ''), coalesce(application_name, ''), coalesce(host(client_addr), 'local'), "
            "coalesce(state, ''), count(*), coalesce(round(max(extract(epoch FROM now() - backend_start))::numeric, 0), 0) FROM pg_stat_activity "
            "WHERE backend_type = 'client backend' AND pid <> pg_backend_pid() GROUP BY 1, 2, 3, 4, 5 ORDER BY 6 DESC LIMIT 50"), timeout=20)
        return [{'user': r[0], 'database': r[1], 'application': r[2], 'client': r[3], 'state': r[4], 'count': int(r[5]),
                 'oldest_seconds': _num(r[6])} for r in rows]
    rows = ops._rows(t, ctx, (
        "SELECT IFNULL(USER, ''), IFNULL(DB, ''), '', SUBSTRING_INDEX(IFNULL(HOST, ''), ':', 1), COMMAND, COUNT(*), MAX(TIME) "
        "FROM information_schema.PROCESSLIST WHERE ID <> CONNECTION_ID() GROUP BY 1, 2, 4, 5 ORDER BY 6 DESC LIMIT 50"), timeout=20)
    return [{'user': r[0], 'database': r[1], 'application': r[2], 'client': r[3], 'state': r[4], 'count': int(r[5]),
             'oldest_seconds': _num(r[6])} for r in rows]


def _settings(t, ctx, names):
    if _pg(ctx):
        q = ', '.join(f"'{n}'" for n in names)
        rows = ops._rows(t, ctx, f"SELECT name, setting, coalesce(unit, ''), short_desc FROM pg_settings WHERE name IN ({q}) ORDER BY name", timeout=20)
        return [{'name': r[0], 'value': r[1] + (f' ({r[2]})' if r[2] else ''), 'description': r[3]} for r in rows]
    q = ', '.join(f"'{n}'" for n in names)
    rows = ops._rows(t, ctx, f'SHOW GLOBAL VARIABLES WHERE Variable_name IN ({q})', timeout=20)
    return [{'name': r[0], 'value': r[1] if len(r) > 1 else '', 'description': ''} for r in rows]


def memory_settings(t, ctx):
    if _pg(ctx):
        return {'settings': _settings(t, ctx, ['shared_buffers', 'work_mem', 'maintenance_work_mem', 'effective_cache_size', 'max_connections',
                                               'huge_pages', 'temp_buffers', 'autovacuum_work_mem', 'max_parallel_workers'])}
    return {'settings': _settings(t, ctx, ['innodb_buffer_pool_size', 'max_connections', 'tmp_table_size', 'max_heap_table_size', 'sort_buffer_size',
                                           'join_buffer_size', 'read_buffer_size', 'key_buffer_size', 'table_open_cache', 'thread_cache_size'])}


def temp(t, ctx):
    """Temporary data: per database (PostgreSQL), the settings that decide it, and the statements that write the most."""
    from . import queryinsight
    out = {}
    if _pg(ctx):
        rows = ops._rows(t, ctx, "SELECT datname, temp_files, temp_bytes FROM pg_stat_database WHERE datname IS NOT NULL ORDER BY temp_bytes DESC LIMIT 30", timeout=20)
        out['databases'] = [{'database': r[0], 'temp_files': int(r[1] or 0), 'temp_bytes': int(r[2] or 0)} for r in rows]
        out['settings'] = _settings(t, ctx, ['work_mem', 'hash_mem_multiplier', 'temp_file_limit', 'log_temp_files', 'temp_tablespaces'])
    else:
        out['settings'] = _settings(t, ctx, ['tmp_table_size', 'max_heap_table_size', 'internal_tmp_mem_storage_engine', 'temptable_max_ram',
                                             'sort_buffer_size', 'join_buffer_size'])
    try:
        st = queryinsight.status(t, ctx)
        out['queries'] = queryinsight.top(t, ctx, 'temp', 15) if st['available'] else []
        out['statistics'] = st['available']
    except ops.OpError:
        out['queries'], out['statistics'] = [], False
    return out


def autovacuum(t, ctx):
    """PostgreSQL: the tables with most dead rows (portal's default database), vacuums running now, how old each
    database's oldest transaction ID is, and the autovacuum settings."""
    if not _pg(ctx):
        return {}
    tables = ops._rows(t, ctx, (
        "SELECT schemaname || '.' || relname, n_live_tup, n_dead_tup, "
        "round(100.0 * n_dead_tup / greatest(n_live_tup + n_dead_tup, 1), 1), coalesce(to_char(last_autovacuum, 'YYYY-MM-DD HH24:MI'), ''), "
        "coalesce(to_char(last_vacuum, 'YYYY-MM-DD HH24:MI'), ''), coalesce(to_char(last_autoanalyze, 'YYYY-MM-DD HH24:MI'), ''), autovacuum_count "
        "FROM pg_stat_user_tables ORDER BY n_dead_tup DESC LIMIT 25"), timeout=20)
    running = ops._rows(t, ctx, (
        "SELECT p.pid, coalesce(a.datname, ''), p.relid::regclass::text, p.phase, p.heap_blks_total, p.heap_blks_scanned, "
        "round(extract(epoch FROM now() - a.xact_start)::numeric, 0) FROM pg_stat_progress_vacuum p LEFT JOIN pg_stat_activity a ON a.pid = p.pid"), timeout=20)
    dbs = ops._rows(t, ctx, "SELECT datname, age(datfrozenxid), round(100.0 * age(datfrozenxid) / 2147483647, 2) FROM pg_database ORDER BY 2 DESC", timeout=20)
    return {'tables': [{'table': r[0], 'live': int(r[1] or 0), 'dead': int(r[2] or 0), 'dead_percent': _num(r[3]), 'last_autovacuum': r[4],
                        'last_vacuum': r[5], 'last_autoanalyze': r[6], 'autovacuums': int(r[7] or 0)} for r in tables],
            'running': [{'id': r[0], 'database': r[1], 'table': r[2], 'phase': r[3],
                         'progress_percent': round(100.0 * int(r[5] or 0) / int(r[4]), 1) if int(r[4] or 0) else None,
                         'seconds': _num(r[6])} for r in running],
            'databases': [{'database': r[0], 'xid_age': int(r[1] or 0), 'wraparound_percent': _num(r[2])} for r in dbs],
            'settings': _settings(t, ctx, ['autovacuum', 'autovacuum_max_workers', 'autovacuum_naptime', 'autovacuum_vacuum_scale_factor',
                                           'autovacuum_vacuum_threshold', 'autovacuum_vacuum_cost_limit', 'autovacuum_freeze_max_age',
                                           'maintenance_work_mem'])}


def vacuum_blockers(t, ctx):
    """PostgreSQL: what keeps vacuum from removing dead rows - the oldest snapshot still needed. Sessions with an
    old transaction, prepared transactions nobody finished, replication slots and standbys that report old rows."""
    if not _pg(ctx):
        return {}
    sessions = ops._rows(t, ctx, (
        "SELECT pid, coalesce(usename, ''), coalesce(datname, ''), coalesce(state, ''), age(backend_xmin), "
        "coalesce(round(extract(epoch FROM now() - xact_start)::numeric, 0), 0), left(regexp_replace(query, '\\s+', ' ', 'g'), 600) "
        "FROM pg_stat_activity WHERE backend_xmin IS NOT NULL ORDER BY age(backend_xmin) DESC LIMIT 15"), timeout=20)
    prepared = ops._rows(t, ctx, "SELECT gid, owner, database, to_char(prepared, 'YYYY-MM-DD HH24:MI'), age(transaction) FROM pg_prepared_xacts ORDER BY prepared LIMIT 20", timeout=20)
    slots = ops._rows(t, ctx, (
        "SELECT slot_name, slot_type, active, coalesce(age(xmin)::text, ''), coalesce(age(catalog_xmin)::text, '') FROM pg_replication_slots "
        "ORDER BY greatest(coalesce(age(xmin), 0), coalesce(age(catalog_xmin), 0)) DESC"), timeout=20)
    standbys = ops._rows(t, ctx, (
        "SELECT coalesce(application_name, ''), coalesce(host(client_addr), ''), state, coalesce(age(backend_xmin)::text, '') FROM pg_stat_replication "
        "ORDER BY age(backend_xmin) DESC NULLS LAST"), timeout=20)
    return {'sessions': [{'id': r[0], 'user': r[1], 'database': r[2], 'state': r[3], 'xmin_age': int(r[4] or 0), 'transaction_seconds': _num(r[5]),
                          'query': r[6]} for r in sessions],
            'prepared': [{'gid': r[0], 'owner': r[1], 'database': r[2], 'prepared': r[3], 'xid_age': int(r[4] or 0)} for r in prepared],
            'slots': [{'slot': r[0], 'type': r[1], 'active': r[2] == 't', 'xmin_age': r[3], 'catalog_xmin_age': r[4]} for r in slots],
            'standbys': [{'name': r[0], 'client': r[1], 'state': r[2], 'xmin_age': r[3]} for r in standbys]}


def read(t, ctx, section):
    if section not in SECTIONS:
        raise ops.OpError('Unknown section.')
    return globals()[section](t, ctx)
