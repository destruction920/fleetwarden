"""
Remembers, per server, parameter changes that were saved but are not in effect yet, so the portal can keep
reminding ("Restart required: max_connections 5000 -> 5001") until they are.

Each pending change is kept with its old and new value, who saved it and when, and what it needs:
  * 'reload'  - saved to the file, the configuration was not re-read yet;
  * 'restart' - a static parameter: only a restart of the database applies it.
A later save adds to what is pending (it never wipes an earlier, still unapplied change). A reload settles the
'reload' ones; a start or restart settles all of them. When the parameters are read from a running PostgreSQL,
its own pending_restart flags correct this list (a restart done outside the portal, or a change it did not make).

Kept on disk (<runtime>/pending_changes.json), so the reminder survives a browser refresh and a portal restart.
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
    return os.path.join(runtime_dir, 'pending_changes.json')


def _load():
    path = _path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        logger.warning('Could not read pending_changes.json, treating as empty', exc_info=True)
        return {}


def _save(data):
    path = _path()
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, path)


def _params(entry):
    """The per-parameter map of an entry (entries written by earlier versions only had lists of names)."""
    if isinstance(entry.get('params'), dict):
        return entry['params']
    out = {}
    for n in entry.get('reload_only_params') or []:
        out[n] = {'needs': 'reload'}
    for n in entry.get('restart_required_params') or []:
        out[n] = {'needs': 'restart'}              # not known whether the server re-read it
    for n in entry.get('changed_params') or []:
        out.setdefault(n, {'needs': entry.get('pending') or 'restart'})
    return out


def _view(params):
    """The entry as stored and shown: the parameters plus the summary fields the pages read."""
    if not params:
        return None
    restart = sorted(n for n, p in params.items() if p.get('needs') == 'restart')
    reload_ = sorted(n for n, p in params.items() if p.get('needs') == 'reload')
    return {'pending': 'restart' if restart else 'reload', 'params': params,
            'changed_params': sorted(params), 'restart_required_params': restart, 'reload_only_params': reload_,
            'set_at': max((p.get('at') or 0) for p in params.values())}


def _store(data, host, params):
    view = _view(params)
    if view:
        data[host] = view
    else:
        data.pop(host, None)


def get_pending():
    with _lock:
        out = {}
        for host, entry in _load().items():
            view = _view(_params(entry or {}))
            if view:
                out[host] = view
        return out


def set_pending(host, reload_only, restart_required, changed, values=None, user=None):
    """Adds saved-but-not-applied changes. `values`: {name: {'old', 'new'}}. Earlier pending changes are kept."""
    with _lock:
        data = _load()
        params = _params(data.get(host) or {})
        now = time.time()
        for name in list(reload_only) + list(restart_required):
            v = (values or {}).get(name) or {}
            before = params.get(name) or {}
            params[name] = {'needs': 'restart' if name in restart_required else 'reload',
                            'old': before['old'] if before.get('old') is not None else v.get('old'),   # in effect before the first unapplied change
                            'new': v.get('new'), 'by': user, 'at': now, 'reloaded': False}
        _store(data, host, params)
        _save(data)


def clear_pending_for_hosts(hosts, applied_action):
    """After a reload, the 'reload' changes are in effect (the 'restart' ones are now known to the server and wait
    for its restart); after a start or restart, all of them are."""
    if applied_action not in ('reload', 'restart', 'start'):
        return
    with _lock:
        data = _load()
        for host in hosts:
            params = _params(data.get(host) or {})
            if not params:
                continue
            if applied_action in ('restart', 'start'):
                params = {}
            else:
                params = {n: dict(p, reloaded=True) for n, p in params.items() if p.get('needs') == 'restart'}
            _store(data, host, params)
        _save(data)
    logger.info('Pending changes of %s updated after %s', hosts, applied_action)


def reconcile(host, pending_restart, values=None):
    """What the running PostgreSQL says (the names with pending_restart = true) wins over what the portal
    remembers: a static change it already re-read and that is no longer pending was applied by a restart (maybe
    outside the portal); one it reports that the portal did not make is added.
    `values`: {name: {'old': value in effect, 'new': value in the configuration file}}."""
    with _lock:
        data = _load()
        params = _params(data.get(host) or {})
        before = json.dumps(params, sort_keys=True)
        flagged = set(pending_restart)
        for name, p in list(params.items()):
            if p.get('needs') == 'restart' and p.get('reloaded') and name not in flagged:
                params.pop(name)
            elif name in flagged:
                p['reloaded'] = True
                v = (values or {}).get(name) or {}
                if p.get('new') is None and v.get('new') is not None:
                    p['new'] = v['new']
                if p.get('old') is None and v.get('old') is not None:
                    p['old'] = v['old']
        for name in flagged - set(params):
            v = (values or {}).get(name) or {}
            params[name] = {'needs': 'restart', 'old': v.get('old'), 'new': v.get('new'), 'by': None,
                            'at': time.time(), 'reloaded': True, 'outside': True}
        if json.dumps(params, sort_keys=True) != before:
            _store(data, host, params)
            _save(data)


def forget(host):
    with _lock:
        data = _load()
        if data.pop(host, None) is not None:
            _save(data)
