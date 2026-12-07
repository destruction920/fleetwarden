"""
Performance tuning: a read-only review of one server, built on "PostgreSQL Performance Tuning - A DBA's Field Manual"
(triage, vacuum and bloat, indexes, configuration, the write path, memory, instrumentation) and its MySQL / MariaDB
equivalents (purge and history, InnoDB buffer pool and redo log, full scans, fragmentation).

Everything is read: statistics views, settings, and the machine's memory, cores and disk type. Nothing is changed;
each finding says what to change, why, and links to the parameter when it is one.

  review(t, ctx) -> {'engine', 'machine', 'areas': [{id, title, summary, counts}], 'findings': [...], 'data': {...}}

A finding: {area, level: bad | warn | info | ok, title, detail, fix, param?, objects?: [...]}
"""
import csv
import io
import json
import re

from . import ops

AREAS = [
    ('now', 'Right now', 'What the sessions are doing and waiting for, open transactions, locks and connection use.'),
    ('vacuum', 'Vacuum and bloat', 'Dead rows, cleanup that falls behind, transaction ID wraparound, what holds cleanup back.'),
    ('indexes', 'Indexes', 'Tables read by full scans, indexes never used, broken or duplicate indexes, tables without a primary key.'),
    ('config', 'Configuration', 'The settings that matter, compared with starting points for this machine\'s memory, cores and disks.'),
    ('writes', 'Write path', 'Checkpoints, the transaction log and how dirty pages reach the disk.'),
    ('memory', 'Memory and cache', 'Cache hits, temporary data written to disk, and the worst case of per-session memory.'),
    ('tools', 'Instrumentation', 'Query statistics, slow-query and lock logging, and the tools a DBA needs during an incident.'),
]
_MYSQL_TITLES = {'vacuum': ('Purge and fragmentation', 'Undo history that purge has not removed, long transactions that hold it, and space freed inside tables.')}

GB = 1024 ** 3
MB = 1024 ** 2

# reads only /proc, /sys and the cgroup limit; POSIX sh
_MACHINE = r'''
awk '/^MemTotal:/{printf "mem=%.0f\n",$2*1024}' /proc/meminfo
echo "cores=$(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo)"
L=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null); echo "cgroup_mem=$L"
for f in /sys/block/*/queue/rotational; do d=${f#/sys/block/}; d=${d%%/*}; case "$d" in loop*|ram*|zram*|sr*|dm-*|md*) continue;; esac; echo "rot_$d=$(cat $f)"; done
'''


def machine(t):
    r = t.run('sh -s', stdin=_MACHINE.encode(), timeout=20)
    out = {}
    for line in r.out.splitlines():
        k, sep, v = line.strip().partition('=')
        if sep:
            out[k] = v.strip()
    mem = _int(out.get('mem'))
    limit = _int(out.get('cgroup_mem'))
    if mem and limit and 0 < limit < mem:
        mem = limit
    rot = {k[4:]: v == '1' for k, v in out.items() if k.startswith('rot_')}
    return {'memory': mem, 'cores': _int(out.get('cores')) or None, 'disks': rot,
            'ssd': (not any(rot.values())) if rot else None}


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _bytes(n):
    if n is None:
        return '-'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(n) < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit == 'B' or n >= 100 else f'{n:.1f} {unit}'.replace('.0 ', ' ')
        n /= 1024
    return str(n)


def _dur(s):
    if s is None:
        return '-'
    s = float(s)
    return f'{s:.0f} s' if s < 120 else f'{s / 60:.0f} min' if s < 7200 else f'{s / 3600:.1f} h' if s < 172800 else f'{s / 86400:.1f} days'


def _scale(ram, points):
    """A value for this much memory from the manual's table (16 / 64 / 256 GB), straight-line in between."""
    if not ram:
        return points[1][1]
    g = ram / GB
    pts = [(0, points[0][1] / 4 if points[0][0] == 16 else points[0][1])] + list(points)
    for (g1, v1), (g2, v2) in zip(pts, pts[1:]):
        if g <= g2:
            return v1 + (v2 - v1) * (g - g1) / (g2 - g1) if g2 > g1 else v2
    return points[-1][1]


def _f(area, level, title, detail='', fix='', param=None, objects=None, sql=None):
    out = {'area': area, 'level': level, 'title': title, 'detail': detail, 'fix': fix}
    if param:
        out['param'] = param
    if objects:
        out['objects'] = objects
    if sql:
        out['sql'] = sql
    return out


def _query(t, ctx, sql, database=None, timeout=40):
    client = ops.find_client(t, ctx)
    database = database or ctx.settings.get('default_database') or ctx.profile['client']['default_database']
    if ctx.profile['family'] == 'postgresql':
        cmd = ops._db_command(ctx, client, sql, database, readonly_seconds=timeout).replace(' --csv ', ' --csv -t ')
    else:
        cmd = ops._db_command(ctx, client, sql, database, readonly_seconds=timeout).replace(' --batch ', ' --batch --skip-column-names ')
    r = ctx.run_db(t, cmd, timeout=timeout + 15)
    if r.rc != 0:
        raise ops.OpError(re.sub(r'^(psql: error: |ERROR:\s*)', '', r.text.strip()).strip() or 'The database did not answer.', 'database')
    if ctx.profile['family'] == 'postgresql':
        return [row for row in csv.reader(io.StringIO(r.out)) if row]
    return [line.split('\t') for line in r.out.splitlines() if line.strip()]


def _json(t, ctx, sql, database=None):
    rows = _query(t, ctx, sql, database)
    return json.loads(rows[0][0]) if rows and rows[0] and rows[0][0] else {}


# ====================================================================== PostgreSQL
_PG_SETTINGS = (
    'shared_buffers', 'effective_cache_size', 'work_mem', 'hash_mem_multiplier', 'maintenance_work_mem', 'autovacuum_work_mem', 'max_connections',
    'random_page_cost', 'effective_io_concurrency', 'checkpoint_timeout', 'max_wal_size', 'min_wal_size', 'checkpoint_completion_target',
    'wal_buffers', 'wal_compression', 'bgwriter_delay', 'bgwriter_lru_maxpages', 'autovacuum', 'autovacuum_naptime', 'autovacuum_max_workers',
    'autovacuum_vacuum_cost_limit', 'vacuum_cost_limit', 'autovacuum_vacuum_cost_delay', 'autovacuum_vacuum_scale_factor',
    'autovacuum_analyze_scale_factor', 'autovacuum_freeze_max_age', 'max_parallel_workers_per_gather', 'max_worker_processes', 'huge_pages',
    'default_statistics_target', 'jit', 'log_min_duration_statement', 'log_checkpoints', 'log_lock_waits', 'log_temp_files',
    'log_autovacuum_min_duration', 'track_io_timing', 'compute_query_id', 'max_slot_wal_keep_size', 'idle_in_transaction_session_timeout',
    'shared_preload_libraries', 'data_checksums', 'synchronous_commit', 'wal_level', 'temp_file_limit')

_UNIT = {'B': 1, 'kB': 1024, '8kB': 8192, 'MB': MB, '16MB': 16 * MB, 'GB': GB, 'ms': 0.001, 's': 1, 'min': 60, 'h': 3600, 'd': 86400}


def _pg_instance_sql(num):
    names = ', '.join(f"'{n}'" for n in _PG_SETTINGS)
    parts = [
        f"'version', {num}",
        "'recovery', pg_is_in_recovery()",
        f"'settings', (SELECT json_object_agg(name, json_build_array(setting, coalesce(unit, ''), source, pending_restart)) FROM pg_settings WHERE name IN ({names}))",
        "'waits', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT coalesce(state, '') AS state, coalesce(wait_event_type, '') AS wtype, "
        "coalesce(wait_event, '') AS wevent, count(*) AS n, coalesce(round(extract(epoch FROM max(now() - query_start))::numeric, 1), 0) AS longest "
        "FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid() GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 30) x)",
        "'pool', (SELECT json_build_object('total', count(*), 'active', count(*) FILTER (WHERE state = 'active'), "
        "'idle', count(*) FILTER (WHERE state = 'idle'), 'idle_in_txn', count(*) FILTER (WHERE state LIKE 'idle in transaction%'), "
        "'waiting_locks', count(*) FILTER (WHERE wait_event_type = 'Lock'), "
        "'blocked', count(*) FILTER (WHERE cardinality(pg_blocking_pids(pid)) > 0), "
        "'oldest_xact', coalesce(max(extract(epoch FROM now() - xact_start)), 0), "
        "'oldest_idle_txn', coalesce(max(extract(epoch FROM now() - state_change)) FILTER (WHERE state LIKE 'idle in transaction%'), 0), "
        "'longest_query', coalesce(max(extract(epoch FROM now() - query_start)) FILTER (WHERE state = 'active'), 0)) "
        "FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid())",
        "'autovac_running', (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'autovacuum worker')",
        "'xmin_holders', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT pid, coalesce(usename, '') AS usr, coalesce(state, '') AS state, "
        "age(backend_xmin) AS xmin_age, coalesce(round(extract(epoch FROM now() - xact_start)::numeric, 0), 0) AS secs, "
        "left(regexp_replace(coalesce(query, ''), '\\s+', ' ', 'g'), 200) AS q FROM pg_stat_activity WHERE backend_xmin IS NOT NULL "
        "ORDER BY age(backend_xmin) DESC LIMIT 5) x)",
        "'databases', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT d.datname AS name, age(d.datfrozenxid) AS xid_age, "
        "mxid_age(d.datminmxid) AS mxid_age, pg_database_size(d.oid) AS size, row_to_json(s) AS st FROM pg_database d "
        "LEFT JOIN pg_stat_database s ON s.datid = d.oid WHERE d.datallowconn ORDER BY 2 DESC) x)",
        "'slots', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT slot_name AS name, slot_type AS kind, active, age(xmin) AS xmin_age, "
        "age(catalog_xmin) AS catalog_age, CASE WHEN pg_is_in_recovery() THEN NULL ELSE pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) END AS retained "
        "FROM pg_replication_slots) x)",
        "'prepared', (SELECT json_build_object('n', count(*), 'oldest_age', coalesce(max(age(transaction)), 0)) FROM pg_prepared_xacts)",
        "'bgwriter', (SELECT row_to_json(b) FROM pg_stat_bgwriter b)",
        "'available', (SELECT coalesce(json_agg(name), '[]') FROM pg_available_extensions WHERE name IN "
        "('pg_stat_statements', 'pgstattuple', 'pg_buffercache', 'auto_explain', 'pg_prewarm', 'pg_walinspect'))",
    ]
    if num >= 170000:
        parts.append("'checkpointer', (SELECT row_to_json(c) FROM pg_stat_checkpointer c)")
    if num >= 140000:
        parts.append("'wal', (SELECT row_to_json(w) FROM pg_stat_wal w)")
    if num >= 160000:
        parts.append("'io_backend', (SELECT json_build_object('writes', coalesce(sum(writes), 0), 'fsyncs', coalesce(sum(fsyncs), 0)) FROM pg_stat_io "
                     "WHERE backend_type = 'client backend')")
    return 'SELECT json_build_object(' + ', '.join(parts) + ')'


_PG_DB_SQL = (
    "SELECT json_build_object("
    "'tables', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT schemaname || '.' || relname AS t, n_live_tup AS live, n_dead_tup AS dead, "
    "n_tup_upd AS upd, n_tup_hot_upd AS hot, seq_scan AS seq, seq_tup_read AS seq_rows, coalesce(idx_scan, 0) AS idx, "
    "pg_relation_size(relid) AS size, pg_total_relation_size(relid) AS total, n_mod_since_analyze AS modified, "
    "extract(epoch FROM now() - greatest(last_autovacuum, last_vacuum)) AS vac_age, "
    "extract(epoch FROM now() - greatest(last_autoanalyze, last_analyze)) AS an_age, (last_autovacuum IS NULL AND last_vacuum IS NULL) AS never_vac "
    "FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 300) x), "
    "'unused', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT s.schemaname || '.' || s.relname AS t, s.indexrelname AS i, "
    "pg_relation_size(s.indexrelid) AS size FROM pg_stat_user_indexes s JOIN pg_index i ON i.indexrelid = s.indexrelid "
    "WHERE s.idx_scan = 0 AND NOT i.indisunique AND NOT i.indisprimary ORDER BY 3 DESC LIMIT 25) x), "
    "'invalid', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT ic.relname AS i, tc.relname AS t FROM pg_index i "
    "JOIN pg_class ic ON ic.oid = i.indexrelid JOIN pg_class tc ON tc.oid = i.indrelid WHERE NOT i.indisvalid LIMIT 25) x), "
    "'duplicate', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT indrelid::regclass::text AS t, array_agg(indexrelid::regclass::text) AS i, "
    "sum(pg_relation_size(indexrelid)) AS size FROM pg_index GROUP BY indrelid, indkey::text, indclass::text, coalesce(indexprs::text, ''), "
    "coalesce(indpred::text, '') HAVING count(*) > 1 LIMIT 25) x), "
    "'no_pk', (SELECT coalesce(json_agg(x), '[]') FROM (SELECT n.nspname || '.' || c.relname AS t, c.reltuples::bigint AS rows FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg_toast%' AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid = c.oid AND k.contype = 'p') "
    "ORDER BY c.reltuples DESC LIMIT 25) x), "
    "'extensions', (SELECT coalesce(json_agg(extname), '[]') FROM pg_extension))"
)


def _pg_settings(raw):
    """name -> {'value': number or text, 'text': what people write, 'source', 'pending'}"""
    out = {}
    for name, (setting, unit, source, pending) in (raw or {}).items():
        num = _num(setting)
        text = setting
        if num is not None and unit in _UNIT:
            num = num * _UNIT[unit]
            if unit in ('B', 'kB', '8kB', 'MB', '16MB', 'GB'):
                text = _bytes(num) if num >= 0 else setting
            else:
                text = _dur(num) if num >= 0 else setting
        out[name] = {'value': num if num is not None else setting, 'text': text, 'source': source, 'pending': pending}
    return out


def _pg_review(t, ctx, mach):
    num = _int(_query(t, ctx, "SELECT current_setting('server_version_num')")[0][0]) or 0
    inst = _json(t, ctx, _pg_instance_sql(num))
    dbs = [d for d in inst.get('databases') or [] if d['name'] not in ('template0', 'template1')]
    per_db = {}
    errors = []
    for d in sorted(dbs, key=lambda x: -(x.get('size') or 0))[:8]:
        try:
            per_db[d['name']] = _json(t, ctx, _PG_DB_SQL, d['name'])
        except ops.OpError as exc:
            errors.append(f'{d["name"]}: {exc.text[:200]}')
    s = _pg_settings(inst.get('settings'))
    ram, cores, ssd = mach.get('memory'), mach.get('cores'), mach.get('ssd')
    F = []

    def val(name):
        return (s.get(name) or {}).get('value')

    def txt(name):
        return (s.get(name) or {}).get('text', '-')

    # ---------------------------------------------------------------- right now
    pool = inst.get('pool') or {}
    maxc = val('max_connections') or 0
    used = (pool.get('total') or 0) / maxc * 100 if maxc else 0
    if used >= 90:
        F.append(_f('now', 'bad', f'{used:.0f}% of the connections are in use', f'{pool.get("total")} of max_connections = {maxc:.0f}.',
                    'Find what opens so many connections; put a pooler (PgBouncer) in front so the server runs about as many sessions as it has cores. '
                    'Raising max_connections during a connection storm makes it worse.', 'max_connections'))
    elif used >= 70:
        F.append(_f('now', 'warn', f'{used:.0f}% of the connections are in use', f'{pool.get("total")} of {maxc:.0f}.',
                    'Plan for a pooler before the limit is reached.', 'max_connections'))
    if cores and (pool.get('active') or 0) > 2 * cores:
        F.append(_f('now', 'warn', f'{pool["active"]} sessions are working at once on {cores} cores',
                    'More active sessions than about twice the cores means they queue for the processor and everything is slower, whatever the queries.',
                    'Limit concurrency with a pooler (transaction mode) to roughly the number of cores.'))
    idle_txn = pool.get('oldest_idle_txn') or 0
    if idle_txn >= 300:
        F.append(_f('now', 'bad', f'A session has been idle in a transaction for {_dur(idle_txn)}',
                    'It holds its locks and stops vacuum from cleaning up anywhere in the database.',
                    'End it (Troubleshooting guides > long transactions shows which one) and set idle_in_transaction_session_timeout.',
                    'idle_in_transaction_session_timeout'))
    elif idle_txn >= 60:
        F.append(_f('now', 'warn', f'A session has been idle in a transaction for {_dur(idle_txn)}', 'Usually an application that forgot to commit.',
                    'Set idle_in_transaction_session_timeout (for example 10min) so forgotten transactions end by themselves.', 'idle_in_transaction_session_timeout'))
    oldest = pool.get('oldest_xact') or 0
    if oldest >= 1800:
        F.append(_f('now', 'bad', f'A transaction has been open for {_dur(oldest)}', 'Long transactions block vacuum everywhere and hold locks.',
                    'Find it under Troubleshooting guides > long transactions; end it or fix the job that runs it.'))
    elif oldest >= 300:
        F.append(_f('now', 'warn', f'A transaction has been open for {_dur(oldest)}', 'Over 5 minutes starts to hold back cleanup.',
                    'Check whether a batch job or report is expected to run this long.'))
    if pool.get('blocked'):
        F.append(_f('now', 'bad' if pool['blocked'] >= 5 else 'warn', f'{pool["blocked"]} session(s) are blocked by locks',
                    'Waiting sessions are usually victims: one session holds the lock.', 'Kill the blocker, not the blocked (Troubleshooting guides > blocking).'))
    lq = pool.get('longest_query') or 0
    if lq >= 300:
        F.append(_f('now', 'warn' if lq < 1800 else 'bad', f'A query has been running for {_dur(lq)}', 'Runaway reports and missing indexes show up here.',
                    'Look at it in Query performance; set statement_timeout for application roles.'))
    if not [x for x in F if x['area'] == 'now']:
        F.append(_f('now', 'ok', 'Sessions look healthy', f'{pool.get("active", 0)} active, {pool.get("idle", 0)} idle, nothing blocked and no old transaction.'))

    # ---------------------------------------------------------------- vacuum and bloat
    tables = [dict(x, db=name) for name, d in per_db.items() for x in (d.get('tables') or [])]
    for d in dbs:
        age = d.get('xid_age') or 0
        if age >= 1.5e9:
            F.append(_f('vacuum', 'bad', f'Database "{d["name"]}" has used {age / 1e9:.2f} billion transaction IDs',
                        'At about 2.1 billion PostgreSQL stops accepting writes to protect the data (wraparound).',
                        'Clear what holds the oldest snapshot (below), then VACUUM (FREEZE) the oldest tables.'))
        elif age >= 1.0e9:
            F.append(_f('vacuum', 'warn', f'Database "{d["name"]}" has used {age / 1e9:.2f} billion transaction IDs',
                        'Freezing is falling behind.', 'Check that autovacuum completes on the largest tables; raise autovacuum_vacuum_cost_limit.',
                        'autovacuum_vacuum_cost_limit'))
        mx = d.get('mxid_age') or 0
        if mx >= 1.0e9:
            F.append(_f('vacuum', 'bad' if mx >= 1.5e9 else 'warn', f'Database "{d["name"]}": multixact age {mx / 1e9:.2f} billion',
                        'The second, often forgotten wraparound counter (row locks shared by several transactions).', 'VACUUM (FREEZE) the oldest tables.'))
    bloated = [x for x in tables if (x.get('dead') or 0) > 10000 and (x['dead'] / max(1, (x.get('live') or 0) + x['dead'])) > 0.2]
    if bloated:
        bloated.sort(key=lambda x: -x['dead'])
        F.append(_f('vacuum', 'warn', f'{len(bloated)} table(s) carry more than 20% dead rows',
                    'Dead row versions make every scan read more pages; autovacuum is not keeping up on these tables.',
                    'Lower autovacuum_vacuum_scale_factor (0.05, or per table), raise autovacuum_vacuum_cost_limit, and check what holds the xmin horizon.',
                    'autovacuum_vacuum_scale_factor',
                    [f'{x["db"]}: {x["t"]} - {x["dead"]:,} dead ({100 * x["dead"] / max(1, x["live"] + x["dead"]):.0f}%)' for x in bloated[:10]]))
    never = [x for x in tables if x.get('never_vac') and (x.get('live') or 0) > 100000]
    if never:
        F.append(_f('vacuum', 'warn', f'{len(never)} large table(s) have never been vacuumed', 'Their visibility map is empty: index-only scans cannot work and freezing is postponed.',
                    'Run VACUUM (ANALYZE) on them once, then check that autovacuum reaches them.', None,
                    [f'{x["db"]}: {x["t"]} ({x["live"]:,} rows)' for x in never[:10]]))
    stale = [x for x in tables if (x.get('modified') or 0) > 10000 and (x.get('modified') or 0) > 0.2 * max(1, x.get('live') or 0)]
    if stale:
        F.append(_f('vacuum', 'warn', f'{len(stale)} table(s) have out-of-date planner statistics',
                    'More than 20% of the rows changed since the last ANALYZE: row estimates go wrong and plans flip.',
                    'ANALYZE them; set autovacuum_analyze_scale_factor to 0.02.', 'autovacuum_analyze_scale_factor',
                    [f'{x["db"]}: {x["t"]} - {x["modified"]:,} rows changed' for x in sorted(stale, key=lambda y: -y['modified'])[:10]]))
    cold_hot = [x for x in tables if (x.get('upd') or 0) > 100000 and (x.get('hot') or 0) / max(1, x['upd']) < 0.5]
    if cold_hot:
        F.append(_f('vacuum', 'info', f'{len(cold_hot)} update-heavy table(s) get few HOT updates',
                    'An update that is not HOT writes a new index entry in every index of the table.',
                    'Leave room on each page (ALTER TABLE ... SET (fillfactor = 90)) and avoid indexing columns that change often.', None,
                    [f'{x["db"]}: {x["t"]} - {100 * (x.get("hot") or 0) / max(1, x["upd"]):.0f}% HOT of {x["upd"]:,} updates' for x in cold_hot[:10]]))
    inactive = [sl for sl in inst.get('slots') or [] if not sl.get('active')]
    if inactive:
        F.append(_f('vacuum', 'bad', f'{len(inactive)} replication slot(s) are not in use',
                    'An abandoned slot keeps every transaction log file since it stopped and pins the xmin horizon, so the disk fills and nothing is cleaned.',
                    'Drop the slot if its consumer is gone (SELECT pg_drop_replication_slot(name)); set max_slot_wal_keep_size as a safety net.',
                    'max_slot_wal_keep_size', [f'{x["name"]} ({x["kind"]}), keeps {_bytes(x.get("retained"))}' for x in inactive]))
    prep = inst.get('prepared') or {}
    if prep.get('n'):
        F.append(_f('vacuum', 'warn', f'{prep["n"]} prepared transaction(s) are waiting', 'A forgotten prepared transaction holds locks and cleanup forever.',
                    'COMMIT PREPARED or ROLLBACK PREPARED them (see pg_prepared_xacts).'))
    if val('autovacuum') == 'off':
        F.append(_f('vacuum', 'bad', 'Autovacuum is turned off', 'Bloat and wraparound will follow.', 'Turn it on.', 'autovacuum'))
    if not [x for x in F if x['area'] == 'vacuum']:
        F.append(_f('vacuum', 'ok', 'Cleanup keeps up', 'No table with much dead data, no old transaction IDs and nothing holding the horizon.'))

    # ---------------------------------------------------------------- indexes
    want = [x for x in tables if (x.get('seq') or 0) > 100 and (x.get('size') or 0) > 100 * MB and (x.get('seq_rows') or 0) / max(1, x['seq']) > 10000]
    if want:
        want.sort(key=lambda x: -(x.get('seq_rows') or 0))
        F.append(_f('indexes', 'warn', f'{len(want)} large table(s) are read by full scans again and again',
                    'Each full scan of a table over 100 MB reads all of it; repeated, that is the usual cause of high disk reads.',
                    'Find the statements in Query performance and add an index that matches their WHERE clause.', None,
                    [f'{x["db"]}: {x["t"]} ({_bytes(x["size"])}) - {x["seq"]:,} full scans, {int(x["seq_rows"] / max(1, x["seq"])):,} rows each' for x in want[:10]]))
    unused = [dict(x, db=name) for name, d in per_db.items() for x in (d.get('unused') or []) if (x.get('size') or 0) > 10 * MB]
    if unused:
        F.append(_f('indexes', 'info', f'{len(unused)} index(es) over 10 MB have never been used', 'Every index slows every write and takes cache. '
                    'Counted since statistics were last reset, on this server only (a replica may use them).',
                    'Check a full business cycle, then DROP INDEX CONCURRENTLY the ones nobody needs.', None,
                    [f'{x["db"]}: {x["i"]} on {x["t"]} ({_bytes(x["size"])})' for x in unused[:15]]))
    invalid = [dict(x, db=name) for name, d in per_db.items() for x in (d.get('invalid') or [])]
    if invalid:
        F.append(_f('indexes', 'bad', f'{len(invalid)} index(es) are invalid', 'Left behind by a CREATE INDEX CONCURRENTLY that failed: they are updated on every write but never used.',
                    'DROP INDEX CONCURRENTLY and build them again.', None, [f'{x["db"]}: {x["i"]} on {x["t"]}' for x in invalid]))
    dup = [dict(x, db=name) for name, d in per_db.items() for x in (d.get('duplicate') or [])]
    if dup:
        F.append(_f('indexes', 'warn', f'{len(dup)} set(s) of duplicate indexes', 'Identical indexes on the same columns double the write cost for nothing.',
                    'Keep one of each set.', None, [f'{x["db"]}: {x["t"]} - {", ".join(x["i"])} ({_bytes(x["size"])})' for x in dup[:10]]))
    nopk = [dict(x, db=name) for name, d in per_db.items() for x in (d.get('no_pk') or [])]
    if nopk:
        F.append(_f('indexes', 'info', f'{len(nopk)} table(s) have no primary key', 'Logical replication cannot replicate their updates and deletes, and duplicate rows go unnoticed.',
                    'Add a primary key.', None, [f'{x["db"]}: {x["t"]} (~{max(0, x["rows"] or 0):,} rows)' for x in nopk[:10]]))
    if not [x for x in F if x['area'] == 'indexes']:
        F.append(_f('indexes', 'ok', 'Indexes look right', 'No large table read by repeated full scans, and no invalid or duplicate index.'))

    # ---------------------------------------------------------------- configuration
    cfg = []

    def setting(name, rec_text, ok, why, level='warn'):
        cur = txt(name)
        cfg.append({'name': name, 'current': cur, 'recommended': rec_text, 'ok': bool(ok), 'why': why, 'source': (s.get(name) or {}).get('source', '')})
        if not ok:
            F.append(_f('config', level, f'{name} = {cur}', why, f'Suggested starting point: {rec_text}.', name))

    if ram:
        sb = val('shared_buffers') or 0
        setting('shared_buffers', f'{_bytes(ram * 0.25)} (25% of {_bytes(ram)})', 0.15 * ram <= sb <= 0.4 * ram,
                'PostgreSQL\'s own cache. Too small means reading from the OS cache over and over; too large leaves no room for the OS cache and work memory.')
        ecs = val('effective_cache_size') or 0
        setting('effective_cache_size', f'{_bytes(ram * 0.75)} (75% of memory)', 0.5 * ram <= ecs <= 0.9 * ram,
                'Tells the planner how much data is likely cached. Too low makes it avoid index scans.', 'info')
        rec_wm = _scale(ram, [(16, 16 * MB), (64, 64 * MB), (256, 128 * MB)])
        wm = val('work_mem') or 0
        setting('work_mem', _bytes(rec_wm), rec_wm / 4 <= wm <= rec_wm * 4,
                'Memory per sort or hash, per plan node, per session: too low spills to temporary files, too high risks running out of memory.', 'info')
        rec_mwm = _scale(ram, [(16, 512 * MB), (64, 2 * GB), (256, 8 * GB)])
        mwm = val('maintenance_work_mem') or 0
        setting('maintenance_work_mem', _bytes(rec_mwm), mwm >= rec_mwm / 2, 'Memory for VACUUM, CREATE INDEX and ALTER TABLE: too low makes them slow.', 'info')
        rec_wal = _scale(ram, [(16, 4 * GB), (64, 16 * GB), (256, 64 * GB)])
        mws = val('max_wal_size') or 0
        setting('max_wal_size', _bytes(rec_wal), mws >= rec_wal / 2, 'Too small forces a checkpoint whenever the log fills, which writes far more than needed.')
    ct = val('checkpoint_timeout') or 0
    setting('checkpoint_timeout', '15min or more', ct >= 600, 'Checkpointing less often writes less in total (each page is written once per checkpoint, plus a full-page image after it).', 'info')
    setting('checkpoint_completion_target', '0.9', (val('checkpoint_completion_target') or 0) >= 0.8, 'Spreads checkpoint writes over the interval instead of a burst.')
    rpc = val('random_page_cost') or 4
    if ssd is True:
        setting('random_page_cost', '1.1 (SSD storage)', rpc <= 2, 'The disks are SSD: random reads cost about the same as sequential ones, and 4 makes the planner avoid indexes.')
        setting('effective_io_concurrency', '200 (SSD storage)', (val('effective_io_concurrency') or 0) >= 100, 'SSDs serve many reads at once; bitmap scans prefetch that many.', 'info')
    elif rpc > 2:
        cfg.append({'name': 'random_page_cost', 'current': txt('random_page_cost'), 'recommended': '1.1 on SSD, NVMe or cloud disks', 'ok': True,
                    'why': 'The disks report themselves as spinning (virtual disks often do). On SSD or cloud block storage use 1.1.', 'source': ''})
    wc = str(val('wal_compression') or 'off')
    setting('wal_compression', 'lz4' if num >= 150000 else 'on', wc not in ('off', '0'), 'Compresses full-page images in the log: less log written, less I/O, at a little CPU.', 'info')
    avsf = val('autovacuum_vacuum_scale_factor')
    setting('autovacuum_vacuum_scale_factor', '0.05', avsf is not None and avsf <= 0.1,
            'The default 0.2 waits for 20% of a table to be dead: on a 100-million-row table that is 20 million dead rows before cleanup starts.')
    aasf = val('autovacuum_analyze_scale_factor')
    setting('autovacuum_analyze_scale_factor', '0.02', aasf is not None and aasf <= 0.05, 'Statistics are refreshed sooner, so row estimates stay right.', 'info')
    cl = val('autovacuum_vacuum_cost_limit')
    cl = val('vacuum_cost_limit') if cl in (None, -1) else cl
    setting('autovacuum_vacuum_cost_limit', '1000 to 2000', (cl or 0) >= 800, 'The default 200 throttles cleanup to a few MB/s, too slow for a busy server.')
    if cores and cores >= 4:
        setting('autovacuum_max_workers', '4 or more', (val('autovacuum_max_workers') or 0) >= 4, 'With 3 workers a few large tables can keep every worker busy.', 'info')
    setting('autovacuum_naptime', '30s', (val('autovacuum_naptime') or 60) <= 30, 'How often autovacuum looks for work in each database.', 'info')
    if str(val('jit')) == 'on':
        cfg.append({'name': 'jit', 'current': 'on', 'recommended': 'off for OLTP', 'ok': True,
                    'why': 'Compiling queries pays off on long analytical queries; on short OLTP queries it only adds time. Check EXPLAIN for "JIT: Total".', 'source': ''})
    if maxc > 300:
        F.append(_f('config', 'warn', f'max_connections = {maxc:.0f}', 'Each connection is a process with its own memory, and every snapshot scans all of them.',
                    'Pool the application down to about the number of cores; 100-300 is the usual range.', 'max_connections'))
    if ram and (val('shared_buffers') or 0) >= 8 * GB and str(val('huge_pages')) != 'on':
        setting('huge_pages', 'on (with huge pages reserved in the OS)', False, 'With large shared_buffers, huge pages cut the page-table memory of every process.', 'info')
    setting('idle_in_transaction_session_timeout', '10min', (val('idle_in_transaction_session_timeout') or 0) > 0,
            'Without it, a session that forgets to commit holds locks and stops cleanup until someone notices.')
    if num >= 130000:
        setting('max_slot_wal_keep_size', 'a limit, e.g. 100GB', (val('max_slot_wal_keep_size') or -1) >= 0,
                'Without a limit an abandoned replication slot keeps transaction log until the disk is full.', 'info')
    if str(val('data_checksums')) == 'off':
        cfg.append({'name': 'data_checksums', 'current': 'off', 'recommended': 'on (initdb --data-checksums)', 'ok': True,
                    'why': 'Detects storage corruption when a page is read. Set when the cluster is created (or with pg_checksums while stopped).', 'source': ''})
    pending = [n for n, x in s.items() if x.get('pending')]
    if pending:
        F.append(_f('config', 'warn', f'{len(pending)} setting(s) wait for a restart', 'Changed in the configuration but not in effect yet: ' + ', '.join(pending) + '.',
                    'Restart the database in a maintenance window.'))
    if not [x for x in F if x['area'] == 'config']:
        F.append(_f('config', 'ok', 'The main settings fit this machine', 'Compared with the starting points for its memory, cores and disks.'))

    # ---------------------------------------------------------------- write path
    bg = inst.get('bgwriter') or {}
    ck = inst.get('checkpointer') or {}
    timed = ck.get('num_timed', bg.get('checkpoints_timed')) or 0
    req = ck.get('num_requested', bg.get('checkpoints_req')) or 0
    write_ms = ck.get('write_time', bg.get('checkpoint_write_time')) or 0
    sync_ms = ck.get('sync_time', bg.get('checkpoint_sync_time')) or 0
    total_ck = timed + req
    pct_req = 100.0 * req / total_ck if total_ck else 0
    writes = {'checkpoints_timed': timed, 'checkpoints_requested': req, 'requested_percent': round(pct_req, 1),
              'avg_write_seconds': round(write_ms / 1000 / total_ck, 1) if total_ck else None, 'avg_sync_seconds': round(sync_ms / 1000 / total_ck, 2) if total_ck else None,
              'buffers_checkpoint': ck.get('buffers_written', bg.get('buffers_checkpoint')), 'buffers_clean': bg.get('buffers_clean'),
              'maxwritten_clean': bg.get('maxwritten_clean'), 'buffers_backend': bg.get('buffers_backend', (inst.get('io_backend') or {}).get('writes')),
              'backend_fsync': bg.get('buffers_backend_fsync', (inst.get('io_backend') or {}).get('fsyncs')),
              'stats_since': ck.get('stats_reset', bg.get('stats_reset')), 'wal': inst.get('wal')}
    if total_ck >= 10 and pct_req > 30:
        F.append(_f('writes', 'bad', f'{pct_req:.0f}% of checkpoints were forced by log volume', 'The transaction log fills before checkpoint_timeout: checkpoints run back to back and write far more.',
                    'Raise max_wal_size (often 4x).', 'max_wal_size'))
    elif total_ck >= 10 and pct_req > 10:
        F.append(_f('writes', 'warn', f'{pct_req:.0f}% of checkpoints were forced by log volume', 'Over 10% means max_wal_size is too small for the write load.', 'Raise max_wal_size.', 'max_wal_size'))
    if (bg.get('maxwritten_clean') or 0) > 1000:
        F.append(_f('writes', 'info', 'The background writer often stops at its page limit', f'maxwritten_clean = {bg["maxwritten_clean"]:,}.',
                    'Raise bgwriter_lru_maxpages (500-1000) so sessions do not have to write pages themselves.', 'bgwriter_lru_maxpages'))
    bb, bc = writes.get('buffers_backend') or 0, writes.get('buffers_checkpoint') or 0
    if bb and bc and bb > bc:
        F.append(_f('writes', 'warn', 'Sessions write more pages themselves than checkpoints do',
                    'When a query has to write a dirty page before it can read, it waits for the disk.', 'Raise bgwriter_lru_maxpages and check shared_buffers.', 'bgwriter_lru_maxpages'))
    if (writes.get('backend_fsync') or 0) > 0:
        F.append(_f('writes', 'warn', 'Sessions had to sync files themselves', 'The checkpointer\'s request queue was full.', 'Look at checkpoint and storage latency.'))
    wal = inst.get('wal') or {}
    if (wal.get('wal_buffers_full') or 0) > 1000:
        F.append(_f('writes', 'info', 'The log buffer filled often', f'wal_buffers_full = {wal["wal_buffers_full"]:,}.', 'Raise wal_buffers (32-64MB).', 'wal_buffers'))
    if str(val('synchronous_commit')) == 'off':
        cfg.append({'name': 'synchronous_commit', 'current': 'off', 'recommended': 'on (unless losing the last moments of commits is acceptable)', 'ok': True,
                    'why': 'With off, a crash can lose the last few hundred milliseconds of committed transactions (no corruption).', 'source': ''})
    if not [x for x in F if x['area'] == 'writes']:
        F.append(_f('writes', 'ok', 'Checkpoints run on schedule', f'{timed:,} timed and {req:,} forced since statistics were reset.'))

    # ---------------------------------------------------------------- memory and cache
    mem_rows = []
    for d in dbs:
        st = d.get('st') or {}
        hit, read = st.get('blks_hit') or 0, st.get('blks_read') or 0
        mem_rows.append({'database': d['name'], 'size': d.get('size'), 'hit_percent': round(100.0 * hit / (hit + read), 2) if hit + read else None,
                         'temp_files': st.get('temp_files') or 0, 'temp_bytes': st.get('temp_bytes') or 0, 'deadlocks': st.get('deadlocks') or 0,
                         'checksum_failures': st.get('checksum_failures'), 'commits': st.get('xact_commit') or 0, 'rollbacks': st.get('xact_rollback') or 0})
    tempy = [r for r in mem_rows if r['temp_bytes'] > 1 * GB]
    if tempy:
        F.append(_f('memory', 'info', 'Queries write a lot of temporary data', 'Sorts and hashes that do not fit in work_mem spill to disk.',
                    'Find them in Query performance (temporary data) and raise work_mem for those roles or queries, not globally.', 'work_mem',
                    [f'{r["database"]}: {_bytes(r["temp_bytes"])} in {r["temp_files"]:,} files' for r in sorted(tempy, key=lambda r: -r['temp_bytes'])]))
    if ram and maxc and val('work_mem'):
        worst = maxc * (val('work_mem') or 0) * max(1.0, float(val('hash_mem_multiplier') or 1)) + (val('shared_buffers') or 0)
        if worst > ram * 1.5:
            F.append(_f('memory', 'warn', 'Memory could run out if every connection sorted at once',
                        f'max_connections x work_mem x hash_mem_multiplier + shared_buffers = {_bytes(worst)}, on {_bytes(ram)} of memory.',
                        'Lower max_connections (pool), or keep work_mem low globally and raise it per role or query.', 'work_mem'))
    low_hit = [r for r in mem_rows if r['hit_percent'] is not None and r['hit_percent'] < 95 and r['commits'] > 10000]
    if low_hit:
        F.append(_f('memory', 'info', 'Some databases read much of their data from disk', 'A cache hit ratio is only a trend to watch: large scans lower it for good reasons.',
                    'If reads are slow, look at full scans (Indexes) and at shared_buffers.', 'shared_buffers',
                    [f'{r["database"]}: {r["hit_percent"]}% from cache' for r in low_hit]))
    cks = sum(r['checksum_failures'] or 0 for r in mem_rows)
    if cks:
        F.append(_f('memory', 'bad', f'{cks} data checksum failure(s)', 'Pages were damaged on disk.', 'Check the storage, then restore the damaged objects from a backup.'))
    if not [x for x in F if x['area'] == 'memory']:
        F.append(_f('memory', 'ok', 'Memory use is safe', 'No heavy temporary data and no risk of running out of memory from sorts.'))

    # ---------------------------------------------------------------- instrumentation
    preload = str(val('shared_preload_libraries') or '')
    exts = set().union(*[set(d.get('extensions') or []) for d in per_db.values()]) if per_db else set()
    if 'pg_stat_statements' not in preload:
        F.append(_f('tools', 'bad', 'pg_stat_statements is not loaded', 'Without it nobody can tell which statements cost the most time.',
                    'Add it to shared_preload_libraries (restart), then CREATE EXTENSION pg_stat_statements. Query performance can do the second step.',
                    'shared_preload_libraries'))
    elif 'pg_stat_statements' not in exts:
        F.append(_f('tools', 'warn', 'pg_stat_statements is loaded but not created', 'The statistics are collected but cannot be read.',
                    'CREATE EXTENSION pg_stat_statements in the default database (Query performance offers it).'))
    if 'auto_explain' not in preload:
        F.append(_f('tools', 'info', 'auto_explain is not loaded', 'It logs the real plan of slow statements, with their parameters - the evidence a slow query leaves behind.',
                    'Add auto_explain to shared_preload_libraries with auto_explain.log_min_duration = 5s.', 'shared_preload_libraries'))
    for name, ok, why in (
            ('track_io_timing', str(val('track_io_timing')) == 'on', 'Without it the statistics cannot tell time spent reading from disk from CPU time.'),
            ('log_min_duration_statement', (val('log_min_duration_statement') or -1) >= 0, 'Slow statements (for example over 1s) are not logged.'),
            ('log_lock_waits', str(val('log_lock_waits')) == 'on', 'Lock waits longer than deadlock_timeout are not logged.'),
            ('log_temp_files', (val('log_temp_files') if val('log_temp_files') is not None else -1) >= 0, 'Temporary files (sorts that spilled) are not logged; 10MB is a good limit.'),
            ('log_checkpoints', str(val('log_checkpoints')) == 'on', 'Checkpoint timing is not logged.'),
            ('log_autovacuum_min_duration', (val('log_autovacuum_min_duration') if val('log_autovacuum_min_duration') is not None else -1) >= 0,
             'Long autovacuum runs are not logged.')):
        cfg.append({'name': name, 'current': txt(name), 'recommended': {'track_io_timing': 'on', 'log_min_duration_statement': '1s', 'log_lock_waits': 'on',
                    'log_temp_files': '10MB', 'log_checkpoints': 'on', 'log_autovacuum_min_duration': '1s'}[name], 'ok': ok, 'why': why, 'source': (s.get(name) or {}).get('source', '')})
        if not ok:
            F.append(_f('tools', 'warn' if name in ('track_io_timing', 'log_min_duration_statement') else 'info', f'{name} = {txt(name)}', why, '', name))
    missing = [e for e in ('pgstattuple', 'pg_buffercache') if e not in exts]
    if missing:
        F.append(_f('tools', 'info', 'Diagnostic extensions are not created', ', '.join(missing) + ': true bloat measurement and what is in the cache.',
                    'CREATE EXTENSION ' + ' / '.join(missing) + ' (part of the standard contrib package).'))
    if not [x for x in F if x['area'] == 'tools']:
        F.append(_f('tools', 'ok', 'The instrumentation is in place', 'Query statistics, plan logging and the logging settings are on.'))

    data = {
        'version_num': num, 'recovery': inst.get('recovery'), 'pool': pool, 'waits': inst.get('waits') or [], 'xmin_holders': inst.get('xmin_holders') or [],
        'databases': [{'name': d['name'], 'size': d.get('size'), 'xid_age': d.get('xid_age'), 'mxid_age': d.get('mxid_age'),
                       'wraparound_percent': round(100.0 * (d.get('xid_age') or 0) / 2147483647, 2)} for d in dbs],
        'dead_tables': [{'db': x['db'], 'table': x['t'], 'live': x.get('live') or 0, 'dead': x.get('dead') or 0, 'size': x.get('total'),
                         'dead_percent': round(100.0 * (x.get('dead') or 0) / max(1, (x.get('live') or 0) + (x.get('dead') or 0)), 1),
                         'last_vacuum': x.get('vac_age')} for x in sorted(tables, key=lambda x: -(x.get('dead') or 0))[:15] if (x.get('dead') or 0) > 0],
        'scan_tables': [{'db': x['db'], 'table': x['t'], 'size': x.get('size'), 'seq_scans': x.get('seq') or 0, 'idx_scans': x.get('idx') or 0,
                         'rows_per_scan': int((x.get('seq_rows') or 0) / max(1, x.get('seq') or 0))}
                        for x in sorted(tables, key=lambda x: -(x.get('seq_rows') or 0))[:15] if (x.get('seq') or 0) > 0],
        'slots': inst.get('slots') or [], 'settings': cfg, 'writes': writes, 'cache': mem_rows, 'activity_since': None, 'read_errors': errors,
        'autovacuum_running': inst.get('autovac_running'), 'extensions': sorted(exts), 'available': inst.get('available') or [],
    }
    return F, data


# ====================================================================== MySQL / MariaDB
_MY_VARS = (
    'innodb_buffer_pool_size', 'innodb_log_file_size', 'innodb_log_files_in_group', 'innodb_redo_log_capacity', 'innodb_flush_log_at_trx_commit',
    'innodb_flush_method', 'innodb_io_capacity', 'innodb_io_capacity_max', 'innodb_log_buffer_size', 'innodb_purge_threads', 'innodb_file_per_table',
    'max_connections', 'thread_cache_size', 'table_open_cache', 'table_definition_cache', 'tmp_table_size', 'max_heap_table_size',
    'sort_buffer_size', 'join_buffer_size', 'read_buffer_size', 'read_rnd_buffer_size', 'slow_query_log', 'long_query_time',
    'log_queries_not_using_indexes', 'performance_schema', 'sync_binlog', 'log_bin', 'binlog_expire_logs_seconds', 'expire_logs_days',
    'innodb_doublewrite', 'innodb_lock_wait_timeout', 'wait_timeout', 'max_allowed_packet', 'innodb_adaptive_hash_index', 'version',
    'innodb_dedicated_server', 'key_buffer_size', 'query_cache_type', 'query_cache_size', 'transaction_isolation', 'tx_isolation')
_MY_STATUS = (
    'Uptime', 'Threads_connected', 'Threads_running', 'Threads_created', 'Connections', 'Max_used_connections', 'Aborted_connects',
    'Innodb_buffer_pool_reads', 'Innodb_buffer_pool_read_requests', 'Innodb_buffer_pool_wait_free', 'Innodb_buffer_pool_pages_dirty',
    'Innodb_buffer_pool_pages_total', 'Innodb_buffer_pool_pages_free', 'Innodb_log_waits', 'Innodb_os_log_written', 'Innodb_row_lock_waits',
    'Innodb_row_lock_time_avg', 'Innodb_deadlocks', 'Created_tmp_disk_tables', 'Created_tmp_tables', 'Opened_tables', 'Open_tables',
    'Table_open_cache_misses', 'Table_open_cache_hits', 'Select_full_join', 'Select_scan', 'Sort_merge_passes', 'Handler_read_rnd_next',
    'Handler_read_key', 'Slow_queries', 'Questions', 'Innodb_history_list_length', 'Com_commit', 'Com_rollback')
_SYS_SCHEMAS = "('mysql', 'information_schema', 'performance_schema', 'sys')"


def _my_sql():
    v = ', '.join(f"'{n}'" for n in _MY_VARS)
    st = ', '.join(f"'{n}'" for n in _MY_STATUS)
    return (
        f"SHOW GLOBAL VARIABLES WHERE Variable_name IN ({v}); "
        f"SHOW GLOBAL STATUS WHERE Variable_name IN ({st}); "
        "SELECT '#hll', COUNT FROM information_schema.INNODB_METRICS WHERE NAME = 'trx_rseg_history_len'; "
        "SELECT '#proc', COMMAND, IFNULL(NULLIF(STATE, ''), '-'), COUNT(*), MAX(TIME) FROM information_schema.PROCESSLIST "
        "WHERE ID <> CONNECTION_ID() GROUP BY COMMAND, STATE ORDER BY 4 DESC LIMIT 30; "
        "SELECT '#trx', COUNT(*), COALESCE(MAX(TIMESTAMPDIFF(SECOND, trx_started, NOW())), 0), COALESCE(SUM(trx_state = 'LOCK WAIT'), 0) FROM information_schema.INNODB_TRX; "
        "SELECT '#idle', COUNT(*), COALESCE(MAX(TIMESTAMPDIFF(SECOND, t.trx_started, NOW())), 0) FROM information_schema.INNODB_TRX t "
        "JOIN information_schema.PROCESSLIST p ON p.ID = t.trx_mysql_thread_id WHERE p.COMMAND = 'Sleep'; "
        "SELECT '#active', COALESCE(MAX(TIME), 0) FROM information_schema.PROCESSLIST WHERE COMMAND = 'Query' AND ID <> CONNECTION_ID(); "
        "SELECT '#tables', CONCAT(table_schema, '.', table_name), IFNULL(engine, ''), IFNULL(table_rows, 0), IFNULL(data_length, 0), "
        f"IFNULL(index_length, 0), IFNULL(data_free, 0) FROM information_schema.TABLES WHERE table_schema NOT IN {_SYS_SCHEMAS} AND table_type = 'BASE TABLE' "
        "ORDER BY IFNULL(data_length, 0) + IFNULL(index_length, 0) DESC LIMIT 200; "
        "SELECT '#nopk', CONCAT(t.table_schema, '.', t.table_name), IFNULL(t.table_rows, 0) FROM information_schema.TABLES t "
        "LEFT JOIN information_schema.TABLE_CONSTRAINTS c ON c.table_schema = t.table_schema AND c.table_name = t.table_name "
        f"AND c.constraint_type = 'PRIMARY KEY' WHERE t.table_type = 'BASE TABLE' AND t.table_schema NOT IN {_SYS_SCHEMAS} AND c.constraint_name IS NULL "
        "ORDER BY t.table_rows DESC LIMIT 25; "
        "SELECT '#dup', CONCAT(table_schema, '.', table_name), GROUP_CONCAT(index_name ORDER BY index_name SEPARATOR ', '), cols FROM "
        "(SELECT table_schema, table_name, index_name, GROUP_CONCAT(column_name ORDER BY seq_in_index) AS cols FROM information_schema.STATISTICS "
        f"WHERE table_schema NOT IN {_SYS_SCHEMAS} GROUP BY table_schema, table_name, index_name) x "
        "GROUP BY table_schema, table_name, cols HAVING COUNT(*) > 1 LIMIT 25; "
        "SELECT '#sys', COUNT(*) FROM information_schema.SCHEMATA WHERE schema_name = 'sys'"
    )


# only when performance_schema is on (read separately: a server without it must not lose the rest of the review)
_MY_PS_SQL = (
    "SELECT '#unused', CONCAT(object_schema, '.', object_name), index_name FROM performance_schema.table_io_waits_summary_by_index_usage "
    f"WHERE index_name IS NOT NULL AND index_name <> 'PRIMARY' AND count_star = 0 AND object_schema NOT IN {_SYS_SCHEMAS} LIMIT 40; "
    "SELECT '#scans', CONCAT(object_schema, '.', object_name), count_read, sum_timer_read FROM performance_schema.table_io_waits_summary_by_index_usage "
    f"WHERE index_name IS NULL AND count_read > 0 AND object_schema NOT IN {_SYS_SCHEMAS} ORDER BY count_read DESC LIMIT 20"
)


def _my_size(v):
    n = _num(v)
    return n if n is not None else None


def _my_review(t, ctx, mach):
    rows = _query(t, ctx, _my_sql(), timeout=50)
    var, st, tag = {}, {}, {}

    def take(rows):
        for r in rows:
            if r and r[0].startswith('#'):
                tag.setdefault(r[0], []).append(r[1:])
            elif len(r) >= 2:          # status names are capitalised (Uptime), variable names are not (max_connections)
                (st if r[0][:1].isupper() else var)[r[0].lower()] = r[1]
    take(rows)
    if str(var.get('performance_schema', 'OFF')).upper() in ('ON', '1'):
        try:
            take(_query(t, ctx, _MY_PS_SQL, timeout=30))
        except ops.OpError:
            pass
    mariadb = ctx.profile.get('id') == 'mariadb' or 'mariadb' in str(var.get('version', '')).lower()
    ram, cores, ssd = mach.get('memory'), mach.get('cores'), mach.get('ssd')
    F = []
    num = lambda d, k: _num(d.get(k))  # noqa: E731
    uptime = num(st, 'uptime') or 0

    # ---------------------------------------------------------------- right now
    maxc = num(var, 'max_connections') or 0
    conn = num(st, 'threads_connected') or 0
    used = conn / maxc * 100 if maxc else 0
    peak = (num(st, 'max_used_connections') or 0) / maxc * 100 if maxc else 0
    if used >= 90:
        F.append(_f('now', 'bad', f'{used:.0f}% of the connections are in use', f'{conn:.0f} of max_connections = {maxc:.0f}.',
                    'Find what opens so many connections; pool them (ProxySQL, MaxScale or the application\'s pool).', 'max_connections'))
    elif used >= 70 or peak >= 85:
        F.append(_f('now', 'warn', f'Connections reached {max(used, peak):.0f}% of the limit', f'Now {conn:.0f}, highest since start {st.get("max_used_connections")}, limit {maxc:.0f}.',
                    'Plan for pooling before the limit is reached.', 'max_connections'))
    running = num(st, 'threads_running') or 0
    if cores and running > 2 * cores:
        F.append(_f('now', 'warn', f'{running:.0f} threads are working at once on {cores} cores', 'They queue for the processor; everything is slower whatever the queries.',
                    'Limit concurrency with a pool; MariaDB can use thread_handling = pool-of-threads.'))
    trx = (tag.get('#trx') or [[0, 0, 0]])[0]
    oldest = _num(trx[1]) or 0
    waiting = _num(trx[2]) or 0
    idle = (tag.get('#idle') or [[0, 0]])[0]
    idle_age = _num(idle[1]) or 0
    if idle_age >= 300:
        F.append(_f('now', 'bad', f'A session has kept a transaction open, doing nothing, for {_dur(idle_age)}',
                    'It holds its row locks and stops purge from removing old row versions.', 'End it (Troubleshooting guides > long transactions) and lower wait_timeout for the application.', 'wait_timeout'))
    elif idle_age >= 60:
        F.append(_f('now', 'warn', f'A session has kept a transaction open, doing nothing, for {_dur(idle_age)}', 'Usually an application that forgot to commit.', 'Fix the application\'s transaction handling.'))
    if oldest >= 1800:
        F.append(_f('now', 'bad', f'A transaction has been open for {_dur(oldest)}', 'Long transactions hold locks and make the undo history grow.', 'Find it under Troubleshooting guides > long transactions.'))
    elif oldest >= 300:
        F.append(_f('now', 'warn', f'A transaction has been open for {_dur(oldest)}', 'Over 5 minutes starts to hold back purge.', 'Check whether a job is expected to run this long.'))
    if waiting:
        F.append(_f('now', 'bad' if waiting >= 5 else 'warn', f'{waiting:.0f} transaction(s) wait for row locks', 'Usually one transaction holds the lock.',
                    'Kill the blocker, not the blocked (Troubleshooting guides > blocking).', 'innodb_lock_wait_timeout'))
    lq = _num((tag.get('#active') or [[0]])[0][0]) or 0
    if lq >= 300:
        F.append(_f('now', 'warn' if lq < 1800 else 'bad', f'A query has been running for {_dur(lq)}', 'Runaway reports and missing indexes show up here.',
                    'Look at it in Query performance; set max_execution_time (MySQL) or max_statement_time (MariaDB) for the application.'))
    if not [x for x in F if x['area'] == 'now']:
        F.append(_f('now', 'ok', 'Sessions look healthy', f'{conn:.0f} connected, {running:.0f} running, nothing waiting for locks and no old transaction.'))

    # ---------------------------------------------------------------- purge and fragmentation
    hll = _num(st.get('innodb_history_list_length')) if st.get('innodb_history_list_length') is not None else _num(((tag.get('#hll') or [[None]])[0] or [None])[0])
    if hll is not None and hll >= 1000000:
        F.append(_f('vacuum', 'bad', f'History list length is {hll:,.0f}', 'Purge is far behind: old row versions pile up and every read of changed rows walks them.',
                    'End long transactions; raise innodb_purge_threads.', 'innodb_purge_threads'))
    elif hll is not None and hll >= 100000:
        F.append(_f('vacuum', 'warn', f'History list length is {hll:,.0f}', 'Purge is falling behind, usually because a transaction stays open.', 'Look for long transactions.'))
    tables = [{'table': r[0], 'engine': r[1], 'rows': _int(r[2]) or 0, 'data': _int(r[3]) or 0, 'index': _int(r[4]) or 0, 'free': _int(r[5]) or 0}
              for r in tag.get('#tables') or [] if len(r) >= 6]
    frag = [x for x in tables if x['free'] > 100 * MB and x['free'] > 0.2 * (x['data'] + x['index'])]
    if frag:
        F.append(_f('vacuum', 'info', f'{len(frag)} table(s) have much free space inside', 'Space freed by deletes stays inside the table file.',
                    'OPTIMIZE TABLE (rebuilds the table; online for InnoDB but it uses I/O) if the space is needed back.', None,
                    [f'{x["table"]}: {_bytes(x["free"])} free of {_bytes(x["data"] + x["index"])}' for x in sorted(frag, key=lambda x: -x['free'])[:10]]))
    if str(var.get('innodb_file_per_table', 'ON')).upper() in ('OFF', '0'):
        F.append(_f('vacuum', 'warn', 'innodb_file_per_table is off', 'Every table lives in the shared system tablespace, which never shrinks.', 'Turn it on.', 'innodb_file_per_table'))
    if not [x for x in F if x['area'] == 'vacuum']:
        F.append(_f('vacuum', 'ok', 'Purge keeps up', f'History list length {hll:,.0f}.' if hll is not None else 'No undo backlog and no badly fragmented table.'))

    # ---------------------------------------------------------------- indexes
    nopk = [{'table': r[0], 'rows': _int(r[1]) or 0} for r in tag.get('#nopk') or []]
    if nopk:
        F.append(_f('indexes', 'warn', f'{len(nopk)} table(s) have no primary key', 'InnoDB then clusters on a hidden row ID: replication applies their changes by full scans and lags.',
                    'Add a primary key.', None, [f'{x["table"]} (~{x["rows"]:,} rows)' for x in nopk[:10]]))
    myisam = [x for x in tables if x['engine'].lower() in ('myisam', 'aria') and x['rows'] > 0]
    if myisam:
        F.append(_f('indexes', 'warn', f'{len(myisam)} table(s) do not use InnoDB', 'MyISAM / Aria lock the whole table on every write and are not crash-safe the same way.',
                    'ALTER TABLE ... ENGINE = InnoDB.', None, [f'{x["table"]} ({x["engine"]})' for x in myisam[:10]]))
    dup = [{'table': r[0], 'indexes': r[1], 'columns': r[2] if len(r) > 2 else ''} for r in tag.get('#dup') or []]
    if dup:
        F.append(_f('indexes', 'warn', f'{len(dup)} set(s) of duplicate indexes', 'Identical indexes double the write cost for nothing.', 'Keep one of each set.', None,
                    [f'{x["table"]}: {x["indexes"]} on ({x["columns"]})' for x in dup[:10]]))
    ps_on = str(var.get('performance_schema', 'OFF')).upper() in ('ON', '1')
    unused = [{'table': r[0], 'index': r[1]} for r in tag.get('#unused') or []] if ps_on else []
    if unused and uptime > 7 * 86400:
        F.append(_f('indexes', 'info', f'{len(unused)} index(es) were not used since the server started ({_dur(uptime)} ago)',
                    'Every index slows every write. A replica may still use them.', 'Check a full business cycle, then drop the ones nobody needs.', None,
                    [f'{x["table"]}: {x["index"]}' for x in unused[:15]]))
    scans = [{'table': r[0], 'reads': _int(r[1]) or 0} for r in tag.get('#scans') or []] if ps_on else []
    big = {x['table']: x for x in tables if x['data'] > 100 * MB}
    want = [s for s in scans if s['table'] in big and s['reads'] > 1000000]
    if want:
        F.append(_f('indexes', 'warn', f'{len(want)} large table(s) are read mostly without an index',
                    'Rows read by full table scans; repeated, that is the usual cause of high disk reads.',
                    'Find the statements in Query performance and add an index that matches their WHERE clause.', None,
                    [f'{s["table"]} ({_bytes(big[s["table"]]["data"])}) - {s["reads"]:,} rows read without an index' for s in want[:10]]))
    rnd, key = num(st, 'handler_read_rnd_next') or 0, num(st, 'handler_read_key') or 0
    if rnd > 10 * max(1, key) and rnd > 1e8:
        F.append(_f('indexes', 'info', 'Most rows are read by scanning, not by index lookups', f'Handler_read_rnd_next {rnd:,.0f} vs Handler_read_key {key:,.0f} since start.',
                    'Look for statements without a usable index (Query performance, rows examined).'))
    if not [x for x in F if x['area'] == 'indexes']:
        F.append(_f('indexes', 'ok', 'Indexes look right', 'Every table has a primary key and no duplicate indexes were found.'))

    # ---------------------------------------------------------------- configuration
    cfg = []

    def setting(name, cur, rec, ok, why, level='warn'):
        cfg.append({'name': name, 'current': cur, 'recommended': rec, 'ok': bool(ok), 'why': why, 'source': ''})
        if not ok:
            F.append(_f('config', level, f'{name} = {cur}', why, f'Suggested starting point: {rec}.', name))

    data_bytes = sum(x['data'] + x['index'] for x in tables if x['engine'].lower() == 'innodb')
    bp = num(var, 'innodb_buffer_pool_size') or 0
    if ram:
        target = min(ram * 0.7, max(data_bytes * 1.2, 128 * MB))
        ok = bp >= 0.9 * target and bp <= 0.85 * ram
        setting('innodb_buffer_pool_size', _bytes(bp), f'{_bytes(ram * 0.7)} (70% of {_bytes(ram)}) on a dedicated server, or the data size ({_bytes(data_bytes)}) if smaller',
                ok, 'InnoDB\'s cache of data and indexes. Too small: reads go to disk; over about 85% of memory: the server swaps.' if bp <= 0.85 * ram
                else 'Larger than 85% of memory: the server may swap or be killed for lack of memory.', 'bad' if bp > 0.9 * ram else 'warn')
    redo = num(var, 'innodb_redo_log_capacity') or ((num(var, 'innodb_log_file_size') or 0) * (num(var, 'innodb_log_files_in_group') or 1))
    per_hour = (num(st, 'innodb_os_log_written') or 0) / uptime * 3600 if uptime > 3600 else None
    if per_hour:
        setting('innodb_redo_log_capacity' if var.get('innodb_redo_log_capacity') else 'innodb_log_file_size', _bytes(redo),
                f'about one hour of log writes ({_bytes(per_hour)} per hour on average)', redo >= per_hour * 0.5,
                'A redo log that fills quickly forces InnoDB to flush pages early (checkpoints), which slows writes.')
    fl = str(var.get('innodb_flush_log_at_trx_commit', '1'))
    if fl != '1':
        cfg.append({'name': 'innodb_flush_log_at_trx_commit', 'current': fl, 'recommended': '1 (unless losing up to a second of commits is acceptable)', 'ok': True,
                    'why': 'With 0 or 2 a crash can lose the last second of committed transactions.', 'source': ''})
    fm = str(var.get('innodb_flush_method', ''))
    setting('innodb_flush_method', fm or '-', 'O_DIRECT', fm.upper().startswith('O_DIRECT') or not fm,
            'Without O_DIRECT data pages are cached twice, once by InnoDB and again by the operating system.', 'info')
    ioc = num(var, 'innodb_io_capacity') or 0
    if ssd is True:
        setting('innodb_io_capacity', f'{ioc:.0f}', '1000 to 2000 on SSD', ioc >= 1000, 'How many pages per second InnoDB may flush in the background; 200 is sized for one spinning disk.', 'info')
    if str(var.get('log_bin', 'OFF')).upper() in ('ON', '1') and str(var.get('sync_binlog', '1')) != '1':
        cfg.append({'name': 'sync_binlog', 'current': var.get('sync_binlog'), 'recommended': '1', 'ok': True,
                    'why': 'Other values can lose binary log events on a crash, and replicas then differ from the source.', 'source': ''})
    tc = num(var, 'thread_cache_size') or 0
    created, cons = num(st, 'threads_created') or 0, num(st, 'connections') or 0
    if cons > 1000:
        setting('thread_cache_size', f'{tc:.0f}', 'raise until Threads_created grows slowly', created / cons < 0.05,
                f'{100 * created / cons:.0f}% of connections needed a new thread.', 'info')
    toc = num(var, 'table_open_cache') or 0
    opened = num(st, 'opened_tables') or 0
    if uptime > 3600:
        setting('table_open_cache', f'{toc:.0f}', 'raise until Opened_tables grows slowly', opened / uptime * 3600 < 600 or (num(st, 'open_tables') or 0) < toc,
                f'Tables are opened {opened / uptime * 3600:,.0f} times an hour: the cache is too small.', 'info')
    tmp, heap = num(var, 'tmp_table_size') or 0, num(var, 'max_heap_table_size') or 0
    if tmp and heap and tmp != heap:
        setting('max_heap_table_size', _bytes(heap), f'the same as tmp_table_size ({_bytes(tmp)})', False,
                'The smaller of the two limits in-memory temporary tables.', 'info')
    for name in ('sort_buffer_size', 'join_buffer_size', 'read_rnd_buffer_size'):
        v = num(var, name) or 0
        if v > 4 * MB:
            setting(name, _bytes(v), '256KB to 2MB globally (raise per session when needed)', False,
                    'Allocated per session (join_buffer_size per join): large global values waste memory and can be slower.', 'info')
    if str(var.get('query_cache_type', 'OFF')).upper() in ('ON', '1', 'DEMAND') and (num(var, 'query_cache_size') or 0) > 0:
        setting('query_cache_type', str(var.get('query_cache_type')), 'OFF', False, 'The query cache serializes on one lock and is invalidated by every write.', 'info')
    if not [x for x in F if x['area'] == 'config']:
        F.append(_f('config', 'ok', 'The main settings fit this machine', 'Compared with the starting points for its memory, cores and disks.'))

    # ---------------------------------------------------------------- write path
    lw = num(st, 'innodb_log_waits') or 0
    if lw > 0:
        F.append(_f('writes', 'warn', f'Writes waited {lw:,.0f} times for the log buffer', 'The log buffer filled before it was written.',
                    'Raise innodb_log_buffer_size (64MB).', 'innodb_log_buffer_size'))
    wf = num(st, 'innodb_buffer_pool_wait_free') or 0
    if wf > 0:
        F.append(_f('writes', 'warn', 'Reads had to wait for free pages', f'Innodb_buffer_pool_wait_free = {wf:,.0f}: flushing cannot keep up.',
                    'Raise innodb_io_capacity (SSD) and check the redo log size.', 'innodb_io_capacity'))
    dirty = 100.0 * (num(st, 'innodb_buffer_pool_pages_dirty') or 0) / max(1, num(st, 'innodb_buffer_pool_pages_total') or 1)
    writes = {'redo_per_hour': per_hour, 'redo_capacity': redo, 'dirty_percent': round(dirty, 1), 'log_waits': lw, 'wait_free': wf,
              'binlog': str(var.get('log_bin', 'OFF')).upper() in ('ON', '1'), 'flush_log_at_trx_commit': fl}
    if dirty > 75:
        F.append(_f('writes', 'warn', f'{dirty:.0f}% of the buffer pool is dirty', 'Pages wait long to be written: a crash recovery takes longer and reads may stall.',
                    'Raise innodb_io_capacity.', 'innodb_io_capacity'))
    if not [x for x in F if x['area'] == 'writes']:
        F.append(_f('writes', 'ok', 'Pages reach the disk in time', f'{dirty:.0f}% of the buffer pool is dirty; no waits for the log or free pages.'))

    # ---------------------------------------------------------------- memory and cache
    req, reads = num(st, 'innodb_buffer_pool_read_requests') or 0, num(st, 'innodb_buffer_pool_reads') or 0
    hit = round(100.0 * (1 - reads / req), 2) if req else None
    if hit is not None and hit < 95 and req > 1e6:
        F.append(_f('memory', 'warn', f'{100 - hit:.1f}% of page reads go to disk', 'The buffer pool does not hold the working set.',
                    'Raise innodb_buffer_pool_size if memory allows, and look for full scans.', 'innodb_buffer_pool_size'))
    tdisk, tall = num(st, 'created_tmp_disk_tables') or 0, num(st, 'created_tmp_tables') or 0
    if tall > 1000 and tdisk / tall > 0.25:
        F.append(_f('memory', 'warn', f'{100 * tdisk / tall:.0f}% of temporary tables are written to disk', 'GROUP BY, DISTINCT and sorts that do not fit in memory.',
                    'Raise tmp_table_size and max_heap_table_size together; text and blob columns always go to disk on older versions.', 'tmp_table_size'))
    smp = num(st, 'sort_merge_passes') or 0
    if smp > 1000:
        F.append(_f('memory', 'info', f'Sorts needed {smp:,.0f} merge passes', 'Sorts did not fit in sort_buffer_size.', 'Raise it for the sessions that sort large results.', 'sort_buffer_size'))
    if ram and maxc:
        per = sum(num(var, k) or 0 for k in ('sort_buffer_size', 'join_buffer_size', 'read_buffer_size', 'read_rnd_buffer_size'))
        worst = bp + maxc * per
        if worst > ram * 1.2:
            F.append(_f('memory', 'warn', 'Memory could run out if every connection used its buffers', f'buffer pool + max_connections x session buffers = {_bytes(worst)} on {_bytes(ram)}.',
                        'Lower max_connections (pool) or the session buffers.', 'max_connections'))
    if not [x for x in F if x['area'] == 'memory']:
        F.append(_f('memory', 'ok', 'Memory use is safe', f'{hit}% of page reads come from the buffer pool.' if hit is not None else 'No risk of running out of memory.'))

    # ---------------------------------------------------------------- instrumentation
    for name, ok, why, rec, level in (
            ('slow_query_log', str(var.get('slow_query_log', 'OFF')).upper() in ('ON', '1'), 'Slow statements are not logged.', 'ON', 'warn'),
            ('long_query_time', (num(var, 'long_query_time') or 10) <= 2, 'Only statements slower than this are logged as slow.', '1 (second)', 'info'),
            ('performance_schema', ps_on, 'Without it, statement statistics, unused indexes and lock details cannot be read.', 'ON', 'warn')):
        cfg.append({'name': name, 'current': var.get(name, '-'), 'recommended': rec, 'ok': ok, 'why': why, 'source': ''})
        if not ok:
            F.append(_f('tools', level, f'{name} = {var.get(name, "-")}', why, f'Set it to {rec}.', name))
    if not _int(((tag.get('#sys') or [[0]])[0] or [0])[0]):
        F.append(_f('tools', 'info', 'The sys schema is not installed', 'Its views summarise performance_schema for people.', 'Install it (mysql_sys_schema / mariadb sys).'))
    if not [x for x in F if x['area'] == 'tools']:
        F.append(_f('tools', 'ok', 'The instrumentation is in place', 'Slow-query log and performance_schema are on.'))

    procs = [{'command': r[0], 'state': r[1], 'n': _int(r[2]) or 0, 'longest': _num(r[3]) or 0} for r in tag.get('#proc') or [] if len(r) >= 4]
    data = {
        'mariadb': mariadb, 'version': var.get('version'), 'uptime': uptime, 'pool': {'total': conn, 'active': running, 'max': maxc, 'peak': num(st, 'max_used_connections'),
                                                                                       'oldest_xact': oldest, 'oldest_idle_txn': idle_age, 'waiting_locks': waiting},
        'waits': [{'state': p['command'], 'wtype': p['command'], 'wevent': p['state'], 'n': p['n'], 'longest': p['longest']} for p in procs],
        'history_list_length': hll, 'settings': cfg, 'writes': writes,
        'cache': [{'database': 'InnoDB buffer pool', 'hit_percent': hit, 'size': bp}],
        'tables': sorted(tables, key=lambda x: -(x['data'] + x['index']))[:15], 'scan_tables': scans[:15], 'performance_schema': ps_on,
        'tmp': {'disk': tdisk, 'all': tall},
    }
    return F, data


# ====================================================================== both
def review(t, ctx):
    try:
        mach = machine(t)
    except Exception:  # noqa: BLE001 - the review still works without the machine's size
        mach = {'memory': None, 'cores': None, 'disks': {}, 'ssd': None}
    pg = ctx.profile['family'] == 'postgresql'
    findings, data = (_pg_review if pg else _my_review)(t, ctx, mach)
    order = {'bad': 0, 'warn': 1, 'info': 2, 'ok': 3}
    findings.sort(key=lambda f: order[f['level']])
    areas = []
    for key, title, summary in AREAS:
        if not pg and key in _MYSQL_TITLES:
            title, summary = _MYSQL_TITLES[key]
        mine = [f for f in findings if f['area'] == key]
        counts = {lv: sum(1 for f in mine if f['level'] == lv) for lv in ('bad', 'warn', 'info')}
        areas.append({'id': key, 'title': title, 'summary': summary, 'counts': counts,
                      'level': 'bad' if counts['bad'] else 'warn' if counts['warn'] else 'info' if counts['info'] else 'ok'})
    return {'engine': ctx.profile['family'], 'machine': mach, 'areas': areas, 'findings': findings, 'data': data}
