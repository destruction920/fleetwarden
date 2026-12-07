"""
Append-only audit trail of user-triggered PostgreSQL operations — separate
from the general debug log (which is verbose, technical, and rotates/gets
purged automatically). Every successful reload/restart/start/stop and
every successfully-applied parameter change (with its old and new value,
per host) is kept indefinitely as one JSON object per line in
webui/.runtime/audit_log.jsonl. Meant to answer "when did X change, on
which host, and what was it before" for a human reviewing history — not
"why did this HTTP request take 80ms", which is what the debug log is for.
Only successful operations are recorded (an attempt that failed changed
nothing on the server, so there's nothing to audit).
"""
import getpass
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
    return os.path.join(runtime_dir, 'audit_log.jsonl')


def current_user():
    try:
        return getpass.getuser()
    except Exception:
        return 'unknown'


def append_entry(entry):
    entry = dict(entry)
    entry.setdefault('ts', time.time())
    entry.setdefault('user', current_user())
    line = json.dumps(entry, ensure_ascii=False)
    with _lock:
        with open(_path(), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    logger.info('Audit: %s', line)


def _read_all():
    path = _path()
    if not os.path.exists(path):
        return []
    entries = []
    with _lock:
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    logger.warning('Skipping malformed audit_log.jsonl line: %s', line[:200])
    return entries


def query_entries(host=None, entry_type=None, limit=200, offset=0, visible=None, since=None, until=None):
    """Entries newest first; since / until (epoch seconds) limit them to a time range."""
    entries = _read_all()
    entries.sort(key=lambda e: e.get('ts', 0), reverse=True)

    def matches(e):
        if since is not None and e.get('ts', 0) < since:
            return False
        if until is not None and e.get('ts', 0) > until:
            return False
        if entry_type and e.get('type') != entry_type:
            return False
        if host and host not in (e.get('hosts') or []):
            return False
        if visible is not None and not visible(e):
            return False
        return True

    filtered = [e for e in entries if matches(e)]
    total = len(filtered)
    page = filtered[offset:offset + limit]
    return {'entries': page, 'total': total}
