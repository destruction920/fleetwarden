"""
"Diagnose and solve problems" of one server: one run checks the common problems and lists each finding with what it
means, what to do, and the page that fixes it. What the portal already knows (health, conflict, alerts, failed
operations, backups, metrics) is read from its own records; the rest from one short read-only visit to the server.
"""
import time

from . import alerts, audit_log, backups, metrics_collector, metrics_store, ops, queryinsight, troubleshoot
from .transport import TransportError

ORDER = {'bad': 0, 'warn': 1, 'info': 2, 'ok': 3}


def _f(out, status, area, title, detail, fix=None, link=None):
    out.append({'status': status, 'area': area, 'title': title, 'detail': detail, 'fix': fix, 'link': link})


def from_records(server, out):
    """What the portal knows without connecting."""
    name = server['name']
    h = server.get('health') or {}
    st = server.get('status')
    if st == 'unreachable':
        _f(out, 'bad', 'Availability', 'The server cannot be reached', h.get('detail') or 'The last check could not connect.', 'Run the connection test below.')
    elif st == 'db_down':
        _f(out, 'bad', 'Availability', 'The database is not answering', h.get('detail') or 'Signing in worked; the database did not answer.', 'Start it, or read why it stopped in Logs.', 'logs')
    elif st == 'stopped':
        _f(out, 'info', 'Availability', 'The database was stopped from the portal', 'It stays stopped until someone starts it.', 'Start it with "Start database".')
    elif st == 'ready':
        _f(out, 'ok', 'Availability', 'Server reachable, database answering', 'The last check passed.')
    if server.get('conflict'):
        _f(out, 'bad', 'Configuration', 'Conflict', server['conflict'], 'Resolve it on Overview.', 'overview')
    if server.get('pending'):
        names = ', '.join((server['pending'].get('restart') or [])[:6]) if isinstance(server['pending'], dict) else ''
        _f(out, 'warn', 'Configuration', 'Saved settings wait for a restart', f'{names or "Some settings"} take effect only after the database restarts.', 'Restart the database when convenient.', 'parameters')
    firing = alerts.listing({name}, 'fired', 50)
    if firing:
        worst = min(a['severity'] for a in firing)
        _f(out, 'bad' if worst <= 1 else 'warn', 'Alerts', f'{len(firing)} alert{"s" if len(firing) > 1 else ""} firing',
           '; '.join(f'{a["rule_name"]} ({a["condition"]})' for a in firing[:5]), 'See what fired and acknowledge it.', 'alerts')
    else:
        _f(out, 'ok', 'Alerts', 'No alert is firing', 'Every alert rule for this server is quiet.')
    day = time.time() - 86400
    failed = [e for e in audit_log.query_entries(host=name, limit=200)['entries'] if e.get('ts', 0) >= day and e.get('status') == 'failed'
              and e.get('type') not in ('upgrade_validated', 'connection_test')]
    if failed:
        _f(out, 'warn', 'Operations', f'{len(failed)} operation{"s" if len(failed) > 1 else ""} failed in the last 24 hours',
           '; '.join(f'{e.get("type", "").replace("_", " ")}: {(e.get("error") or "")[:120]}' for e in failed[:4]), 'Read the details in the activity log.', 'activity')
    found = (server.get('detected') or {})
    if found.get('client_path') and server['settings'].get('client_path') and server.get('version') \
            and str(server['version']).split('.')[0] not in server['settings']['client_path'] and any(x in server['settings']['client_path'] for x in ('pgsql-', 'postgresql/')):
        _f(out, 'warn', 'Configuration', 'The command-line client is from another version',
           f'Saved: {server["settings"]["client_path"]}; the database is {server["version"]}. Backups need the client of the same version.',
           'Clear "Command-line client" in Properties: the right one is found.', 'properties')
    # backups (kept on this machine)
    try:
        done = [b for b in backups.list_backups(name) if b.get('status') == 'success']
    except OSError:
        done = []
    if not backups.folder():
        _f(out, 'info', 'Backups', 'No backup folder is chosen', 'Backups cannot be taken until the backup folder is set.', 'Choose it on Backups.', 'backups')
    elif not done:
        _f(out, 'warn', 'Backups', 'No backup of this server yet', 'There is nothing to restore from if data is lost.', 'Take a backup.', 'backups')
    else:
        newest = max(float(b.get('finished') or b.get('started') or 0) for b in done)
        age_days = (time.time() - newest) / 86400
        _f(out, 'warn' if age_days > 7 else 'ok', 'Backups', f'Newest backup: {age_days:.1f} days old', f'{len(done)} successful backups are kept.',
           'Take a backup.' if age_days > 7 else None, 'backups')
    # metrics the collector keeps
    eff = metrics_collector.for_server(name)
    if not eff['recording']:
        _f(out, 'info', 'Monitoring', 'Metrics are not recorded', 'Charts, troubleshooting guides and alert time windows have no history.',
           'Turn recording on in Monitoring settings.', 'monitoring')
    latest = metrics_store.latest(name, max_age=900)
    val = lambda k: (latest.get(k) or [None, None])[1]  # noqa: E731
    checks = [('storage_percent', 'Storage', 'Disk almost full', 85, 95, '%', 'Free space, or add disk.', 'troubleshoot'),
              ('connections_percent', 'Connections', 'Near the connection limit', 80, 95, '%', 'Find who connects in the guides (User connections).', 'troubleshoot'),
              ('memory_percent', 'Memory', 'High memory use', 90, 97, '%', 'See the Memory guide.', 'troubleshoot'),
              ('cpu_percent', 'CPU', 'High CPU', 85, 97, '%', 'See the High CPU guide.', 'troubleshoot'),
              ('replication_lag_seconds', 'Replication', 'Standby is behind', 300, 3600, ' s', 'Check the standby and the network.', 'troubleshoot'),
              ('xid_wraparound_percent', 'Maintenance', 'Transaction IDs are getting old', 50, 80, '%', 'See Autovacuum blockers.', 'troubleshoot'),
              ('history_list_length', 'Maintenance', 'InnoDB purge is behind', 1_000_000, 5_000_000, '', 'See Purge lag: end long transactions.', 'troubleshoot')]
    for key, area, title, warn, bad, unit, fix, link in checks:
        v = val(key)
        if v is None:
            continue
        if v >= bad or v >= warn:
            _f(out, 'bad' if v >= bad else 'warn', area, title, f'Now {v:g}{unit} (warning at {warn:g}{unit}).', fix, link)
    if val('storage_percent') is not None and val('storage_percent') < 85:
        _f(out, 'ok', 'Storage', f'Disk {val("storage_percent"):.0f}% used', 'Enough free space.')
    snap = None
    try:
        from . import snapshots
        snap = (snapshots.get(name, 'upgrades') or {}).get('data') or {}
    except Exception:  # noqa: BLE001
        snap = {}
    if snap.get('minor'):
        _f(out, 'info', 'Updates', f'A newer build is offered: {snap["minor"]["to"]}', 'Updates of the same version fix bugs and security issues.', 'Validate and update.', 'upgrade')


def live(t, ctx, server, out):
    """One short read-only visit: the connection steps, then what only the database can tell."""
    stages = list(ops.connection_stages(t, ctx))
    labels = {'reach': 'Reach the server', 'privilege': 'Switch to the database account', 'client': 'Find the command-line client', 'service': 'Find how the database is run'}
    bad = [s for s in stages if not s[1]]
    if bad:
        st, _, detail = bad[0]
        _f(out, 'bad', 'Connection', f'Connection test: "{labels.get(st, st)}" failed', detail, 'Correct it in Properties (Connection / Permissions / Database).', 'properties')
        return
    _f(out, 'ok', 'Connection', 'Connection test passed', 'Reach, account switch, client and service: all found.')
    if server.get('status') not in ('ready',) or server.get('conflict'):
        return
    pg = ctx.profile['family'] == 'postgresql'
    try:
        longtx = [x for x in troubleshoot.long_transactions(t, ctx) if (x.get('seconds') or 0) >= 3600]
        if longtx:
            _f(out, 'warn', 'Sessions', f'{len(longtx)} transaction{"s" if len(longtx) > 1 else ""} open for more than an hour',
               f'The oldest: {longtx[0].get("seconds", 0) / 3600:.1f} h by {longtx[0].get("user") or "?"}. They hold locks' + (' and stop vacuum.' if pg else ' and stop purge.'),
               'See Long running transactions in the guides.', 'troubleshoot')
        blocked = troubleshoot.blocking(t, ctx)
        if blocked:
            _f(out, 'warn', 'Locks', f'{len(blocked)} session{"s" if len(blocked) > 1 else ""} waiting for a lock right now',
               f'Session {blocked[0]["waiting_id"]} waits for {blocked[0]["blocking_id"]}.', 'See Locking and blocking.', 'troubleshoot')
        else:
            _f(out, 'ok', 'Locks', 'No session is waiting for a lock', 'Nothing is blocked right now.')
        if pg:
            vb = troubleshoot.vacuum_blockers(t, ctx)
            if vb['prepared']:
                _f(out, 'warn', 'Maintenance', f'{len(vb["prepared"])} prepared transaction(s) never finished',
                   'They hold locks and stop vacuum until COMMIT PREPARED or ROLLBACK PREPARED.', 'See Autovacuum blockers.', 'troubleshoot')
            stale = [s for s in vb['slots'] if not s['active']]
            if stale:
                _f(out, 'warn', 'Replication', f'{len(stale)} replication slot(s) nobody reads', ', '.join(s['slot'] for s in stale[:5]) +
                   ': they keep transaction log on disk until it fills.', 'Drop the slot if its standby is gone.', 'troubleshoot')
        st = queryinsight.status(t, ctx)
        if not st['available']:
            _f(out, 'info', 'Monitoring', 'Query statistics are off', 'Top statements and query performance cannot be shown.', 'Turn them on in Query performance.', 'queries')
    except (ops.OpError, TransportError) as exc:
        _f(out, 'warn', 'Database', 'Some checks could not read the database', getattr(exc, 'text', str(exc))[:300])


def run(server, open_transport):
    out = []
    from_records(server, out)
    if server.get('enabled'):
        try:
            with open_transport() as t:
                live(t, ops.Context(server), server, out)
        except (ops.OpError, TransportError) as exc:
            _f(out, 'bad', 'Connection', 'The server could not be reached', getattr(exc, 'text', str(exc))[:300], 'Correct it in Properties.', 'properties')
    out.sort(key=lambda x: ORDER[x['status']])
    return {'findings': out, 'at': time.time(), 'counts': {k: sum(1 for x in out if x['status'] == k) for k in ORDER}}
