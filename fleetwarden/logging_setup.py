"""
Centralized logging for the whole portal backend — every request, every
subprocess command this app runs (with exact command line, timing, exit
code), and every exception with a full traceback, all written to a
date-based rotating file plus the console. Call setup_logging() once, at
app startup.

Rotates at midnight (TimedRotatingFileHandler) rather than by size, so each
day gets its own file (portal.log.YYYY-MM-DD, with today's activity still
live in portal.log) — makes "what happened on a given day" a file lookup
instead of a grep through one ever-growing blob. How many days are kept is
a runtime setting (<data dir>/runtime/log_config.json), editable from the
Debug Log page rather than baked in — retention_days doubles as
backupCount on the handler AND drives an immediate purge of anything
already older than the new limit, rather than waiting for the next
midnight rotation to notice a lowered setting.
"""
import glob
import json
import logging
import os
import re
import time
from logging.handlers import TimedRotatingFileHandler

from . import config  # noqa: E402

DEFAULT_RETENTION_DAYS = 14
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 365

_configured = False
_file_handler = None
_DATED_NAME_RE = re.compile(r'^portal\.log\.(\d{4}-\d{2}-\d{2})$')


def _runtime_dir():
    d = config.runtime_dir()
    os.makedirs(d, exist_ok=True)
    return d


def _config_path():
    return os.path.join(_runtime_dir(), 'log_config.json')


def get_retention_days():
    path = _config_path()
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                days = int(json.load(f).get('retention_days', DEFAULT_RETENTION_DAYS))
            return max(MIN_RETENTION_DAYS, min(days, MAX_RETENTION_DAYS))
        except (OSError, ValueError, TypeError):
            logging.getLogger('fleetwarden').warning('Could not read log_config.json, using default', exc_info=True)
    return DEFAULT_RETENTION_DAYS


def set_retention_days(days):
    days = max(MIN_RETENTION_DAYS, min(int(days), MAX_RETENTION_DAYS))
    with open(_config_path(), 'w', encoding='utf-8') as f:
        json.dump({'retention_days': days}, f)
    if _file_handler is not None:
        _file_handler.backupCount = days
    _purge_old_logs(days)
    logging.getLogger('fleetwarden').info('Debug log retention set to %d day(s)', days)
    return days


def _purge_old_logs(days):
    # TimedRotatingFileHandler only prunes old files at the moment it
    # actually rotates (midnight) — if the user just *lowered* retention,
    # nothing removes the now-stale files until the next rollover. Do it
    # immediately instead, purely by file age, so the setting takes visible
    # effect right away.
    cutoff = time.time() - days * 86400
    for path in glob.glob(os.path.join(_runtime_dir(), 'portal.log.*')):
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            logging.getLogger('fleetwarden').warning('Could not remove old log file %s', path, exc_info=True)


def setup_logging():
    global _configured, _file_handler
    if _configured:
        return log_path()

    path = os.path.join(_runtime_dir(), 'portal.log')
    retention_days = get_retention_days()

    fmt = logging.Formatter(
        '%(asctime)s %(levelname)-8s %(name)s:%(lineno)d %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    file_handler = TimedRotatingFileHandler(
        path, when='midnight', backupCount=retention_days, encoding='utf-8',
    )
    file_handler.suffix = '%Y-%m-%d'
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.DEBUG)
    _file_handler = file_handler

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    console_handler.setLevel(logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    # Werkzeug's own request-line logger is noisy but useful — let it through
    # to the same handlers instead of duplicating that with our own hooks.
    logging.getLogger('werkzeug').setLevel(logging.INFO)

    _configured = True
    logging.getLogger('fleetwarden').info('Logging initialized -> %s (retention=%dd)', path, retention_days)
    return path


def log_path():
    return os.path.join('.runtime', 'portal.log')


def list_log_files():
    """Every log file currently on disk, newest first — today's live file
    (labeled 'today') plus each rotated portal.log.YYYY-MM-DD file."""
    log_dir = _runtime_dir()
    files = []
    today_path = os.path.join(log_dir, 'portal.log')
    if os.path.exists(today_path):
        files.append({
            'file': 'portal.log', 'label': 'today', 'size_bytes': os.path.getsize(today_path),
            'modified_at': os.path.getmtime(today_path),
        })
    for path in glob.glob(os.path.join(log_dir, 'portal.log.*')):
        name = os.path.basename(path)
        m = _DATED_NAME_RE.match(name)
        if not m:
            continue
        files.append({
            'file': name, 'label': m.group(1), 'size_bytes': os.path.getsize(path),
            'modified_at': os.path.getmtime(path),
        })
    files.sort(key=lambda f: f['modified_at'], reverse=True)
    return files


def resolve_log_file(requested_name):
    """Maps a name from list_log_files() back to a safe, real path — never
    trusts the request enough to just os.path.join it blind, since this
    value comes straight from a query string."""
    log_dir = _runtime_dir()
    name = requested_name or 'portal.log'
    if name != 'portal.log' and not _DATED_NAME_RE.match(name):
        return None
    path = os.path.join(log_dir, name)
    if not os.path.isfile(path):
        return None
    return path
