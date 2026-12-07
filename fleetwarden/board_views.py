"""
Saved views of the fleet Board ("Production PostgreSQL", "Needs attention by version", ...): a name and what the Board
shows - the filters (engine, version, status, group, tags, search), the grouping and the layout. Shared by everyone who
uses the portal, as in a ticket system; kept in runtime/board_views.json. A view holds no server names of its own
(except through groups), so renaming or deleting servers never breaks one.
"""
import json
import os
import threading
import time
import uuid

from . import config

_lock = threading.Lock()
LAYOUTS = ('tiles', 'list', 'records')
_FILTER_KEYS = ('engine', 'version', 'status', 'group')
_MAX_VALUES = 200


def _path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'board_views.json')


def _load():
    try:
        with open(_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(views):
    tmp = _path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(views, f, indent=1)
    os.replace(tmp, _path())


def listing():
    with _lock:
        return sorted(_load(), key=lambda v: v['name'].lower())


def _strings(values):
    out = []
    for v in values if isinstance(values, list) else []:
        v = str(v).strip()[:120]
        if v and v not in out:
            out.append(v)
    return out[:_MAX_VALUES]


def clean_spec(spec):
    """Only what the Board understands, in the expected shapes (whatever a browser sends)."""
    spec = spec if isinstance(spec, dict) else {}
    filters = spec.get('filters') if isinstance(spec.get('filters'), dict) else {}
    tags = filters.get('tags') if isinstance(filters.get('tags'), dict) else {}
    group_by = str(spec.get('groupBy') or '')[:130]
    if group_by not in ('', 'engine', 'version', 'status', 'group') and not group_by.startswith('tag:'):
        group_by = ''
    return {
        'layout': spec.get('layout') if spec.get('layout') in LAYOUTS else 'tiles',
        'groupBy': group_by,
        'q': str(spec.get('q') or '')[:200],
        'filters': {**{k: _strings(filters.get(k)) for k in _FILTER_KEYS},
                    'tags': {str(k)[:120]: _strings(v) for k, v in list(tags.items())[:50] if str(k).strip() and _strings(v)}},
    }


def _name(name):
    name = str(name or '').strip()
    if not name or len(name) > 60:
        raise ValueError('Give the view a name of 1 to 60 characters.')
    return name


def create(name, spec, user):
    name = _name(name)
    with _lock:
        views = _load()
        if any(v['name'].lower() == name.lower() for v in views):
            raise ValueError(f'A view named "{name}" already exists.')
        v = {'id': uuid.uuid4().hex[:12], 'name': name, 'spec': clean_spec(spec), 'by': user, 'at': time.time()}
        views.append(v)
        _save(views)
    return v


def _owned(views, view_id, user, may_manage):
    v = next((x for x in views if x['id'] == view_id), None)
    if v is None:
        raise LookupError('This view does not exist (any more).')
    if v.get('by') != user and not may_manage:
        raise PermissionError(f'Only {v.get("by") or "its author"} (or someone who manages servers) can change this view.')
    return v


def update(view_id, name, spec, user, may_manage):
    name = _name(name)
    with _lock:
        views = _load()
        v = _owned(views, view_id, user, may_manage)
        if any(x['name'].lower() == name.lower() and x['id'] != view_id for x in views):
            raise ValueError(f'A view named "{name}" already exists.')
        v.update(name=name, spec=clean_spec(spec), at=time.time(), changed_by=user)
        _save(views)
    return v


def delete(view_id, user, may_manage):
    with _lock:
        views = _load()
        _owned(views, view_id, user, may_manage)
        _save([x for x in views if x['id'] != view_id])
