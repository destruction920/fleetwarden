"""
Lists folders and files on the machine that runs the portal, for the "Browse..." button next to
file-path settings (for example the SSH private key).

Only names, kinds and sizes are returned, never file contents. The endpoint that uses this is
restricted to administrators, who can already point the portal at any key file on this machine.
"""
import os
import string

MAX_ENTRIES = 1000


class BrowseError(ValueError):
    pass


def _display(path):
    """Forward slashes everywhere, which every part of the portal (and Windows itself) accepts."""
    return path.replace('\\', '/')


def _drives():
    return [f'{letter}:/' for letter in string.ascii_uppercase if os.path.exists(f'{letter}:\\')]


def _start_folder():
    ssh = os.path.join(os.path.expanduser('~'), '.ssh')
    return ssh if os.path.isdir(ssh) else os.path.expanduser('~')


def browse(path=None):
    """{'path', 'parent', 'entries': [{'name', 'path', 'type', 'size'}], 'truncated', 'home', 'roots'}"""
    roots = _drives() if os.name == 'nt' else ['/']
    home = _display(os.path.expanduser('~'))
    path = (path or '').strip()
    if not path:
        path = _start_folder()
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        raise BrowseError('Enter a full path (for example C:/Users/me/.ssh or /home/me/.ssh).')
    path = os.path.normpath(path)
    if os.path.isfile(path):          # a file was given: show its folder
        path = os.path.dirname(path)
    # walk up to the nearest folder that exists, so a half-typed path still opens somewhere useful
    while not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            raise BrowseError('That location does not exist on this machine.')
        path = parent
    try:
        names = os.listdir(path)
    except PermissionError:
        raise BrowseError('You do not have permission to open this folder.')
    except OSError as exc:
        raise BrowseError(f'This folder cannot be opened: {exc.strerror or exc}.')
    entries = []
    for name in names:
        full = os.path.join(path, name)
        try:
            is_dir = os.path.isdir(full)
            size = None if is_dir else os.path.getsize(full)
        except OSError:
            continue                     # broken link or no access: leave it out
        entries.append({'name': name, 'path': _display(full), 'type': 'dir' if is_dir else 'file', 'size': size})
    entries.sort(key=lambda e: (e['type'] != 'dir', e['name'].lower()))
    truncated = len(entries) > MAX_ENTRIES
    parent = os.path.dirname(path)
    return {
        'path': _display(path), 'parent': None if parent == path else _display(parent),
        'entries': entries[:MAX_ENTRIES], 'truncated': truncated, 'home': home, 'roots': [_display(r) for r in roots],
    }


def make_folder(parent, name):
    """Creates a folder in `parent` (for "New folder" in the folder picker). -> its path."""
    name = (name or '').strip()
    if not name or name in ('.', '..') or any(c in name for c in r'/\:*?"<>|') or len(name) > 100:
        raise BrowseError(r'Use a folder name without / \ : * ? " < > |.')
    parent = os.path.normpath(os.path.expanduser((parent or '').strip()))
    if not os.path.isabs(parent) or not os.path.isdir(parent):
        raise BrowseError('The parent folder does not exist.')
    path = os.path.join(parent, name)
    if os.path.exists(path):
        raise BrowseError('A file or folder with that name already exists here.')
    try:
        os.mkdir(path)
    except OSError as exc:
        raise BrowseError(f'The folder could not be created: {exc.strerror or exc}.')
    return _display(path)
