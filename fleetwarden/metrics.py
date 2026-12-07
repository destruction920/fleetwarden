"""
Metrics, collected without installing anything on the database servers.

Each collection opens the server's normal connection (SSH, docker exec, ...) and runs two read-only
things: one small shell script that reads the kernel's own counters under /proc, and one SQL
statement that reads the database's statistics views. The numbers come back to the portal, which
turns counters into rates and stores them on its own disk (metrics_store.py).

`CATALOG` is what the browser draws from: a new metric is one entry here plus the value in `derive`.
"""
import csv
import io
import re
import time

from . import ops
from .transport import TransportError
from .transport.base import quote

# unit: percent | bytes | bytes_per_sec | count | per_sec | seconds | state
CATALOG = [
    {'key': 'server_up', 'label': 'Server reachable', 'unit': 'state', 'group': 'Availability', 'description': '1 when the portal could reach the server, 0 when it could not.'},
    {'key': 'db_up', 'label': 'Database is up', 'unit': 'state', 'group': 'Availability', 'description': '1 when the database answered a query, 0 when it did not.'},
    {'key': 'cpu_percent', 'label': 'CPU percent', 'unit': 'percent', 'group': 'Compute', 'description': 'Share of processor time in use, across all cores.'},
    {'key': 'load1', 'label': 'Load average (1 min)', 'unit': 'count', 'group': 'Compute', 'description': 'Processes running or waiting to run, averaged over one minute.'},
    {'key': 'memory_percent', 'label': 'Memory percent', 'unit': 'percent', 'group': 'Memory', 'description': 'Share of memory that is not available to new work.'},
    {'key': 'memory_used', 'label': 'Memory used', 'unit': 'bytes', 'group': 'Memory', 'description': 'Memory in use, not counting what the system can reclaim.'},
    {'key': 'swap_percent', 'label': 'Swap percent', 'unit': 'percent', 'group': 'Memory', 'description': 'Share of swap space in use.'},
    {'key': 'storage_percent', 'label': 'Storage percent', 'unit': 'percent', 'group': 'Storage', 'description': 'How full the disk that holds the database is.'},
    {'key': 'storage_used', 'label': 'Storage used', 'unit': 'bytes', 'group': 'Storage', 'description': 'Space used on the disk that holds the database.'},
    {'key': 'storage_free', 'label': 'Storage free', 'unit': 'bytes', 'group': 'Storage', 'description': 'Space left on the disk that holds the database.'},
    {'key': 'db_size', 'label': 'Database size', 'unit': 'bytes', 'group': 'Storage', 'description': 'Total size of all databases on the server.'},
    {'key': 'disk_read_bps', 'label': 'Disk read', 'unit': 'bytes_per_sec', 'group': 'Storage', 'description': 'Bytes read from disk per second.'},
    {'key': 'disk_write_bps', 'label': 'Disk write', 'unit': 'bytes_per_sec', 'group': 'Storage', 'description': 'Bytes written to disk per second.'},
    {'key': 'net_in_bps', 'label': 'Network in', 'unit': 'bytes_per_sec', 'group': 'Network', 'description': 'Bytes received per second on all network interfaces.'},
    {'key': 'net_out_bps', 'label': 'Network out', 'unit': 'bytes_per_sec', 'group': 'Network', 'description': 'Bytes sent per second on all network interfaces.'},
    {'key': 'connections', 'label': 'Connections', 'unit': 'count', 'group': 'Database', 'description': 'Client connections open right now.'},
    {'key': 'active_connections', 'label': 'Active connections', 'unit': 'count', 'group': 'Database', 'description': 'Connections that are running a statement right now.'},
    {'key': 'connections_percent', 'label': 'Connections percent', 'unit': 'percent', 'group': 'Database', 'description': 'Open connections as a share of the maximum allowed.'},
    {'key': 'tps', 'label': 'Transactions per second', 'unit': 'per_sec', 'group': 'Database', 'description': 'Commits and rollbacks per second.'},
    {'key': 'qps', 'label': 'Queries per second', 'unit': 'per_sec', 'group': 'Database', 'families': ['mysql'], 'description': 'Statements executed per second.'},
    {'key': 'slow_queries', 'label': 'Slow queries', 'unit': 'count', 'group': 'Database', 'families': ['mysql'], 'description': 'Statements that ran longer than the slow-query threshold since the last sample.'},
    {'key': 'cache_hit_percent', 'label': 'Cache hit percent', 'unit': 'percent', 'group': 'Database', 'description': 'Share of page reads served from memory instead of disk (InnoDB buffer pool on MySQL / MariaDB).'},
    {'key': 'deadlocks', 'label': 'Deadlocks', 'unit': 'count', 'group': 'Database', 'description': 'Deadlocks detected since the last sample (MySQL does not count them; MariaDB and PostgreSQL do).'},
    {'key': 'longest_query_seconds', 'label': 'Longest running query', 'unit': 'seconds', 'group': 'Database', 'description': 'How long the oldest statement that is still running has been running.'},
    {'key': 'replication_lag_seconds', 'label': 'Replication lag', 'unit': 'seconds', 'group': 'Database', 'families': ['postgresql'], 'description': 'How far a standby is behind its primary. Zero on a primary.'},
    {'key': 'db_uptime', 'label': 'Database uptime', 'unit': 'seconds', 'group': 'Database', 'description': 'Time since the database last started.'},
    # ---- more, as a managed cloud database shows them (Azure Database for PostgreSQL / MySQL flexible server)
    {'key': 'cpu_iowait_percent', 'label': 'CPU I/O wait', 'unit': 'percent', 'group': 'Compute', 'description': 'Share of processor time spent waiting for the disk.'},
    {'key': 'read_iops', 'label': 'Read IOPS', 'unit': 'per_sec', 'group': 'I/O', 'description': 'Disk read operations per second.'},
    {'key': 'write_iops', 'label': 'Write IOPS', 'unit': 'per_sec', 'group': 'I/O', 'description': 'Disk write operations per second.'},
    {'key': 'iops', 'label': 'IOPS', 'unit': 'per_sec', 'group': 'I/O', 'description': 'Disk read and write operations per second.'},
    {'key': 'io_percent', 'label': 'I/O busy percent', 'unit': 'percent', 'group': 'I/O', 'description': 'Share of time the busiest disk was busy (like "IO consumption percent").'},
    {'key': 'disk_queue_depth', 'label': 'Disk queue depth', 'unit': 'count', 'group': 'I/O', 'description': 'Disk operations in flight at the moment of the sample.'},
    {'key': 'backup_storage', 'label': 'Backup storage used', 'unit': 'bytes', 'group': 'Storage', 'description': "Space this server's backups take in the portal's backup folder."},
    {'key': 'wal_storage', 'label': 'Transaction log storage used', 'unit': 'bytes', 'group': 'Storage', 'families': ['postgresql'], 'description': 'Size of the write-ahead log folder (pg_wal).'},
    {'key': 'max_connections', 'label': 'Maximum connections', 'unit': 'count', 'group': 'Connections', 'description': 'How many connections the database allows.'},
    {'key': 'connections_opened', 'label': 'Connections opened', 'unit': 'count', 'group': 'Connections', 'description': 'New connections since the last sample (succeeded connections).'},
    {'key': 'failed_connections', 'label': 'Failed connections', 'unit': 'count', 'group': 'Connections', 'families': ['mysql'], 'description': 'Connection attempts that failed (wrong password, no access, ...) since the last sample.'},
    {'key': 'aborted_clients', 'label': 'Aborted clients', 'unit': 'count', 'group': 'Connections', 'families': ['mysql'], 'description': 'Connections that ended without closing properly since the last sample.'},
    {'key': 'sessions_ended_abnormally', 'label': 'Sessions ended abnormally', 'unit': 'count', 'group': 'Connections', 'families': ['postgresql'], 'description': 'Sessions that were abandoned, killed or ended by an error since the last sample (PostgreSQL 14 and newer).'},
    {'key': 'sessions_idle', 'label': 'Idle sessions', 'unit': 'count', 'group': 'Sessions', 'description': 'Connections that are open and doing nothing.'},
    {'key': 'sessions_idle_in_transaction', 'label': 'Idle in transaction', 'unit': 'count', 'group': 'Sessions', 'description': 'Connections that opened a transaction and wait (they hold locks and stop vacuum).'},
    {'key': 'idle_in_transaction_seconds', 'label': 'Oldest idle in transaction', 'unit': 'seconds', 'group': 'Sessions', 'description': 'How long the oldest session has kept a transaction open while doing nothing (it holds locks and stops cleanup).'},
    {'key': 'sessions_waiting_lock', 'label': 'Sessions waiting for a lock', 'unit': 'count', 'group': 'Sessions', 'description': 'Connections blocked by a lock another one holds.'},
    {'key': 'threads_running', 'label': 'Threads running', 'unit': 'count', 'group': 'Sessions', 'families': ['mysql'], 'description': 'Connections running a statement right now.'},
    {'key': 'oldest_backend_seconds', 'label': 'Oldest connection', 'unit': 'seconds', 'group': 'Sessions', 'families': ['postgresql'], 'description': 'Age of the oldest client connection.'},
    {'key': 'longest_transaction_seconds', 'label': 'Longest transaction', 'unit': 'seconds', 'group': 'Sessions', 'description': 'How long the oldest open transaction has been open.'},
    {'key': 'commits_per_sec', 'label': 'Commits per second', 'unit': 'per_sec', 'group': 'Transactions', 'description': 'Transactions committed per second.'},
    {'key': 'rollbacks_per_sec', 'label': 'Rollbacks per second', 'unit': 'per_sec', 'group': 'Transactions', 'description': 'Transactions rolled back per second.'},
    {'key': 'rows_returned_per_sec', 'label': 'Rows returned', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['postgresql'], 'description': 'Rows read by scans per second (tup_returned).'},
    {'key': 'rows_fetched_per_sec', 'label': 'Rows fetched', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['postgresql'], 'description': 'Rows fetched by index scans per second (tup_fetched).'},
    {'key': 'rows_inserted_per_sec', 'label': 'Rows inserted', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['postgresql'], 'description': 'Rows inserted per second.'},
    {'key': 'rows_updated_per_sec', 'label': 'Rows updated', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['postgresql'], 'description': 'Rows updated per second.'},
    {'key': 'rows_deleted_per_sec', 'label': 'Rows deleted', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['postgresql'], 'description': 'Rows deleted per second.'},
    {'key': 'selects_per_sec', 'label': 'SELECT statements', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'SELECT statements per second.'},
    {'key': 'inserts_per_sec', 'label': 'INSERT statements', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'INSERT statements per second.'},
    {'key': 'updates_per_sec', 'label': 'UPDATE statements', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'UPDATE statements per second.'},
    {'key': 'deletes_per_sec', 'label': 'DELETE statements', 'unit': 'per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'DELETE statements per second.'},
    {'key': 'db_bytes_in', 'label': 'Database traffic in', 'unit': 'bytes_per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'Bytes received from clients per second.'},
    {'key': 'db_bytes_out', 'label': 'Database traffic out', 'unit': 'bytes_per_sec', 'group': 'Traffic', 'families': ['mysql'], 'description': 'Bytes sent to clients per second.'},
    {'key': 'temp_files', 'label': 'Temporary files', 'unit': 'count', 'group': 'Temporary data', 'families': ['postgresql'], 'description': 'Temporary files written by queries since the last sample (sorts or hashes that did not fit in work_mem).'},
    {'key': 'temp_bytes_per_sec', 'label': 'Temporary data written', 'unit': 'bytes_per_sec', 'group': 'Temporary data', 'families': ['postgresql'], 'description': 'Bytes written to temporary files per second.'},
    {'key': 'tmp_disk_tables', 'label': 'Temporary tables on disk', 'unit': 'count', 'group': 'Temporary data', 'families': ['mysql'], 'description': 'Internal temporary tables written to disk since the last sample.'},
    {'key': 'tmp_tables', 'label': 'Temporary tables', 'unit': 'count', 'group': 'Temporary data', 'families': ['mysql'], 'description': 'Internal temporary tables created since the last sample.'},
    {'key': 'row_lock_waits', 'label': 'Row lock waits', 'unit': 'count', 'group': 'Locks', 'families': ['mysql'], 'description': 'Times a statement had to wait for a row lock, since the last sample (InnoDB).'},
    {'key': 'row_lock_time_ms', 'label': 'Row lock wait time', 'unit': 'count', 'group': 'Locks', 'families': ['mysql'], 'description': 'Milliseconds spent waiting for row locks since the last sample (InnoDB).'},
    {'key': 'table_lock_waits', 'label': 'Table lock waits', 'unit': 'count', 'group': 'Locks', 'families': ['mysql'], 'description': 'Times a statement had to wait for a table lock since the last sample.'},
    {'key': 'conflicts', 'label': 'Recovery conflicts', 'unit': 'count', 'group': 'Locks', 'families': ['postgresql'], 'description': 'Queries cancelled on a standby because of recovery, since the last sample.'},
    {'key': 'innodb_data_read_bps', 'label': 'InnoDB data read', 'unit': 'bytes_per_sec', 'group': 'I/O', 'families': ['mysql'], 'description': 'Bytes InnoDB read per second.'},
    {'key': 'innodb_data_written_bps', 'label': 'InnoDB data written', 'unit': 'bytes_per_sec', 'group': 'I/O', 'families': ['mysql'], 'description': 'Bytes InnoDB wrote per second.'},
    {'key': 'io_read_time_ms', 'label': 'Block read time', 'unit': 'count', 'group': 'I/O', 'families': ['postgresql'], 'description': 'Milliseconds spent reading data blocks since the last sample (needs track_io_timing = on).'},
    {'key': 'io_write_time_ms', 'label': 'Block write time', 'unit': 'count', 'group': 'I/O', 'families': ['postgresql'], 'description': 'Milliseconds spent writing data blocks since the last sample (needs track_io_timing = on).'},
    {'key': 'open_tables', 'label': 'Open tables', 'unit': 'count', 'group': 'Cache', 'families': ['mysql'], 'description': 'Tables held open in the table cache.'},
    {'key': 'dirty_pages_percent', 'label': 'Dirty pages', 'unit': 'percent', 'group': 'Cache', 'families': ['mysql'], 'description': 'Share of the InnoDB buffer pool changed in memory and not yet written to disk.'},
    {'key': 'log_waits', 'label': 'Log buffer waits', 'unit': 'count', 'group': 'Transaction log', 'families': ['mysql'], 'description': 'Times a write had to wait because the InnoDB log buffer was full (since the last sample). Above zero: innodb_log_buffer_size is too small.'},
    {'key': 'history_list_length', 'label': 'History list length', 'unit': 'count', 'group': 'Maintenance', 'families': ['mysql'], 'description': 'Undo records not yet purged by InnoDB (grows with long transactions).'},
    {'key': 'dead_tuples', 'label': 'Dead rows', 'unit': 'count', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'Rows waiting for vacuum, in the tables of the portal\'s default database.'},
    {'key': 'live_tuples', 'label': 'Live rows', 'unit': 'count', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'Rows in the tables of the portal\'s default database.'},
    {'key': 'autovacuum_workers', 'label': 'Autovacuum workers', 'unit': 'count', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'Autovacuum processes running right now.'},
    {'key': 'max_xid_age', 'label': 'Maximum used transaction IDs', 'unit': 'count', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'Age of the oldest unfrozen transaction ID of any database (wraparound risk grows with it).'},
    {'key': 'xid_wraparound_percent', 'label': 'Transaction ID wraparound', 'unit': 'percent', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'How far the oldest transaction ID is toward the 2 billion limit.'},
    {'key': 'wal_bytes_per_sec', 'label': 'Transaction log written', 'unit': 'bytes_per_sec', 'group': 'Transaction log', 'description': 'Write-ahead log produced (or replayed on a standby) per second.'},
    {'key': 'checkpoints', 'label': 'Checkpoints', 'unit': 'count', 'group': 'Transaction log', 'families': ['postgresql'], 'description': 'Checkpoints since the last sample.'},
    {'key': 'checkpoints_requested_percent', 'label': 'Checkpoints forced early', 'unit': 'percent', 'group': 'Transaction log', 'families': ['postgresql'], 'description': 'Share of checkpoints started because the log grew past max_wal_size instead of on schedule (since statistics were reset). Above 10% the log is too small for the write load.'},
    {'key': 'checksum_failures', 'label': 'Data checksum failures', 'unit': 'count', 'group': 'Maintenance', 'families': ['postgresql'], 'description': 'Pages whose checksum did not match when read (since statistics were reset). Any value means damaged storage.'},
    {'key': 'checkpoint_buffers', 'label': 'Buffers written by checkpoints', 'unit': 'count', 'group': 'Transaction log', 'families': ['postgresql'], 'description': 'Data pages written by checkpoints since the last sample.'},
    {'key': 'replicas', 'label': 'Connected replicas', 'unit': 'count', 'group': 'Replication', 'families': ['postgresql'], 'description': 'Standbys streaming from this server.'},
    {'key': 'replication_lag_bytes', 'label': 'Replication lag (bytes)', 'unit': 'bytes', 'group': 'Replication', 'families': ['postgresql'], 'description': 'How much write-ahead log the slowest standby has not replayed yet.'},
    {'key': 'inactive_slots', 'label': 'Inactive replication slots', 'unit': 'count', 'group': 'Replication', 'families': ['postgresql'], 'description': 'Replication slots nobody reads (they keep transaction log on disk).'},
    {'key': 'slot_retained_wal', 'label': 'Transaction log kept by slots', 'unit': 'bytes', 'group': 'Replication', 'families': ['postgresql'], 'description': 'Write-ahead log kept on disk for the slowest replication slot.'},
]
BY_KEY = {m['key']: m for m in CATALOG}


def catalog_for(family):
    return [{k: v for k, v in m.items() if k != 'families'} for m in CATALOG if family in m.get('families', [family])]


# Reads only /proc and df. POSIX sh, no bash-isms, so it also runs in minimal containers.
_OS_SCRIPT = r'''
echo "now=$(date +%s)"
awk '/^cpu /{t=0; for(i=2;i<=9;i++) t+=$i; printf "cpu_total=%.0f\ncpu_idle=%.0f\ncpu_iowait=%.0f\n", t, $5+$6, $6}' /proc/stat
awk '/^MemTotal:/{printf "mem_total=%.0f\n",$2*1024} /^MemAvailable:/{printf "mem_available=%.0f\n",$2*1024} /^SwapTotal:/{printf "swap_total=%.0f\n",$2*1024} /^SwapFree:/{printf "swap_free=%.0f\n",$2*1024}' /proc/meminfo
awk '{printf "load1=%s\n",$1}' /proc/loadavg
awk 'NR>2{gsub(":"," "); if($1!="lo"){rx+=$2; tx+=$10}} END{printf "net_rx=%.0f\nnet_tx=%.0f\n", rx, tx}' /proc/net/dev
awk '$3 ~ /^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+)$/ {r+=$6; w+=$10; ro+=$4; wo+=$8; q+=$12; printf "io_ticks_%s=%.0f\n", $3, $13}
  END{printf "disk_read=%.0f\ndisk_write=%.0f\ndisk_read_ops=%.0f\ndisk_write_ops=%.0f\ndisk_inflight=%.0f\n", r*512, w*512, ro, wo, q}' /proc/diskstats 2>/dev/null
DIR={dir}
MNT=$(awk -v p="$DIR" '{m=$2; if (m=="/" || p==m || index(p, m"/")==1) { if (length(m)>length(b)) b=m }} END{print b}' /proc/mounts 2>/dev/null)
df -Pk "${MNT:-/}" 2>/dev/null | awk 'NR==2{printf "fs_total=%.0f\nfs_used=%.0f\nfs_avail=%.0f\n", $2*1024, $3*1024, $4*1024}'
'''

_PG_SQL = (
    "SELECT 'connections', count(*)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend' "
    "UNION ALL SELECT 'active_connections', count(*)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend' AND state = 'active' AND pid <> pg_backend_pid() "
    "UNION ALL SELECT 'max_connections', setting::numeric FROM pg_settings WHERE name = 'max_connections' "
    "UNION ALL SELECT 'xacts', coalesce(sum(xact_commit + xact_rollback), 0)::numeric FROM pg_stat_database "
    "UNION ALL SELECT 'deadlocks_total', coalesce(sum(deadlocks), 0)::numeric FROM pg_stat_database "
    "UNION ALL SELECT 'blks_read', coalesce(sum(blks_read), 0)::numeric FROM pg_stat_database "
    "UNION ALL SELECT 'blks_hit', coalesce(sum(blks_hit), 0)::numeric FROM pg_stat_database "
    "UNION ALL SELECT 'db_size', coalesce(sum(pg_database_size(oid)), 0)::numeric FROM pg_database WHERE datallowconn "
    "UNION ALL SELECT 'db_uptime', extract(epoch FROM now() - pg_postmaster_start_time())::numeric "
    "UNION ALL SELECT 'longest_query', coalesce(max(extract(epoch FROM now() - query_start)), 0)::numeric FROM pg_stat_activity "
    "WHERE backend_type = 'client backend' AND state = 'active' AND pid <> pg_backend_pid() "
    "UNION ALL SELECT 'replication_lag', (CASE WHEN pg_is_in_recovery() THEN coalesce(extract(epoch FROM now() - pg_last_xact_replay_timestamp()), 0) ELSE 0 END)::numeric"
)
_PG_MORE = (
    " UNION ALL SELECT 'server_version_num', current_setting('server_version_num')::numeric"
    " UNION ALL SELECT 'sessions_idle', count(*)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend' AND state = 'idle'"
    " UNION ALL SELECT 'sessions_idle_in_transaction', count(*)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend' AND state LIKE 'idle in transaction%'"
    " UNION ALL SELECT 'sessions_waiting_lock', count(*)::numeric FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
    " UNION ALL SELECT 'idle_in_trx_age', coalesce(max(extract(epoch FROM now() - state_change)), 0)::numeric FROM pg_stat_activity"
    " WHERE backend_type = 'client backend' AND state LIKE 'idle in transaction%'"
    " UNION ALL SELECT 'oldest_backend', coalesce(max(extract(epoch FROM now() - backend_start)), 0)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend'"
    " UNION ALL SELECT 'longest_transaction', coalesce(max(extract(epoch FROM now() - xact_start)), 0)::numeric FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()"
    " UNION ALL SELECT 'autovacuum_workers', count(*)::numeric FROM pg_stat_activity WHERE backend_type = 'autovacuum worker'"
    " UNION ALL SELECT 'xact_commit', coalesce(sum(xact_commit), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'xact_rollback', coalesce(sum(xact_rollback), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'tup_returned', coalesce(sum(tup_returned), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'tup_fetched', coalesce(sum(tup_fetched), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'tup_inserted', coalesce(sum(tup_inserted), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'tup_updated', coalesce(sum(tup_updated), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'tup_deleted', coalesce(sum(tup_deleted), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'temp_files', coalesce(sum(temp_files), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'temp_bytes', coalesce(sum(temp_bytes), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'conflicts', coalesce(sum(conflicts), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'blk_read_time', coalesce(sum(blk_read_time), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'blk_write_time', coalesce(sum(blk_write_time), 0)::numeric FROM pg_stat_database"
    " UNION ALL SELECT 'max_xid_age', coalesce(max(age(datfrozenxid)), 0)::numeric FROM pg_database"
    " UNION ALL SELECT 'dead_tuples', coalesce(sum(n_dead_tup), 0)::numeric FROM pg_stat_user_tables"
    " UNION ALL SELECT 'live_tuples', coalesce(sum(n_live_tup), 0)::numeric FROM pg_stat_user_tables"
    # a standby has no current WAL position: its replay position instead (each branch runs only when chosen)
    " UNION ALL SELECT 'wal_position', (CASE WHEN pg_is_in_recovery() THEN coalesce(pg_wal_lsn_diff(pg_last_wal_replay_lsn(), '0/0'), 0)"
    " ELSE pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0') END)::numeric"
    " UNION ALL SELECT 'replicas', count(*)::numeric FROM pg_stat_replication"
    " UNION ALL SELECT 'replication_lag_bytes', (CASE WHEN pg_is_in_recovery() THEN 0 ELSE (SELECT coalesce(max(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)), 0) FROM pg_stat_replication) END)::numeric"
    " UNION ALL SELECT 'inactive_slots', count(*)::numeric FROM pg_replication_slots WHERE NOT active"
    " UNION ALL SELECT 'slot_retained_wal', (CASE WHEN pg_is_in_recovery() THEN 0 ELSE (SELECT coalesce(max(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)), 0) FROM pg_replication_slots) END)::numeric"
    # the WAL folder: only with the right to list it (superuser or pg_monitor); otherwise left out, nothing fails
    " UNION ALL SELECT 'wal_storage', (CASE WHEN has_function_privilege('pg_ls_waldir()', 'execute') THEN (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()) END)::numeric"
)
# the checkpoint counters moved from pg_stat_bgwriter to pg_stat_checkpointer in PostgreSQL 17; session counters exist from 14
_PG_CHECKPOINTS_OLD = (" UNION ALL SELECT 'checkpoints', (checkpoints_timed + checkpoints_req)::numeric FROM pg_stat_bgwriter"
                       " UNION ALL SELECT 'checkpoints_req_pct', coalesce(round(100.0 * checkpoints_req / nullif(checkpoints_timed + checkpoints_req, 0), 2), 0)::numeric FROM pg_stat_bgwriter"
                       " UNION ALL SELECT 'checkpoint_buffers', buffers_checkpoint::numeric FROM pg_stat_bgwriter")
_PG_CHECKPOINTS_17 = (" UNION ALL SELECT 'checkpoints', (num_timed + num_requested)::numeric FROM pg_stat_checkpointer"
                      " UNION ALL SELECT 'checkpoints_req_pct', coalesce(round(100.0 * num_requested / nullif(num_timed + num_requested, 0), 2), 0)::numeric FROM pg_stat_checkpointer"
                      " UNION ALL SELECT 'checkpoint_buffers', buffers_written::numeric FROM pg_stat_checkpointer")
_PG_SESSIONS_14 = (" UNION ALL SELECT 'sessions_total', coalesce(sum(sessions), 0)::numeric FROM pg_stat_database"
                   " UNION ALL SELECT 'sessions_bad', coalesce(sum(sessions_abandoned + sessions_fatal + sessions_killed), 0)::numeric FROM pg_stat_database")


def pg_sql(version_num):
    """The PostgreSQL sample for this version (unknown on the first sample: what every version 10+ has)."""
    sql = _PG_SQL + _PG_MORE
    if version_num:
        sql += _PG_CHECKPOINTS_17 if version_num >= 170000 else _PG_CHECKPOINTS_OLD
        if version_num >= 120000:
            sql += " UNION ALL SELECT 'checksum_failures', coalesce(sum(checksum_failures), 0)::numeric FROM pg_stat_database"
        if version_num >= 140000:
            sql += _PG_SESSIONS_14
    return sql


_MYSQL_SQL = (
    "SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected','Threads_running','Questions','Com_commit','Com_rollback','Uptime','Slow_queries',"
    "'Aborted_connects','Aborted_clients','Connections','Com_select','Com_insert','Com_update','Com_delete',"
    "'Innodb_buffer_pool_read_requests','Innodb_buffer_pool_reads','Innodb_row_lock_waits','Innodb_row_lock_time',"
    "'Created_tmp_disk_tables','Created_tmp_tables','Table_locks_waited','Bytes_received','Bytes_sent',"
    "'Innodb_data_read','Innodb_data_written','Open_tables','Innodb_deadlocks','Innodb_history_list_length',"
    "'Innodb_os_log_written','Innodb_log_waits','Innodb_buffer_pool_pages_dirty','Innodb_buffer_pool_pages_total'); "
    # sessions and transactions (the same PROCESS right as the history list below)
    "SELECT 'longest_query', COALESCE(MAX(TIME), 0) FROM information_schema.PROCESSLIST WHERE COMMAND = 'Query' AND ID <> CONNECTION_ID(); "
    "SELECT 'sessions_idle', COUNT(*) FROM information_schema.PROCESSLIST WHERE COMMAND = 'Sleep'; "
    "SELECT 'longest_trx', COALESCE(MAX(TIMESTAMPDIFF(SECOND, trx_started, NOW())), 0) FROM information_schema.INNODB_TRX; "
    "SELECT 'trx_lock_wait', COUNT(*) FROM information_schema.INNODB_TRX WHERE trx_state = 'LOCK WAIT'; "
    "SELECT 'idle_in_trx', COUNT(*) FROM information_schema.INNODB_TRX t JOIN information_schema.PROCESSLIST p ON p.ID = t.trx_mysql_thread_id WHERE p.COMMAND = 'Sleep'; "
    "SELECT 'idle_in_trx_age', COALESCE(MAX(TIMESTAMPDIFF(SECOND, t.trx_started, NOW())), 0) FROM information_schema.INNODB_TRX t "
    "JOIN information_schema.PROCESSLIST p ON p.ID = t.trx_mysql_thread_id WHERE p.COMMAND = 'Sleep'; "
    "SHOW GLOBAL VARIABLES LIKE 'max_connections'; "
    "SELECT 'db_size', COALESCE(SUM(data_length + index_length), 0) FROM information_schema.tables; "
    # MySQL keeps the history list length here (MariaDB also as a status variable, above)
    "SELECT 'trx_rseg_history_len', COUNT FROM information_schema.INNODB_METRICS WHERE NAME = 'trx_rseg_history_len'"
)


def parse_pairs(text):
    """'key=value' lines -> {key: float}. Anything that is not a number is skipped."""
    out = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition('=')
        if sep:
            try:
                out[key] = float(value)
            except ValueError:
                pass
    return out


def parse_db(text, family):
    out = {}
    if family == 'postgresql':
        rows = csv.reader(io.StringIO(text))
    else:
        rows = (line.split('\t') for line in text.splitlines())
    for row in rows:
        if len(row) >= 2:
            try:
                out[row[0].strip().lower()] = float(row[1])
            except ValueError:
                pass
    return out


def _pct(part, whole):
    return round(100.0 * part / whole, 2) if whole and whole > 0 else None


def _rate(now, prev, key, seconds):
    """Per-second change of a counter since the previous sample; None on the first sample or after a counter reset."""
    if not prev or key not in now or key not in prev or seconds <= 0:
        return None
    delta = now[key] - prev[key]
    return round(delta / seconds, 3) if delta >= 0 else None


def _delta(now, prev, key):
    """How much a counter grew since the previous sample; None on the first sample or after a counter reset."""
    if not prev or key not in now or key not in prev:
        return None
    d = now[key] - prev[key]
    return d if d >= 0 else None


def derive(os_raw, db_raw, prev, family):
    """Turns raw counters into the metrics in CATALOG. `prev` is the previous call's raw values (or None)."""
    raw = {**os_raw, **{'db_' + k: v for k, v in (db_raw or {}).items()}}
    seconds = (raw.get('now', 0) - prev.get('now', 0)) if prev else 0
    m = {'server_up': 1}
    if prev and 'cpu_total' in raw and 'cpu_total' in prev:
        total, idle = raw['cpu_total'] - prev['cpu_total'], raw['cpu_idle'] - prev['cpu_idle']
        if total > 0 and idle >= 0:
            m['cpu_percent'] = round(max(0.0, min(100.0, 100.0 * (1 - idle / total))), 2)
        iowait = raw.get('cpu_iowait', 0) - prev.get('cpu_iowait', 0)
        if total > 0 and iowait >= 0 and 'cpu_iowait' in prev:
            m['cpu_iowait_percent'] = round(min(100.0, 100.0 * iowait / total), 2)
    m['load1'] = raw.get('load1')
    if raw.get('mem_total') and 'mem_available' in raw:
        m['memory_used'] = raw['mem_total'] - raw['mem_available']
        m['memory_percent'] = _pct(m['memory_used'], raw['mem_total'])
    if raw.get('swap_total'):
        m['swap_percent'] = _pct(raw['swap_total'] - raw.get('swap_free', 0), raw['swap_total'])
    if 'fs_used' in raw:
        m['storage_used'], m['storage_free'] = raw['fs_used'], raw.get('fs_avail')
        m['storage_percent'] = _pct(raw['fs_used'], raw['fs_used'] + raw.get('fs_avail', 0))
    m['disk_read_bps'], m['disk_write_bps'] = _rate(raw, prev, 'disk_read', seconds), _rate(raw, prev, 'disk_write', seconds)
    m['net_in_bps'], m['net_out_bps'] = _rate(raw, prev, 'net_rx', seconds), _rate(raw, prev, 'net_tx', seconds)
    m['read_iops'], m['write_iops'] = _rate(raw, prev, 'disk_read_ops', seconds), _rate(raw, prev, 'disk_write_ops', seconds)
    if m['read_iops'] is not None and m['write_iops'] is not None:
        m['iops'] = round(m['read_iops'] + m['write_iops'], 3)
    m['disk_queue_depth'] = raw.get('disk_inflight')
    busy = [_rate(raw, prev, k, seconds) for k in raw if k.startswith('io_ticks_')]      # ms busy per second, per disk
    busy = [b for b in busy if b is not None]
    if busy:
        m['io_percent'] = round(min(100.0, max(busy) / 10.0), 2)
    m['backup_storage'] = raw.get('backup_storage')

    if db_raw is None:
        return m, raw
    m['db_up'] = 1 if db_raw else 0
    if not db_raw:
        return m, raw
    m['max_connections'] = db_raw.get('max_connections')
    if family == 'postgresql':
        m['connections'], m['active_connections'] = db_raw.get('connections'), db_raw.get('active_connections')
        for key in ('sessions_idle', 'sessions_idle_in_transaction', 'sessions_waiting_lock', 'autovacuum_workers', 'dead_tuples',
                    'live_tuples', 'max_xid_age', 'replicas', 'replication_lag_bytes', 'inactive_slots', 'slot_retained_wal', 'wal_storage'):
            m[key] = db_raw.get(key)
        m['oldest_backend_seconds'], m['longest_transaction_seconds'] = db_raw.get('oldest_backend'), db_raw.get('longest_transaction')
        m['idle_in_transaction_seconds'] = db_raw.get('idle_in_trx_age')
        m['checkpoints_requested_percent'], m['checksum_failures'] = db_raw.get('checkpoints_req_pct'), db_raw.get('checksum_failures')
        if db_raw.get('max_xid_age') is not None:
            m['xid_wraparound_percent'] = round(100.0 * db_raw['max_xid_age'] / 2147483647, 3)
        m['commits_per_sec'], m['rollbacks_per_sec'] = _rate(raw, prev, 'db_xact_commit', seconds), _rate(raw, prev, 'db_xact_rollback', seconds)
        for name, key in (('returned', 'tup_returned'), ('fetched', 'tup_fetched'), ('inserted', 'tup_inserted'), ('updated', 'tup_updated'), ('deleted', 'tup_deleted')):
            m[f'rows_{name}_per_sec'] = _rate(raw, prev, 'db_' + key, seconds)
        m['temp_bytes_per_sec'] = _rate(raw, prev, 'db_temp_bytes', seconds)
        m['wal_bytes_per_sec'] = _rate(raw, prev, 'db_wal_position', seconds)
        for metric, key in (('temp_files', 'temp_files'), ('conflicts', 'conflicts'), ('io_read_time_ms', 'blk_read_time'), ('io_write_time_ms', 'blk_write_time'),
                            ('checkpoints', 'checkpoints'), ('checkpoint_buffers', 'checkpoint_buffers'), ('connections_opened', 'sessions_total'),
                            ('sessions_ended_abnormally', 'sessions_bad')):
            m[metric] = _delta(raw, prev, 'db_' + key)
        m['connections_percent'] = _pct(db_raw.get('connections', 0), db_raw.get('max_connections'))
        m['tps'] = _rate(raw, prev, 'db_xacts', seconds)
        m['db_size'], m['db_uptime'] = db_raw.get('db_size'), db_raw.get('db_uptime')
        m['longest_query_seconds'], m['replication_lag_seconds'] = db_raw.get('longest_query'), db_raw.get('replication_lag')
        if prev and 'db_deadlocks_total' in prev and 'db_deadlocks_total' in raw and raw['db_deadlocks_total'] >= prev['db_deadlocks_total']:
            m['deadlocks'] = raw['db_deadlocks_total'] - prev['db_deadlocks_total']
        if prev and 'db_blks_hit' in prev:
            hit, read = raw.get('db_blks_hit', 0) - prev['db_blks_hit'], raw.get('db_blks_read', 0) - prev.get('db_blks_read', 0)
            if hit >= 0 and read >= 0 and hit + read > 0:
                m['cache_hit_percent'] = _pct(hit, hit + read)
    else:
        m['connections'], m['active_connections'] = db_raw.get('threads_connected'), db_raw.get('threads_running')
        m['connections_percent'] = _pct(db_raw.get('threads_connected', 0), db_raw.get('max_connections'))
        raw['db_xacts'] = db_raw.get('com_commit', 0) + db_raw.get('com_rollback', 0)
        m['tps'] = _rate(raw, prev, 'db_xacts', seconds)
        m['qps'] = _rate(raw, prev, 'db_questions', seconds)
        m['db_size'], m['db_uptime'] = db_raw.get('db_size'), db_raw.get('uptime')
        if prev and 'db_slow_queries' in prev and 'db_slow_queries' in raw and raw['db_slow_queries'] >= prev['db_slow_queries']:
            m['slow_queries'] = raw['db_slow_queries'] - prev['db_slow_queries']
        m['threads_running'], m['open_tables'] = db_raw.get('threads_running'), db_raw.get('open_tables')
        m['history_list_length'] = db_raw.get('innodb_history_list_length', db_raw.get('trx_rseg_history_len'))
        m['longest_query_seconds'], m['longest_transaction_seconds'] = db_raw.get('longest_query'), db_raw.get('longest_trx')
        m['sessions_idle'], m['sessions_idle_in_transaction'] = db_raw.get('sessions_idle'), db_raw.get('idle_in_trx')
        m['sessions_waiting_lock'], m['idle_in_transaction_seconds'] = db_raw.get('trx_lock_wait'), db_raw.get('idle_in_trx_age')
        m['wal_bytes_per_sec'], m['log_waits'] = _rate(raw, prev, 'db_innodb_os_log_written', seconds), _delta(raw, prev, 'db_innodb_log_waits')
        m['dirty_pages_percent'] = _pct(db_raw.get('innodb_buffer_pool_pages_dirty', 0), db_raw.get('innodb_buffer_pool_pages_total'))
        for metric, key in (('failed_connections', 'aborted_connects'), ('aborted_clients', 'aborted_clients'), ('connections_opened', 'connections'),
                            ('row_lock_waits', 'innodb_row_lock_waits'), ('row_lock_time_ms', 'innodb_row_lock_time'),
                            ('tmp_disk_tables', 'created_tmp_disk_tables'), ('tmp_tables', 'created_tmp_tables'),
                            ('table_lock_waits', 'table_locks_waited'), ('deadlocks', 'innodb_deadlocks')):
            m[metric] = _delta(raw, prev, 'db_' + key)
        for metric, key in (('selects_per_sec', 'com_select'), ('inserts_per_sec', 'com_insert'), ('updates_per_sec', 'com_update'),
                            ('deletes_per_sec', 'com_delete'), ('db_bytes_in', 'bytes_received'), ('db_bytes_out', 'bytes_sent'),
                            ('innodb_data_read_bps', 'innodb_data_read'), ('innodb_data_written_bps', 'innodb_data_written')):
            m[metric] = _rate(raw, prev, 'db_' + key, seconds)
        m['commits_per_sec'], m['rollbacks_per_sec'] = _rate(raw, prev, 'db_com_commit', seconds), _rate(raw, prev, 'db_com_rollback', seconds)
        reqs, reads = _delta(raw, prev, 'db_innodb_buffer_pool_read_requests'), _delta(raw, prev, 'db_innodb_buffer_pool_reads')
        if reqs and reads is not None and reqs > 0:
            m['cache_hit_percent'] = round(max(0.0, 100.0 * (1 - reads / reqs)), 2)
    return m, raw


def needs_password(server, ctx):
    """True when database statistics cannot be read because switching account needs a password nobody has given."""
    return server['connection'] in ('ssh', 'ssh_password') and ctx.method == 'su' and not ctx.service_password()


def _other_cluster(t, ctx):
    """With a data folder saved for the entry: None when the database answering on its port is that cluster,
    otherwise why not (see ops.other_cluster)."""
    if not (ctx.settings.get('data_dir') or '').strip():
        return None
    sql = ("SELECT current_setting('data_directory'), current_setting('server_version')" if ctx.profile['family'] == 'postgresql'
           else 'SELECT @@datadir, @@version')
    try:
        row = (ops._rows(t, ctx, sql, timeout=15) or [['', '']])[0]
    except (ops.OpError, TransportError, IndexError):
        return None
    return ops.other_cluster(t, ctx, row[0], row[1] if len(row) > 1 else '')


def collect(t, ctx, state):
    """One collection over an open transport. -> (metrics, note). `state` carries what is remembered between
    collections of the same server (previous counters, where the client program and data folder are)."""
    # Find where things are once, then again every so often while something is still unknown
    # (for example the data folder, until the database can be asked).
    blocked = needs_password(ctx.server, ctx)
    state['rounds'] = state.get('rounds', 0) + 1
    found = state.get('detected')
    told = tuple(ctx.settings.get(k) or '' for k in ('port', 'data_dir', 'service_name', 'client_path', 'config_file', 'service_account'))
    if (found is None or state.get('told') != told or found.get('ambiguous') or not found.get('running') or state.get('was_blocked') != blocked
            or (state['rounds'] % 10 == 1 and not all(found.get(k) for k in ('data_dir', 'client_path')))):
        state['told'] = told
        try:
            found = state['detected'] = ops.detect(t, ctx, can_query=not blocked)
        except TransportError:
            found = state.setdefault('detected', {})
        if found.get('client_path'):
            state['client'] = found['client_path']
    state['was_blocked'] = blocked
    r = t.run('sh -s', stdin=_OS_SCRIPT.replace('{dir}', quote(found.get('data_dir') or '/')).encode(), timeout=30)
    os_raw = parse_pairs(r.out)
    if 'now' not in os_raw:
        raise TransportError(r.text.strip() or 'The server did not return any system counters.')
    os_raw['now'] = time.time()          # the portal's clock, so a wrong clock on a server cannot bend the charts

    db_raw, note = None, None
    family = ctx.profile['family']
    if found.get('ambiguous'):
        ports = ', '.join(i['port'] or '?' for i in found.get('instances') or [])
        note = f'Several database instances run on this server (ports {ports}). Choose which one this entry is.'
    elif needs_password(ctx.server, ctx):
        note = f'The Linux password of the "{ctx.service_user}" account has not been entered.'
    else:
        try:
            if 'client' not in state:
                state['client'] = ops.find_client(t, ctx)
            database = ctx.settings.get('default_database') or ctx.profile['client']['default_database']
            if family == 'postgresql':
                cmd = ops._db_command(ctx, state['client'], pg_sql(state.get('pg_num')), database, readonly_seconds=20).replace(' --csv ', ' --csv -t ')
            else:
                cmd = ops._db_command(ctx, state['client'], _MYSQL_SQL, database, readonly_seconds=20).replace(' --batch ', ' --batch --skip-column-names ')
            q = ctx.run_db(t, cmd, timeout=40)
            if q.rc != 0 and family == 'postgresql' and state.pop('pg_num', None):
                # the version may have changed since the last sample (a major upgrade, another cluster on the port):
                # ask again with what every version has; the answer brings the new version for the next sample
                cmd = ops._db_command(ctx, state['client'], pg_sql(None), database, readonly_seconds=20).replace(' --csv ', ' --csv -t ')
                q = ctx.run_db(t, cmd, timeout=40)
            other = _other_cluster(t, ctx) if q.rc == 0 else None
            if other:
                db_raw, note = {}, other          # another cluster holds this entry's port: this entry's database is not running
            elif q.rc == 0:
                db_raw = parse_db(q.out, family)
                if db_raw.get('server_version_num'):
                    state['pg_num'] = int(db_raw['server_version_num'])
            else:
                lines = [x.strip() for x in q.text.strip().splitlines() if x.strip()]
                real = [x for x in lines if not re.search(r'could not change (directory|to directory)', x, re.I)] or lines
                db_raw, note = {}, ' '.join(real[-3:])[:500] or 'The database did not answer.'
        except (ops.OpError, TransportError) as exc:
            state.pop('client', None)
            db_raw, note = {}, exc.text[:300]
    values, raw = derive(os_raw, db_raw, state.get('prev'), family)
    state['prev'] = raw
    return values, note
