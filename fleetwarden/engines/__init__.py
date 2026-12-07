"""
Engine profiles: everything that differs between database engines, as data.

A profile (YAML) describes one engine - its service unit names, client
program, default paths, which portal features it supports and how its SQL
must be restricted for the read-only query page. Pages and operations never
mention an engine by name; they ask the profile.

What a profile cannot express as data (the exact shell commands that list
parameters, run a query or read a config file) lives in ops.py, one small branch per
FAMILY. An engine that behaves like an existing family (MariaDB is a MySQL-family
engine) needs only a profile.

Custom engines: put a *.yml profile in <data dir>/engines.d/ and restart.
Profiles that fail validation are rejected with a readable reason; a bad
custom file never prevents the built-in engines from loading.
"""
import copy
import glob
import logging
import os
import re
import threading

import yaml

from .. import config

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BUILTIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'profiles')

_ID_RE = re.compile(r'^[a-z][a-z0-9_]{1,30}$')
_FAMILY_RE = re.compile(r'^[a-z][a-z0-9_]{1,30}$')
_PLACEHOLDER_RE = re.compile(r'\{([a-z_]+)\}')
_ALLOWED_PLACEHOLDERS = {'version', 'data_dir', 'port'}

FEATURES = (
    'control', 'parameters_view', 'parameters_set', 'sql_query', 'health',
    'backup_status',
)

_lock = threading.RLock()
_cache = {'profiles': None, 'errors': {}}


class ProfileError(ValueError):
    pass


def _check_list_of_str(profile, path, errors, required=True, allow_placeholders=True):
    node = profile
    for part in path.split('.'):
        node = node.get(part) if isinstance(node, dict) else None
    if node is None:
        if required:
            errors.append(f'{path} is required')
        return
    if not isinstance(node, list) or (required and not node) or not all(isinstance(x, str) and x.strip() for x in node):
        errors.append(f'{path} must be a non-empty list of text values')
        return
    if allow_placeholders:
        for item in node:
            for ph in _PLACEHOLDER_RE.findall(item):
                if ph not in _ALLOWED_PLACEHOLDERS:
                    errors.append(f'{path}: unknown placeholder {{{ph}}} (allowed: {sorted(_ALLOWED_PLACEHOLDERS)})')


def validate(profile):
    """Returns a list of problems (empty list = valid)."""
    errors = []
    if not isinstance(profile, dict):
        return ['profile must be a mapping']
    if profile.get('schema') != SCHEMA_VERSION:
        errors.append(f'schema must be {SCHEMA_VERSION}')
    pid = profile.get('id')
    if not isinstance(pid, str) or not _ID_RE.match(pid):
        errors.append('id must be lowercase letters, digits or "_" (2-31 characters, starting with a letter)')
    fam = profile.get('family')
    if not isinstance(fam, str) or not _FAMILY_RE.match(fam):
        errors.append('family must be lowercase letters, digits or "_"')
    if not isinstance(profile.get('name'), str) or not profile['name'].strip():
        errors.append('name is required')
    port = profile.get('default_port')
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        errors.append('default_port must be a number from 1 to 65535')
    _check_list_of_str(profile, 'service.unit_candidates', errors)
    if not isinstance((profile.get('service') or {}).get('reload'), bool):
        errors.append('service.reload must be true or false')
    for key in ('start_timeout_seconds', 'stop_timeout_seconds'):
        value = (profile.get('service') or {}).get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            errors.append(f'service.{key} must be a positive number')
    _check_list_of_str(profile, 'client.binaries', errors, allow_placeholders=False)
    _check_list_of_str(profile, 'client.bin_dirs', errors)
    _check_list_of_str(profile, 'paths.data_dirs', errors)
    _check_list_of_str(profile, 'paths.config_files', errors)
    _check_list_of_str(profile, 'sql.allowed_first_words', errors, allow_placeholders=False)
    _check_list_of_str(profile, 'sql.denied_words', errors, required=False, allow_placeholders=False)
    _check_list_of_str(profile, 'sql.denied_patterns', errors, required=False, allow_placeholders=False)
    for pattern in (profile.get('sql') or {}).get('denied_patterns') or []:
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f'sql.denied_patterns: invalid regular expression {pattern!r} ({exc})')
    lexer = (profile.get('sql') or {}).get('lexer')
    if not isinstance(lexer, dict):
        errors.append('sql.lexer is required')
    else:
        for key in ('dollar_quotes', 'hash_comments', 'backslash_escapes', 'nested_block_comments',
                    'executable_comments', 'backtick_identifiers'):
            if not isinstance(lexer.get(key), bool):
                errors.append(f'sql.lexer.{key} must be true or false')
    feats = profile.get('features')
    if not isinstance(feats, dict):
        errors.append('features is required')
    else:
        for key in FEATURES:
            if not isinstance(feats.get(key), bool):
                errors.append(f'features.{key} must be true or false')
        for key in feats:
            if key not in FEATURES:
                errors.append(f'features.{key} is not a known feature')
    for key in ('os_user', 'default_database'):
        if not isinstance((profile.get('client') or {}).get(key), str):
            errors.append(f'client.{key} is required')
    return errors


def _read(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f), None
    except (OSError, yaml.YAMLError) as exc:
        return None, f'cannot read {path}: {exc}'


def _custom_dir():
    return os.path.join(config.home(), 'engines.d')


def reload():
    """Loads built-in then custom profiles. Returns the id -> profile mapping."""
    profiles, errors = {}, {}
    for source, paths in (('built-in', sorted(glob.glob(os.path.join(BUILTIN_DIR, '*.yml')))),
                          ('custom', sorted(glob.glob(os.path.join(_custom_dir(), '*.yml'))))):
        for path in paths:
            data, err = _read(path)
            label = os.path.basename(path)
            if err:
                errors[label] = [err]
                continue
            problems = validate(data)
            if problems:
                errors[label] = problems
                continue
            if data['id'] in profiles:
                errors[label] = [f"id {data['id']!r} is already used by another profile"]
                continue
            data = copy.deepcopy(data)
            data['source'] = source
            profiles[data['id']] = data
    for label, problems in errors.items():
        logger.warning('Engine profile %s rejected: %s', label, '; '.join(problems))
    with _lock:
        _cache['profiles'] = profiles
        _cache['errors'] = errors
    return profiles


def all_profiles():
    with _lock:
        loaded = _cache['profiles']
    return loaded if loaded is not None else reload()


def load_errors():
    all_profiles()
    with _lock:
        return dict(_cache['errors'])


def engine_ids():
    return sorted(all_profiles())


def get(engine_id):
    profiles = all_profiles()
    if engine_id not in profiles:
        raise ProfileError(f'unknown database engine {engine_id!r}; available: {sorted(profiles)}')
    return profiles[engine_id]


def public_view(profile):
    """What the browser needs - nothing about commands or paths."""
    return {
        'id': profile['id'],
        'name': profile['name'],
        'family': profile['family'],
        'default_port': profile['default_port'],
        'os_user': profile['client']['os_user'],
        'supported_versions': profile.get('supported_versions', []),
        'features': dict(profile['features']),
        'source': profile.get('source', 'built-in'),
    }


def render(template, version=None, data_dir=None, port=None):
    """Fills the {version} / {data_dir} / {port} placeholders of a profile string."""
    out = template
    for key, value in (('version', version), ('data_dir', data_dir), ('port', port)):
        if value is not None:
            out = out.replace('{' + key + '}', str(value))
    return out
