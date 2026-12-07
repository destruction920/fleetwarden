"""
Saved server groups for fleet operations ("DR drill", "prod PostgreSQL 16", ...): a name and a list of servers,
shared by everyone who uses the portal. Kept in runtime/server_groups.json. A server that is renamed or deleted is
renamed in / removed from every group.
"""
import json
import os
import threading
import time
import uuid

from . import config

_lock = threading.Lock()


def _path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'server_groups.json')


def _load():
    try:
        with open(_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(groups):
    tmp = _path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(groups, f, indent=1)
    os.replace(tmp, _path())


def listing():
    with _lock:
        return sorted(_load(), key=lambda g: g['name'].lower())


def _clean(name, servers):
    name = str(name or '').strip()
    if not name or len(name) > 60:
        raise ValueError('Give the group a name of 1 to 60 characters.')
    servers = sorted({str(s) for s in servers or [] if str(s).strip()})
    if not servers:
        raise ValueError('Choose at least one server for the group.')
    return name, servers


def create(name, servers, user):
    name, servers = _clean(name, servers)
    with _lock:
        groups = _load()
        if any(g['name'].lower() == name.lower() for g in groups):
            raise ValueError(f'A group named "{name}" already exists.')
        g = {'id': uuid.uuid4().hex[:12], 'name': name, 'servers': servers, 'by': user, 'at': time.time()}
        groups.append(g)
        _save(groups)
    return g


def update(group_id, name, servers, user):
    name, servers = _clean(name, servers)
    with _lock:
        groups = _load()
        g = next((x for x in groups if x['id'] == group_id), None)
        if g is None:
            raise LookupError('This group does not exist (any more).')
        if any(x['name'].lower() == name.lower() and x['id'] != group_id for x in groups):
            raise ValueError(f'A group named "{name}" already exists.')
        g.update(name=name, servers=servers, by=user, at=time.time())
        _save(groups)
    return g


def delete(group_id):
    with _lock:
        groups = _load()
        keep = [g for g in groups if g['id'] != group_id]
        if len(keep) == len(groups):
            raise LookupError('This group does not exist (any more).')
        _save(keep)


def rename_server(old, new):
    with _lock:
        groups = _load()
        for g in groups:
            g['servers'] = sorted({new if s == old else s for s in g['servers']})
        _save(groups)


def forget_server(name):
    with _lock:
        groups = _load()
        for g in groups:
            g['servers'] = [s for s in g['servers'] if s != name]
        _save(groups)
