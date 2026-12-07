"""
The list of servers the portal manages, kept in one JSON file (inventory/servers.json).

Layout:  {"version": 1, "groups": {"<group>": {"hosts": [{"name", "enabled", "vars"}], "group_vars": {}}}}

`group_vars` are the fleet-wide defaults; a server's own `vars` override them. Every save
writes a timestamped copy of the previous file to inventory/backups/, and replaces the file
atomically so a crash can never leave half a list behind.
"""
import json
import os
import shutil
from datetime import datetime

KEEP_BACKUPS = 20


class FleetStore:
    def __init__(self, path):
        self.path = path
        self.groups = {}          # name -> {'hosts': [...], 'group_vars': {...}}

    @classmethod
    def load(cls, path):
        store = cls(path)
        if not os.path.exists(path):
            return store
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        for name, g in (data.get('groups') or {}).items():
            store.groups[name] = {
                'hosts': [{'name': h['name'], 'enabled': bool(h.get('enabled', True)), 'vars': dict(h.get('vars') or {})} for h in g.get('hosts') or []],
                'group_vars': dict(g.get('group_vars') or {}),
            }
        return store

    # ---------------------------------------------------------------- save
    def backup(self):
        if not os.path.exists(self.path):
            return None
        folder = os.path.join(os.path.dirname(self.path), 'backups')
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, 'servers.json.' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        shutil.copy2(self.path, dest)
        old = sorted(f for f in os.listdir(folder) if f.startswith('servers.json.'))
        for name in old[:-KEEP_BACKUPS]:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
        return dest

    def save(self):
        self.backup()
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            json.dump({'version': 1, 'groups': self.groups}, f, indent=2)
            f.write('\n')
        os.replace(tmp, self.path)

    # ------------------------------------------------------------- helpers
    def ensure_group(self, group):
        return self.groups.setdefault(group, {'hosts': [], 'group_vars': {}})

    def to_dict(self):
        return {'groups': {n: {'hosts': [{'name': h['name'], 'enabled': h['enabled'], 'vars': dict(h['vars'])} for h in g['hosts']],
                               'group_vars': dict(g['group_vars'])} for n, g in self.groups.items()}}

    def find_host(self, group, name):
        for h in self.ensure_group(group)['hosts']:
            if h['name'] == name:
                return h
        return None

    def add_host(self, group, name, host_vars, enabled=True):
        if self.find_host(group, name) is not None:
            raise ValueError(f"Host '{name}' already exists in group '{group}'")
        self.ensure_group(group)['hosts'].append({'name': name, 'enabled': enabled, 'vars': dict(host_vars)})

    def update_host(self, group, name, new_name=None, host_vars=None, enabled=None):
        item = self.find_host(group, name)
        if item is None:
            raise ValueError(f"Host '{name}' not found in group '{group}'")
        if new_name and new_name != name:
            if self.find_host(group, new_name) is not None:
                raise ValueError(f"Host '{new_name}' already exists in group '{group}'")
            item['name'] = new_name
        if host_vars is not None:
            item['vars'] = dict(host_vars)
        if enabled is not None:
            item['enabled'] = bool(enabled)

    def remove_host(self, group, name):
        g = self.ensure_group(group)
        kept = [h for h in g['hosts'] if h['name'] != name]
        if len(kept) == len(g['hosts']):
            raise ValueError(f"Host '{name}' not found in group '{group}'")
        g['hosts'] = kept

    def set_group_vars(self, group, updates, removals=None):
        """Sets/overwrites `updates` and deletes the keys in `removals`."""
        g = self.ensure_group(group)
        for key in (removals or []):
            g['group_vars'].pop(key, None)
        g['group_vars'].update(updates)
