"""
Alerts, as Grafana and the cloud portals do them: a rule watches one metric of one server, of a server group or of
every server, combines its samples over a window (average, minimum, maximum or sum) and compares the result with a
threshold. When the condition holds it is PENDING; when it has held for the rule's pending period the alert FIRES;
when it no longer holds the alert is RESOLVED. Everything is kept (history).

Where a fired or resolved alert is sent is decided by the notification policies and contact points (notify.py);
silences stop the sending, not the alert. An alert that keeps firing is sent again every repeat interval until
someone acknowledges it.

Rules: runtime/alert_rules.json. Alerts: runtime/alerts.db (SQLite). Evaluated after every sample the portal takes
(metrics_collector), so nothing runs on the servers for alerts.
"""
import json
import logging
import operator
import os
import sqlite3
import threading
import time
import uuid

from . import config, metrics, metrics_store, notify

logger = logging.getLogger(__name__)

SEVERITIES = {0: 'Critical', 1: 'Error', 2: 'Warning', 3: 'Informational', 4: 'Verbose'}
OPERATORS = {'>': operator.gt, '>=': operator.ge, '<': operator.lt, '<=': operator.le}
AGGREGATIONS = ('avg', 'min', 'max', 'sum')
WINDOWS = (1, 5, 10, 15, 30, 60, 360, 1440)          # minutes
PENDING = (0, 1, 2, 5, 10, 15, 30, 60)               # minutes the condition must hold before the alert fires

# Offered with one click; each only where the engine has the metric. Thresholds are the starting points of
# "PostgreSQL Performance Tuning - A DBA's Field Manual" (ch. 39 and 50): alert on symptoms and leading indicators,
# two levels where a warning gives time to act before the critical one.
_W, _C = 2, 0
RECOMMENDED = [
    {'name': 'Server not reachable', 'metric': 'server_up', 'aggregation': 'max', 'operator': '<', 'threshold': 1, 'window_minutes': 5, 'severity': _C},
    {'name': 'Database down', 'metric': 'db_up', 'aggregation': 'max', 'operator': '<', 'threshold': 1, 'window_minutes': 5, 'severity': _C},
    {'name': 'Storage 75% full', 'metric': 'storage_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 75, 'window_minutes': 5, 'severity': _W},
    {'name': 'Storage 85% full', 'metric': 'storage_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 85, 'window_minutes': 5, 'severity': _C},
    {'name': '70% of connections used', 'metric': 'connections_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 70, 'window_minutes': 5, 'severity': _W},
    {'name': '90% of connections used', 'metric': 'connections_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 90, 'window_minutes': 5, 'severity': _C},
    {'name': 'Transaction open 5 minutes', 'metric': 'longest_transaction_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 300, 'window_minutes': 5, 'severity': _W},
    {'name': 'Transaction open 30 minutes', 'metric': 'longest_transaction_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 1800, 'window_minutes': 5, 'severity': _C},
    {'name': 'Idle in transaction 1 minute', 'metric': 'idle_in_transaction_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 60, 'window_minutes': 1, 'severity': _W},
    {'name': 'Idle in transaction 5 minutes', 'metric': 'idle_in_transaction_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 300, 'window_minutes': 5, 'severity': _C},
    {'name': 'Sessions blocked by locks', 'metric': 'sessions_waiting_lock', 'aggregation': 'min', 'operator': '>', 'threshold': 0, 'window_minutes': 1, 'severity': _W},
    {'name': 'Sessions blocked 5 minutes', 'metric': 'sessions_waiting_lock', 'aggregation': 'min', 'operator': '>', 'threshold': 0, 'window_minutes': 5, 'severity': _C},
    {'name': 'Query running 5 minutes', 'metric': 'longest_query_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 300, 'window_minutes': 5, 'severity': _W},
    {'name': 'Query running 30 minutes', 'metric': 'longest_query_seconds', 'aggregation': 'min', 'operator': '>', 'threshold': 1800, 'window_minutes': 5, 'severity': _C},
    {'name': 'Replication lag over 1 minute', 'metric': 'replication_lag_seconds', 'aggregation': 'avg', 'operator': '>', 'threshold': 60, 'window_minutes': 5, 'severity': _W},
    {'name': 'Replication slot inactive', 'metric': 'inactive_slots', 'aggregation': 'min', 'operator': '>', 'threshold': 0, 'window_minutes': 10, 'severity': _W},
    {'name': 'Replication slot inactive 1 hour', 'metric': 'inactive_slots', 'aggregation': 'min', 'operator': '>', 'threshold': 0, 'window_minutes': 60, 'severity': _C},
    {'name': 'Transaction ID wraparound (1 billion)', 'metric': 'xid_wraparound_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 46.6, 'window_minutes': 15, 'severity': _W},
    {'name': 'Transaction ID wraparound (1.5 billion)', 'metric': 'xid_wraparound_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 69.8, 'window_minutes': 15, 'severity': _C},
    {'name': 'Data checksum failures', 'metric': 'checksum_failures', 'aggregation': 'max', 'operator': '>', 'threshold': 0, 'window_minutes': 5, 'severity': _C},
    {'name': 'Deadlocks (more than 1 an hour)', 'metric': 'deadlocks', 'aggregation': 'sum', 'operator': '>', 'threshold': 1, 'window_minutes': 60, 'severity': _W},
    {'name': 'Deadlocks (more than 10 an hour)', 'metric': 'deadlocks', 'aggregation': 'sum', 'operator': '>', 'threshold': 10, 'window_minutes': 60, 'severity': _C},
    {'name': 'Checkpoints forced early (10%)', 'metric': 'checkpoints_requested_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 10, 'window_minutes': 60, 'severity': _W},
    {'name': 'Checkpoints forced early (30%)', 'metric': 'checkpoints_requested_percent', 'aggregation': 'max', 'operator': '>', 'threshold': 30, 'window_minutes': 60, 'severity': _C},
    {'name': 'Purge falling behind', 'metric': 'history_list_length', 'aggregation': 'min', 'operator': '>', 'threshold': 1000000, 'window_minutes': 30, 'severity': _W},
    {'name': 'Log buffer too small', 'metric': 'log_waits', 'aggregation': 'sum', 'operator': '>', 'threshold': 0, 'window_minutes': 60, 'severity': 3},
    {'name': 'Failed connections', 'metric': 'failed_connections', 'aggregation': 'sum', 'operator': '>', 'threshold': 50, 'window_minutes': 15, 'severity': 3},
    {'name': 'High CPU', 'metric': 'cpu_percent', 'aggregation': 'avg', 'operator': '>', 'threshold': 90, 'window_minutes': 15, 'severity': 3},
    {'name': 'Swapping', 'metric': 'swap_percent', 'aggregation': 'min', 'operator': '>', 'threshold': 10, 'window_minutes': 15, 'severity': 3},
]

_lock = threading.Lock()


class RuleError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


# ------------------------------------------------------------------ rules
def _rules_path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'alert_rules.json')


def _load_rules():
    try:
        with open(_rules_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def rules():
    items = _load_rules()
    if any(r.get('webhook') for r in items):
        items = _move_webhooks()
    return items


def _move_webhooks():
    """Rules of earlier versions carried their own webhook: each becomes a contact point the rule sends to."""
    with _lock:
        items = _load_rules()
        by_url = {}
        for r in items:
            url = r.pop('webhook', '') or ''
            if not url:
                continue
            if url not in by_url:
                taken = {c['name'].lower() for c in notify.contacts()}
                name, n = f'Webhook of "{r["name"]}"'[:60], 2
                while name.lower() in taken:
                    name, n = f'Webhook {n} of "{r["name"]}"'[:60], n + 1
                by_url[url] = notify.save_contact({'name': name, 'type': 'webhook', 'settings': {'url': url}}, r.get('created_by') or 'portal')['id']
            r['contact'] = by_url[url]
        _save_rules(items)
    return items


def _save_rules(items):
    path = _rules_path()
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, path)


def group_members(group_id):
    from . import server_groups
    g = next((x for x in server_groups.listing() if x['id'] == group_id), None)
    return set(g['servers']) if g else set()


def applies(rule, server):
    scope = rule.get('server', '*')
    if scope == '*':
        return True
    if scope.startswith('group:'):
        return server in group_members(scope[6:])
    return scope == server


def check_rule(body, known_servers):
    """A rule as a person filled it in, checked. -> clean rule (without id)."""
    b = body or {}
    name = str(b.get('name') or '').strip()
    if not name or len(name) > 80:
        raise RuleError('Give the rule a name (up to 80 characters).', 'name')
    server = str(b.get('server') or '*').strip()
    if server.startswith('group:'):
        from . import server_groups
        if not any(g['id'] == server[6:] for g in server_groups.listing()):
            raise RuleError('That server group no longer exists.', 'server')
    elif server != '*' and server not in known_servers:
        raise RuleError(f'Unknown server: {server}.', 'server')
    metric = str(b.get('metric') or '')
    if metric not in metrics.BY_KEY:
        raise RuleError('Choose a metric.', 'metric')
    agg = b.get('aggregation') or 'avg'
    if agg not in AGGREGATIONS:
        raise RuleError('Combine the samples by average, minimum, maximum or sum.', 'aggregation')
    op = b.get('operator') or '>'
    if op not in OPERATORS:
        raise RuleError('The condition is >, >=, < or <=.', 'operator')
    try:
        threshold = float(b.get('threshold'))
    except (TypeError, ValueError):
        raise RuleError('Enter a number as the threshold.', 'threshold') from None
    try:
        window = int(b.get('window_minutes') or 5)
    except (TypeError, ValueError):
        raise RuleError('Choose the time window.', 'window_minutes') from None
    if window not in WINDOWS:
        raise RuleError('Choose the time window: ' + ', '.join(f'{w} min' for w in WINDOWS) + '.', 'window_minutes')
    try:
        pending_for = int(b.get('for_minutes') or 0)
    except (TypeError, ValueError):
        pending_for = -1
    if pending_for not in PENDING:
        raise RuleError('Choose how long the condition must hold: ' + ', '.join(f'{p} min' for p in PENDING) + '.', 'for_minutes')
    try:
        severity = int(b.get('severity', 2))
    except (TypeError, ValueError):
        severity = -1
    if severity not in SEVERITIES:
        raise RuleError('Severity is 0 (critical) to 4 (verbose).', 'severity')
    contact = str(b.get('contact') or '').strip()
    webhook = str(b.get('webhook') or '').strip()
    if webhook and not contact:                        # what earlier versions sent: a webhook of its own
        if not (webhook.startswith('https://') or webhook.startswith('http://')) or len(webhook) > 1000:
            raise RuleError('The webhook is an http(s) address.', 'webhook')
    if contact and not any(c['id'] == contact for c in notify.contacts()):
        raise RuleError('That contact point no longer exists.', 'contact')
    rule = {'name': name, 'server': server, 'metric': metric, 'aggregation': agg, 'operator': op, 'threshold': threshold,
            'window_minutes': window, 'for_minutes': pending_for, 'severity': severity, 'enabled': b.get('enabled', True) is not False,
            'contact': contact, 'summary': str(b.get('summary') or '').strip()[:300]}
    if webhook and not contact:
        rule['webhook'] = webhook
    return rule


def add_rule(rule, user):
    with _lock:
        items = _load_rules()
        rule = {**rule, 'id': uuid.uuid4().hex[:12], 'created_by': user, 'created_at': time.time()}
        items.append(rule)
        _save_rules(items)
    if rule.get('webhook'):
        rule = next(r for r in rules() if r['id'] == rule['id'])
    return rule


def update_rule(rule_id, rule):
    with _lock:
        items = _load_rules()
        found = None
        for i, r in enumerate(items):
            if r['id'] == rule_id:
                found = items[i] = {**r, **rule, 'id': rule_id}
                if not rule.get('webhook'):
                    found.pop('webhook', None)
                _save_rules(items)
                break
        if found is None:
            return None
    _clear_pending(rule_id)                     # a changed condition starts its pending period again
    if found.get('webhook'):
        return next(r for r in rules() if r['id'] == rule_id)
    return found


def delete_rule(rule_id):
    with _lock:
        items = _load_rules()
        kept = [r for r in items if r['id'] != rule_id]
        if len(kept) == len(items):
            return None
        _save_rules(kept)
    db = _db()
    try:
        db.execute("UPDATE alerts SET state = 'resolved', resolved_at = ?, note = 'the rule was deleted' WHERE rule_id = ? AND state = 'fired'",
                   (time.time(), rule_id))
        db.execute('DELETE FROM pending WHERE rule_id = ?', (rule_id,))
        db.commit()
    finally:
        db.close()
    return next(r for r in items if r['id'] == rule_id)


def _clear_pending(rule_id):
    db = _db()
    try:
        db.execute('DELETE FROM pending WHERE rule_id = ?', (rule_id,))
        db.commit()
    finally:
        db.close()


def forget_server(name):
    """A server removed from the portal: its open alerts end, its own rules go."""
    with _lock:
        items = _load_rules()
        kept = [r for r in items if r.get('server') != name]
        if len(kept) != len(items):
            _save_rules(kept)
    db = _db()
    try:
        db.execute("UPDATE alerts SET state = 'resolved', resolved_at = ?, note = 'the server was removed' WHERE server = ? AND state = 'fired'",
                   (time.time(), name))
        db.execute('DELETE FROM pending WHERE server = ?', (name,))
        db.commit()
    finally:
        db.close()


def rename_server(old, new):
    with _lock:
        items = _load_rules()
        if any(r.get('server') == old for r in items):
            _save_rules([{**r, 'server': new} if r.get('server') == old else r for r in items])
    db = _db()
    try:
        db.execute('UPDATE alerts SET server = ? WHERE server = ?', (new, old))
        db.execute('UPDATE pending SET server = ? WHERE server = ?', (new, old))
        db.commit()
    finally:
        db.close()


# ------------------------------------------------------------------ alerts
_ready = set()
_COLUMNS = {'notified_at': 'REAL', 'notified_to': 'TEXT', 'silenced_by': 'TEXT', 'repeats': 'INTEGER'}


def _db():
    path = os.path.join(config.runtime_dir(), 'alerts.db')
    os.makedirs(config.runtime_dir(), exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    if path not in _ready:
        with _schema_lock:                  # first use: requests and the collector may arrive together
            if path not in _ready:
                _migrate(db)
                _ready.add(path)
    db.row_factory = sqlite3.Row
    return db


_schema_lock = threading.Lock()


def _migrate(db):
    db.execute('CREATE TABLE IF NOT EXISTS alerts (id TEXT PRIMARY KEY, rule_id TEXT, rule_name TEXT, server TEXT, metric TEXT, '
               'severity INTEGER, condition TEXT, value REAL, state TEXT, fired_at REAL, resolved_at REAL, resolved_value REAL, '
               'acknowledged_by TEXT, acknowledged_at REAL, note TEXT, notify_error TEXT)')
    have = {r[1] for r in db.execute('PRAGMA table_info(alerts)')}
    for col, kind in _COLUMNS.items():
        if col not in have:
            try:
                db.execute(f'ALTER TABLE alerts ADD COLUMN {col} {kind}')
            except sqlite3.OperationalError as e:      # another process added it meanwhile
                if 'duplicate column' not in str(e):
                    raise
    db.execute('CREATE INDEX IF NOT EXISTS alerts_open ON alerts (state, server)')
    db.execute('CREATE TABLE IF NOT EXISTS pending (rule_id TEXT, server TEXT, since REAL, value REAL, PRIMARY KEY (rule_id, server))')
    db.commit()


def _condition(rule):
    unit = metrics.BY_KEY.get(rule['metric'], {}).get('label', rule['metric'])
    agg = {'avg': 'average', 'min': 'minimum', 'max': 'maximum', 'sum': 'sum'}[rule['aggregation']]
    text = f'{agg} {unit} {rule["operator"]} {rule["threshold"]:g} over {rule["window_minutes"]} min'
    if rule.get('for_minutes'):
        text += f', for {rule["for_minutes"]} min'
    return text


def _info(server, engine=None):
    from . import server_groups
    return {'groups': [g['id'] for g in server_groups.listing() if server in g['servers']], 'engine': engine}


def evaluate(server, family, current, now=None, engine=None):
    """After a sample of `server`: every enabled rule for it is checked. `current` is the sample just taken (it counts
    when nothing is recorded). Fires and resolves alerts; returns what changed [(state, alert)]."""
    now = now or time.time()
    known = {m['key'] for m in metrics.catalog_for(family)}
    changed = []
    info = None
    for rule in rules():
        if not rule.get('enabled', True) or not applies(rule, server) or rule['metric'] not in known:
            continue
        value = metrics_store.aggregate(server, rule['metric'], now - rule['window_minutes'] * 60, now, rule['aggregation'])
        if value is None:
            value = current.get(rule['metric'])
        if value is None:
            continue                                       # no data: the alert keeps its state
        breached = OPERATORS[rule['operator']](value, rule['threshold'])
        event = None
        with _lock:                                        # one sample at a time decides about one rule
            db = _db()
            try:
                open_ = db.execute("SELECT * FROM alerts WHERE rule_id = ? AND server = ? AND state = 'fired'", (rule['id'], server)).fetchone()
                pend = db.execute('SELECT * FROM pending WHERE rule_id = ? AND server = ?', (rule['id'], server)).fetchone()
                if breached and not open_:
                    hold = (rule.get('for_minutes') or 0) * 60
                    if hold and not pend:
                        db.execute('INSERT OR REPLACE INTO pending (rule_id, server, since, value) VALUES (?, ?, ?, ?)', (rule['id'], server, now, value))
                    elif not hold or now - pend['since'] >= hold:
                        alert = {'id': uuid.uuid4().hex[:16], 'rule_id': rule['id'], 'rule_name': rule['name'], 'server': server, 'metric': rule['metric'],
                                 'severity': rule['severity'], 'condition': _condition(rule), 'value': value, 'state': 'fired', 'fired_at': now}
                        db.execute('INSERT INTO alerts (id, rule_id, rule_name, server, metric, severity, condition, value, state, fired_at) '
                                   'VALUES (:id, :rule_id, :rule_name, :server, :metric, :severity, :condition, :value, :state, :fired_at)', alert)
                        db.execute('DELETE FROM pending WHERE rule_id = ? AND server = ?', (rule['id'], server))
                        event = ('fired', alert)
                    else:
                        db.execute('UPDATE pending SET value = ? WHERE rule_id = ? AND server = ?', (value, rule['id'], server))
                elif not breached:
                    if pend:
                        db.execute('DELETE FROM pending WHERE rule_id = ? AND server = ?', (rule['id'], server))
                    if open_:
                        db.execute("UPDATE alerts SET state = 'resolved', resolved_at = ?, resolved_value = ? WHERE id = ?", (now, value, open_['id']))
                        event = ('resolved', {**dict(open_), 'state': 'resolved', 'resolved_at': now, 'resolved_value': value})
                elif not open_['acknowledged_by']:
                    db.execute('UPDATE alerts SET value = ? WHERE id = ?', (value, open_['id']))
                    event = ('still', {**dict(open_), 'value': value})
                db.commit()
            finally:
                db.close()
        if not event:
            continue
        if info is None:
            info = _info(server, engine)
        if event[0] == 'still':
            _maybe_repeat(event[1], rule, info, now)
            continue
        changed.append(event)
        logger.info('Alert %s on %s: %s', event[0], server, rule['name'])
        _send(event[0], event[1], rule, info)
    return changed


def _send(state, alert, rule, info):
    s = notify.silenced_by(alert)
    if s:
        _record(alert['id'], silenced_by=s['id'])
        return []
    to = notify.enqueue(state, alert, rule, info)
    if to:
        _record(alert['id'], notified_to=','.join(to))
    return to


def _maybe_repeat(alert, rule, info, now):
    """A firing, unacknowledged alert is sent again every repeat interval of its policies (0: never)."""
    hours = [p.get('repeat_hours') or 0 for _, p in notify.route(alert, rule, info)]
    hours = [x for x in hours if x > 0]
    if not hours:
        return
    last = alert.get('notified_at') or alert['fired_at']
    if now - last >= min(hours) * 3600:
        _record(alert['id'], notified_at=now, repeats=(alert.get('repeats') or 0) + 1)
        _send('fired', {**alert, 'repeat': True}, rule, info)


def _record(alert_id, **fields):
    db = _db()
    try:
        db.execute(f'UPDATE alerts SET {", ".join(f"{k} = ?" for k in fields)} WHERE id = ?', (*fields.values(), alert_id))
        db.commit()
    finally:
        db.close()


def _sent(alert_ids, contact_id, error):
    """The dispatcher sent (or failed to send) a message with these alerts."""
    db = _db()
    try:
        for aid in alert_ids:
            db.execute('UPDATE alerts SET notified_at = ?, notify_error = ? WHERE id = ?', (time.time(), error, aid))
        db.commit()
    finally:
        db.close()


notify.set_sent_callback(_sent)


def pending(servers=None):
    """Conditions that hold, but not yet for the rule's pending period."""
    db = _db()
    try:
        rows = [dict(r) for r in db.execute('SELECT * FROM pending')]
    finally:
        db.close()
    by_id = {r['id']: r for r in rules()}
    out = []
    for p in rows:
        rule = by_id.get(p['rule_id'])
        if not rule or (servers is not None and p['server'] not in servers):
            continue
        out.append({'id': f'pending-{p["rule_id"]}-{p["server"]}', 'rule_id': rule['id'], 'rule_name': rule['name'], 'server': p['server'],
                    'metric': rule['metric'], 'severity': rule['severity'], 'severity_label': SEVERITIES.get(rule['severity'], ''),
                    'condition': _condition(rule), 'value': p['value'], 'state': 'pending', 'fired_at': p['since'],
                    'fires_at': p['since'] + (rule.get('for_minutes') or 0) * 60, 'unit': metrics.BY_KEY.get(rule['metric'], {}).get('unit', '')})
    return sorted(out, key=lambda a: -a['fired_at'])


def listing(servers=None, state=None, limit=200, since=None):
    """Alerts, newest first. servers: the names the person may see (None = all)."""
    q, args = 'SELECT * FROM alerts WHERE 1=1', []
    if state in ('fired', 'resolved'):
        q += ' AND state = ?'
        args.append(state)
    if since:
        q += ' AND fired_at >= ?'
        args.append(since)
    q += ' ORDER BY fired_at DESC LIMIT ?'
    args.append(int(limit) * (4 if servers is not None else 1))
    db = _db()
    try:
        rows = [dict(r) for r in db.execute(q, args)]
    finally:
        db.close()
    if servers is not None:
        rows = [r for r in rows if r['server'] in servers]
    for r in rows:
        r['severity_label'] = SEVERITIES.get(r['severity'], '')
        r['unit'] = metrics.BY_KEY.get(r['metric'], {}).get('unit', '')
        if r['state'] == 'fired' and notify.silenced_by(r):
            r['silenced'] = True
    return rows[:int(limit)]


def acknowledge(alert_id, user):
    db = _db()
    try:
        row = db.execute('SELECT * FROM alerts WHERE id = ?', (alert_id,)).fetchone()
        if not row:
            return None
        db.execute('UPDATE alerts SET acknowledged_by = ?, acknowledged_at = ? WHERE id = ?', (user, time.time(), alert_id))
        db.commit()
        return dict(row)
    finally:
        db.close()
