"""
The last known health of each server, kept on disk so it survives a restart of the portal.

A health check answers two separate questions and records both:
  * can the portal reach the server (sign in and run a command)?
  * does the database on it answer a query?
together with the reason when the answer is no. The metrics collector refreshes this on every
sample, and "Check health" does it on demand.

status:   ready | stopped | db_down | unreachable
database: up | stopped | down | unknown   (unknown = the server is reachable but the database could not be asked,
                                 for example because switching account needs a password nobody has given)

"stopped" is a database that is not running because someone stopped it from the portal: that is not a fault, so it
is shown without any error. "db_down" is a database that should be running and does not answer. The portal
remembers the intended state (`intent`) from the last start/stop and forgets "stopped" as soon as the database is
seen running again (for example started outside the portal).
"""
import json
import logging
import os
import threading
import time

from . import config  # noqa: E402

logger = logging.getLogger(__name__)

_lock = threading.Lock()


def _path():
    runtime_dir = config.runtime_dir()
    os.makedirs(runtime_dir, exist_ok=True)
    return os.path.join(runtime_dir, 'host_health.json')


def _load():
    path = _path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        logger.warning('Could not read host_health.json, treating as empty', exc_info=True)
        return {}


def _save(data):
    path = _path()
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, path)


def get_health():
    with _lock:
        return _load()


def record_health(succeeded_hosts, fallback_hosts, failed_hosts):
    """succeeded_hosts/fallback_hosts/failed_hosts are exactly the lists
    fetch_all_parameters() returns — fallback_hosts is a subset of
    succeeded_hosts (the CSV did arrive, just from postgresql.conf, not a
    live query), so it's checked first."""
    unreachable = set(fallback_hosts) | set(failed_hosts)
    ready = [h for h in succeeded_hosts if h not in unreachable]
    if not ready and not unreachable:
        return
    with _lock:
        data = _load()
        now = time.time()
        for host in ready:                   # reachable: a known database state (stopped, down) still holds
            old = data.get(host) or {}
            data[host] = {**old, 'status': old['status'] if old.get('status') in ('stopped', 'db_down') else 'ready', 'checked_at': now}
        for host in unreachable:
            old = data.get(host) or {}
            data[host] = {**old, 'status': 'unreachable', 'checked_at': now}
        _save(data)
    logger.info('Recorded host health: ready=%s unreachable=%s', ready, sorted(unreachable))


def record_check(host, status, database, detail=None, diagnosis=None, detected=None, needs=None):
    """Stores the result of a full check (server and database) of one server. `detected` is what the portal
    found on the server (kept from the last check when this one could not look); `needs` names a password
    that is missing ('service'), so the page can ask for it once."""
    with _lock:
        data = _load()
        previous = (data.get(host) or {}).get('detected') or {}
        intent = (data.get(host) or {}).get('intent')
        if database == 'up' and intent and intent.get('state') == 'stopped':
            intent = None                                   # running again (started outside the portal): no longer "stopped"
        if status == 'db_down' and intent and intent.get('state') == 'stopped':
            status, database, detail, diagnosis = 'stopped', 'stopped', None, None   # stopped on purpose: not a fault
        data[host] = {'status': status, 'database': database, 'detail': detail, 'diagnosis': diagnosis, 'needs': needs, 'intent': intent,
                      'detected': {**previous, **{k: v for k, v in (detected or {}).items() if v},
                                   'ambiguous': bool((detected or {}).get('ambiguous')), 'instances': (detected or {}).get('instances') or []},
                      'checked_at': time.time()}
        _save(data)


def set_intent(host, state, user=None):
    """Remembers that the database was started ('running') or stopped ('stopped') from the portal, and by whom."""
    with _lock:
        data = _load()
        entry = data.setdefault(host, {})
        entry['intent'] = {'state': state, 'by': user, 'at': time.time()} if state == 'stopped' else None
        _save(data)


def forget(host):
    with _lock:
        data = _load()
        if data.pop(host, None) is not None:
            _save(data)
