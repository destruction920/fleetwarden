"""
The background collector: every interval it visits each server that is included in fleet operations and
checks it (can it be reached, does the database answer). When metrics recording is on, the same visit also
stores one sample (metrics.py) on the portal's own disk (metrics_store.py). Health checks and metrics
recording are separate settings: health checks can run with recording off.

It only ever reads. A server that cannot be reached is recorded as "not reachable" and tried again
on the next round; one slow or broken server never holds up the others.
"""
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, diagnosis, metrics, metrics_store, ops, transport
from .host_health import record_check

logger = logging.getLogger(__name__)

_state = {}            # server name -> what metrics.collect remembers between rounds
_status = {}           # server name -> {'at', 'ok', 'error', 'note', 'seconds'}
_lock = threading.Lock()
_thread = None
_stop = threading.Event()


def settings():
    s = config.get_settings()
    return {'enabled': s.get('metrics_collection', 'on') == 'on',
            'health': s.get('health_checks', 'on') == 'on',
            'interval': int(s.get('metrics_interval_seconds', '60')),
            'retention_days': int(s.get('metrics_retention_days', '30'))}


# ---- per server (Monitoring settings of a server): overrides of the fleet's recording and retention
def _overrides_path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'monitoring_settings.json')


def overrides():
    """{server: {'recording': 'on'|'off', 'retention_days': N}} - only what a server sets differently."""
    try:
        import json
        with open(_overrides_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_overrides(name, recording=None, retention_days=None, load_sampling=None):
    """recording / load_sampling: 'on' | 'off' | None (the default); retention_days: 1-730 or None (the default)."""
    import json
    with _lock:
        data = overrides()
        keep = {k: v for k, v in (data.get(name) or {}).items() if k not in ('recording', 'retention_days', 'load_sampling')}   # e.g. log_days
        entry = {**keep, **{k: v for k, v in (('recording', recording), ('retention_days', retention_days), ('load_sampling', load_sampling))
                            if v is not None}}
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        tmp = _overrides_path() + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, _overrides_path())
    return entry


def set_log_days(name, days):
    """How many days of log files the Server logs page lists for this server (None: the default, 3)."""
    import json
    with _lock:
        data = overrides()
        entry = {k: v for k, v in (data.get(name) or {}).items() if k != 'log_days'}
        if days:
            entry['log_days'] = int(days)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        with open(_overrides_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1)


def log_days(name):
    return int((overrides().get(name) or {}).get('log_days') or 3)


def forget_overrides(name, new_name=None):
    data = overrides()
    if name in data:
        entry = data.pop(name)
        if new_name:
            data[new_name] = entry
        import json
        with _lock:
            with open(_overrides_path(), 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=1)


def for_server(name):
    """What applies to one server: {'recording': bool, 'retention_days': int, 'recording_source', 'retention_source'}."""
    fleet, own = settings(), overrides().get(name) or {}
    rec = own.get('recording')
    return {'recording': (rec == 'on') if rec in ('on', 'off') else fleet['enabled'], 'recording_source': 'server' if rec in ('on', 'off') else 'fleet',
            'retention_days': int(own.get('retention_days') or fleet['retention_days']),
            'retention_source': 'server' if own.get('retention_days') else 'fleet'}


def status(name):
    with _lock:
        return dict(_status.get(name) or {})


def forget(name):
    with _lock:
        _state.pop(name, None)
        _status.pop(name, None)


def _explain(server, text, categories=None):
    """The plain-language diagnosis of a failure, or None when the portal has no specific advice."""
    s = {**server['inherited'], **server['settings']}
    context = {'address': server['address'] or server['name'], 'port': s.get('ssh_port'), 'user': s.get('ssh_user'), 'jump': s.get('ssh_jump')}
    return diagnosis.diagnose(text or '', server['connection'], context, categories)


def _preload(server):
    """Refreshes the kept views of a server (databases, parameters, ...) when they are older than PRELOAD_SECONDS."""
    from . import api_v1, snapshots
    name = server['name']
    if not background_allowed() or time.time() - snapshots.oldest(name) < snapshots.PRELOAD_SECONDS:
        return
    ctx = ops.Context(server)
    blocked = metrics.needs_password(server, ctx)
    for kind, fetch in api_v1._view_fetchers(server).items():
        if blocked:
            continue
        snapshots.refresh_in_background(name, kind, lambda f=fetch: _with_server(server, f))


def _with_server(server, fn):
    with transport.open_for_server(server, connect_timeout=10) as t:
        return fn(t, ops.Context(server))


def _alerts(server, values):
    """The alert rules for this server, checked against the sample just taken (never stops the collector)."""
    try:
        from . import alerts
        alerts.evaluate(server['name'], server['engine'].get('family') or '', values, engine=server['engine'].get('id'))
    except Exception:  # noqa: BLE001
        logger.exception('Alerts: checking %s failed', server['name'])


def _backup_bytes(name, state):
    """What this server's backups take in the portal's backup folder (on this machine; measured every 10 minutes)."""
    if time.time() - state.get('backup_bytes_at', 0) < 600:
        return state.get('backup_bytes')
    from . import backups
    total = None
    base = backups.folder()
    here = os.path.join(base, re.sub(r'[^A-Za-z0-9._-]', '_', name)) if base else ''      # as backups.py names it
    if here and os.path.isdir(here):
        total = 0
        for root, _, files in os.walk(here):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    state['backup_bytes'], state['backup_bytes_at'] = total, time.time()
    return total


def collect_server(server, record=None):
    """Checks `server` now and (record, default: the metrics setting) stores the sample. Returns its status entry."""
    name = server['name']
    if record is None:
        record = for_server(name)['recording']          # the server's own setting, else the fleet's
    started = time.time()
    with _lock:
        state = _state.setdefault(name, {})
    entry = {'at': started, 'ok': False, 'error': None, 'note': None}
    try:
        with transport.open_for_server(server, connect_timeout=8) as t:
            values, entry['note'] = metrics.collect(t, ops.Context(server), state)
        values['backup_storage'] = _backup_bytes(name, state)
        if record:
            metrics_store.write(name, started, values)
        entry['ok'] = True
        _preload(server)
        found = state.get('detected')
        if values.get('db_up') == 1:
            record_check(name, 'ready', 'up', detected=found)
        elif values.get('db_up') == 0:
            # the login worked, so only database, account-switch and server-tool explanations can apply
            # (record_check turns this into "stopped", without any error, when it was stopped from the portal)
            record_check(name, 'db_down', 'down', entry['note'], _explain(server, entry['note'], ('database', 'privilege', 'host', 'portal')), detected=found)
        elif (found or {}).get('ambiguous'):  # several instances: the page asks which one this entry is
            record_check(name, 'ready', 'unknown', entry['note'], detected=found, needs='instance')
        else:                                   # reachable, but the database could not be asked: a password is missing
            record_check(name, 'ready', 'unknown', entry['note'], detected=found, needs='service')
        _alerts(server, values)
    except (transport.TransportError, ops.OpError) as exc:
        entry['error'] = exc.text[:400]
        state.pop('prev', None)                 # a gap: the next sample must not be turned into a rate across it
        if record:
            metrics_store.write(name, started, {'server_up': 0})
        record_check(name, 'unreachable', 'unknown', entry['error'], _explain(server, exc.text))
        _alerts(server, {'server_up': 0})
    except Exception as exc:  # noqa: BLE001 - one server must never stop the collector
        logger.exception('Metrics: collecting %s crashed', name)
        entry['error'] = f'Unexpected error: {exc}'[:400]
    entry['seconds'] = round(time.time() - started, 2)
    with _lock:
        _status[name] = entry
    return entry


_soon = set()


def background_allowed():
    """Background checks can be switched off for the whole process (the test suite does)."""
    return os.environ.get('FLEETWARDEN_NO_BACKGROUND_CHECKS') != '1'


def check_soon(name, find):
    """Checks one server in the background now (after it is created or its connection changes), so its status
    never waits for the next round or for someone to open its page. `find(name)` returns the server."""
    with _lock:
        if name in _soon:
            return
        _soon.add(name)

    def run():
        try:
            server = find(name)
            if server and server['enabled'] and server['engine'].get('known'):
                collect_server(server)
        except Exception:  # noqa: BLE001 - a background check must never fail a request
            logger.exception('Metrics: first check of %s failed', name)
        finally:
            with _lock:
                _soon.discard(name)
    threading.Thread(target=run, name=f'check-{name}', daemon=True).start()


def checking(name):
    with _lock:
        return name in _soon


def collect_all(servers):
    targets = [s for s in servers if s['enabled'] and s['engine'].get('known')]
    if not targets:
        return 0
    with ThreadPoolExecutor(max_workers=min(8, len(targets)), thread_name_prefix='metrics') as pool:
        list(pool.map(collect_server, targets))
    return len(targets)


def _loop(list_servers):
    last_purge = 0
    while not _stop.is_set():
        cfg = settings()
        started = time.time()
        own = overrides()
        if cfg['enabled'] or cfg['health'] or any(v.get('recording') == 'on' for v in own.values()):
            try:
                n = collect_all(list_servers())
                logger.debug('Metrics: sampled %d server(s) in %.1fs', n, time.time() - started)
                if started - last_purge > 3600:
                    special = {n: int(v['retention_days']) for n, v in own.items() if v.get('retention_days')}
                    removed = metrics_store.purge(started - cfg['retention_days'] * 86400, exclude=tuple(special))
                    for n, days in special.items():                  # servers that keep theirs longer or shorter
                        removed += metrics_store.purge(started - days * 86400, server=n)
                    last_purge = started
                    if removed:
                        logger.info('Metrics: removed %d samples older than %d days', removed, cfg['retention_days'])
            except Exception:  # noqa: BLE001
                logger.exception('Metrics: collection round failed')
        _stop.wait(max(5, cfg['interval'] - (time.time() - started)))


def start(list_servers):
    """Starts the collector thread once. `list_servers` returns the servers as the API describes them."""
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(list_servers,), name='metrics-collector', daemon=True)
    _thread.start()
    logger.info('Metrics collector started (every %ss, kept %s days, stored in %s)',
                settings()['interval'], settings()['retention_days'], metrics_store.info()['path'])


def stop():
    _stop.set()
