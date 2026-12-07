"""
Central configuration for the whole product: where state lives, where the
inventory is, and the few product-wide
settings an administrator can change from the Settings page.

Nothing here knows about any particular company, server or database engine.
Every path can be overridden with an environment variable so the same code
runs from a source checkout, a Docker image, a Linux package or a Windows
service:

    FLEETWARDEN_HOME       state directory (users, audit log, logs, settings)
    FLEETWARDEN_INVENTORY  path of the server list (JSON)
    FLEETWARDEN_HOST       address to listen on          (default 127.0.0.1)
    FLEETWARDEN_PORT       port to listen on             (default 8080)
    FLEETWARDEN_PATH_PREFIX  extra folders (colon-separated) searched first for docker/podman/kubectl

The default listen address is loopback on purpose: a product that can run
commands on every database server must not be reachable from the network
until an administrator has put TLS in front of it and chosen to expose it.
"""
import json
import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_SETTINGS = {
    'product_name': 'FleetWarden',
    'inventory_group': 'db_fleet',
    'scripts_dir': '/opt/fleetwarden/scripts',
    'metrics_collection': 'on',
    'health_checks': 'on',
    'backup_dir': '',                   # where backups are kept on this machine; chosen by the user, no default
    'metrics_interval_seconds': '60',
    'metrics_retention_days': '30',
}
_SETTING_LIMITS = {
    'product_name': 60,
    'inventory_group': 40,
    'scripts_dir': 200,
    'metrics_collection': 3,
    'health_checks': 3,
    'backup_dir': 500,
    'metrics_interval_seconds': 5,
    'metrics_retention_days': 4,
}
_NUMBER_SETTINGS = {'metrics_interval_seconds': (15, 3600), 'metrics_retention_days': (1, 730)}

_lock = threading.RLock()
_state = {'home': None, 'root': None, 'inventory': None, 'host': None, 'port': None}


def _default_root():
    return os.path.dirname(PACKAGE_DIR)


def _default_home(root):
    env = os.environ.get('FLEETWARDEN_HOME')
    if env:
        return os.path.abspath(env)
    if os.path.exists(os.path.join(root, 'pyproject.toml')):
        return os.path.join(root, 'data')
    if os.name == 'nt':
        return os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'), 'FleetWarden')
    return '/var/lib/fleetwarden'


def init(home=None, root=None, inventory=None, host=None, port=None):
    """Resolves every location once at start-up. Safe to call again (tests do)."""
    with _lock:
        root = os.path.abspath(root) if root else _default_root()
        home = os.path.abspath(home) if home else _default_home(root)
        os.makedirs(home, exist_ok=True)
        inv = inventory or os.environ.get('FLEETWARDEN_INVENTORY') or os.path.join(home, 'inventory', 'servers.json')
        _state.update(
            root=root,
            home=home,
            inventory=os.path.abspath(inv),
            host=host or os.environ.get('FLEETWARDEN_HOST', '127.0.0.1'),
            port=int(port or os.environ.get('FLEETWARDEN_PORT', '8080')),
        )
        os.makedirs(os.path.dirname(_state['inventory']), exist_ok=True)
        _ensure_inventory()
        os.makedirs(runtime_dir(), exist_ok=True)
        return dict(_state)


def _require():
    if _state['home'] is None:
        init()


def ensure_init():
    """Initialises from the environment unless something (a test, the CLI) already did."""
    _require()


def home():
    _require()
    return _state['home']


def root():
    _require()
    return _state['root']


def runtime_dir():
    """Where every state file and temporary run file lives."""
    _require()
    path = os.path.join(_state['home'], 'runtime')
    os.makedirs(path, exist_ok=True)
    return path


def inventory_path():
    _require()
    return _state['inventory']


def docs_dir():
    return os.path.join(root(), 'docs')


def scripts_library_dir():
    """The portal's own library of scripts that can be edited and deployed to servers."""
    path = os.path.join(home(), 'scripts')
    os.makedirs(path, exist_ok=True)
    return path


def listen_address():
    _require()
    return _state['host'], _state['port']


def _settings_path():
    return os.path.join(home(), 'settings.json')


def get_settings():
    with _lock:
        merged = dict(DEFAULT_SETTINGS)
        try:
            with open(_settings_path(), 'r', encoding='utf-8') as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                merged.update({k: v for k, v in stored.items() if k in DEFAULT_SETTINGS})
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logger.warning('Could not read settings.json, using defaults', exc_info=True)
        return merged


def update_settings(changes):
    """Validates and saves. Raises ValueError with a message fit for the user."""
    if not isinstance(changes, dict):
        raise ValueError('settings must be an object')
    with _lock:
        current = get_settings()
        for key, value in changes.items():
            if key not in DEFAULT_SETTINGS:
                raise ValueError(f'unknown setting: {key}')
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{key} must be a non-empty text value')
            value = value.strip()
            if key == 'backup_dir':
                if not os.path.isabs(value) or not os.path.isdir(value):
                    raise ValueError(f'The folder {value} does not exist on the machine that runs the portal.')
                probe = os.path.join(value, '.fleetwarden_write_test')
                try:
                    with open(probe, 'w') as f:
                        f.write('ok')
                    os.remove(probe)
                except OSError:
                    raise ValueError(f'The portal cannot write to {value}. Choose a folder it may write to.')
            if len(value) > _SETTING_LIMITS[key]:
                raise ValueError(f'{key} is too long (max {_SETTING_LIMITS[key]} characters)')
            if key == 'inventory_group' and not _is_group_name(value):
                raise ValueError('inventory_group may contain only letters, digits and "_"')
            if key in ('metrics_collection', 'health_checks') and value not in ('on', 'off'):
                raise ValueError(f'{key} must be on or off')
            if key in _NUMBER_SETTINGS:
                low, high = _NUMBER_SETTINGS[key]
                if not value.isdigit() or not low <= int(value) <= high:
                    raise ValueError(f'{key} must be a number from {low} to {high}')
            if key == 'scripts_dir' and not _is_remote_dir(value):
                raise ValueError('scripts_dir must be an absolute path (letters, digits, ".", "_", "-" and "/")')
            current[key] = value
        tmp = _settings_path() + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(current, f, indent=2)
        os.replace(tmp, _settings_path())
        return current


def _is_remote_dir(value):
    return (value.startswith('/') and '..' not in value.split('/')
            and all(c.isalnum() or c in '._-/' for c in value))


def _is_group_name(value):
    return bool(value) and value[0].isalpha() and all(c.isalnum() or c == '_' for c in value)


def _ensure_inventory():
    """A new installation starts with an EMPTY server list - never sample servers."""
    path = _state['inventory']
    if os.path.exists(path):
        return
    group = get_settings().get('inventory_group', DEFAULT_SETTINGS['inventory_group'])
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'version': 1, 'groups': {group: {'hosts': [], 'group_vars': {}}}}, f, indent=2)
        f.write('\n')


def platform_name():
    if os.name == 'nt':
        return 'windows'
    if sys.platform == 'darwin':
        return 'macos'
    return 'linux'
