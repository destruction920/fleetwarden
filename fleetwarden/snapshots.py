"""
The last result of each read-only view of a server (databases, parameters, networking), kept on the
portal's own disk so a page opens at once with what is known, marked with its age.

Opening a view ALWAYS reads it from the server again: the kept result is only shown, clearly marked with its
time, for the seconds that read takes (or, if the read fails, with a warning that it may be out of date).
The metrics collector also refreshes all views every PRELOAD_SECONDS while automatic checks are on.
"""
import json
import logging
import os
import re
import threading
import time

from . import config

logger = logging.getLogger(__name__)

FRESH_SECONDS = 5 * 60
PRELOAD_SECONDS = 15 * 60
KINDS = ('databases', 'parameters', 'networking')

_lock = threading.Lock()
_busy = set()              # (server, kind) refreshing right now
_failed = {}               # (server, kind) -> {'at', 'error'} of the last refresh that failed


def _path(server):
    folder = os.path.join(config.runtime_dir(), 'snapshots')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, re.sub(r'[^A-Za-z0-9._-]', '_', server) + '.json')


def _read(server):
    try:
        with open(_path(server), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get(server, kind):
    """{'at', 'data'} or None."""
    with _lock:
        return _read(server).get(kind)


def put(server, kind, data):
    with _lock:
        all_ = _read(server)
        all_[kind] = {'at': time.time(), 'data': data}
        tmp = _path(server) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(all_, f)
        os.replace(tmp, _path(server))


def oldest(server):
    """When the least recently refreshed view was refreshed (0 when one is missing)."""
    with _lock:
        all_ = _read(server)
    return min((all_.get(k) or {}).get('at', 0) for k in KINDS)


def drop(server, kind):
    """Forgets one view, so the next open reads it from the server (after a change that alters it)."""
    with _lock:
        all_ = _read(server)
        if all_.pop(kind, None) is not None:
            tmp = _path(server) + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(all_, f)
            os.replace(tmp, _path(server))


def forget(server):
    with _lock:
        try:
            os.remove(_path(server))
        except OSError:
            pass


def rename(old, new):
    with _lock:
        try:
            os.replace(_path(old), _path(new))
        except OSError:
            pass


def failure(server, kind):
    with _lock:
        return _failed.get((server, kind))


def refreshing(server, kind):
    with _lock:
        return (server, kind) in _busy


def refresh_in_background(server, kind, fetch):
    """Runs fetch() in a thread and keeps its result; at most one refresh per view at a time."""
    key = (server, kind)
    with _lock:
        if key in _busy:
            return False
        _busy.add(key)

    def run():
        try:
            put(server, kind, fetch())
            with _lock:
                _failed.pop(key, None)
        except Exception as exc:  # noqa: BLE001 - a background refresh keeps the old view and says why
            text = str(getattr(exc, 'text', '') or exc)[:500]
            with _lock:
                _failed[key] = {'at': time.time(), 'error': text}
            logger.info('Snapshot %s/%s not refreshed: %s', server, kind, text)
        finally:
            with _lock:
                _busy.discard(key)
    try:
        threading.Thread(target=run, name=f'snap-{server}-{kind}', daemon=True).start()
    except RuntimeError:                     # the portal is stopping: nothing more to refresh
        pass
    return True
