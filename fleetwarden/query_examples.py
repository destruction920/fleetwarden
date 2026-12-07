"""Ready-made read-only statements for the query editor, per engine family.
Every one of them must pass the engine's own SQL guard (a test enforces it)."""

EXAMPLES = {
    'postgresql': [
        ('Server version', "SELECT version()"),
        ('Uptime', "SELECT now() - pg_postmaster_start_time() AS uptime"),
        ('Database sizes', "SELECT datname, pg_size_pretty(pg_database_size(datname)) AS size FROM pg_database ORDER BY pg_database_size(datname) DESC"),
        ('Connections by state', "SELECT state, count(*) FROM pg_stat_activity GROUP BY state ORDER BY count(*) DESC"),
        ('Queries running longer than a minute', "SELECT pid, now() - query_start AS runtime, usename, left(query, 120) AS query FROM pg_stat_activity WHERE state = 'active' AND now() - query_start > interval '1 minute' ORDER BY runtime DESC"),
        ('Cache hit ratio per database', "SELECT datname, round(100.0 * blks_hit / nullif(blks_hit + blks_read, 0), 2) AS hit_percent FROM pg_stat_database WHERE datname IS NOT NULL ORDER BY datname"),
        ('Replication status', "SELECT client_addr, state, sync_state, replay_lag FROM pg_stat_replication"),
        ('Largest tables', "SELECT schemaname, relname, pg_size_pretty(pg_total_relation_size(relid)) AS total FROM pg_catalog.pg_statio_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 20"),
        ('Blocked sessions', "SELECT pid, pg_blocking_pids(pid) AS blocked_by, left(query, 120) AS query FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0"),
        ('One setting', "SHOW max_connections"),
    ],
    'mysql': [
        ('Server version', "SELECT VERSION() AS version"),
        ('Uptime (seconds)', "SHOW GLOBAL STATUS LIKE 'Uptime'"),
        ('Database sizes', "SELECT table_schema AS db, ROUND(SUM(data_length + index_length) / 1024 / 1024, 1) AS size_mb FROM information_schema.tables GROUP BY table_schema ORDER BY size_mb DESC"),
        ('Running sessions', "SHOW FULL PROCESSLIST"),
        ('Connections', "SHOW GLOBAL STATUS LIKE 'Threads_%'"),
        ('Largest tables', "SELECT table_schema, table_name, ROUND((data_length + index_length) / 1024 / 1024, 1) AS size_mb FROM information_schema.tables ORDER BY (data_length + index_length) DESC LIMIT 20"),
        ('InnoDB buffer pool', "SHOW GLOBAL STATUS LIKE 'Innodb_buffer_pool%'"),
        ('One variable', "SHOW GLOBAL VARIABLES LIKE 'max_connections'"),
    ],
}
EXAMPLES['mariadb'] = EXAMPLES['mysql']


def for_family(family):
    return [{'label': label, 'sql': sql} for label, sql in EXAMPLES.get(family, [])]
