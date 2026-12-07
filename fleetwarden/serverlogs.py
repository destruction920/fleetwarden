"""
Server logs, as a cloud portal lists them: the database's own log FILES on the server (name, last update, size, kind),
from the last N days, each downloadable through the portal; and how long the server itself keeps them (its logging
settings, or logrotate for MySQL / MariaDB). Reads only.
"""
import gzip
import re

from . import ops
from .transport import TransportError
from .transport.base import quote

_NAME = re.compile(r'^[A-Za-z0-9._@%+-]{1,200}$')
MAX_BYTES = 2 * 1024 ** 3          # larger files are not fetched through the portal


def _pg_settings(t, ctx):
    rows = ops._rows(t, ctx, "SELECT name, setting, coalesce(unit, '') FROM pg_settings WHERE name IN ('log_directory', 'data_directory', 'log_filename', "
                             "'log_rotation_age', 'log_rotation_size', 'log_truncate_on_rotation', 'logging_collector', 'log_destination')", timeout=20)
    return {r[0]: r[1] for r in rows if len(r) > 1}, {r[0]: r[2] for r in rows if len(r) > 2 and r[2]}


def _logrotate(t, pattern):
    """What logrotate does with these logs ('Rotated weekly by logrotate; 10 old files are kept.'), or None."""
    cfg = t.run(f'cat {pattern} 2>/dev/null', timeout=20).out
    rot = re.search(r'\brotate\s+(\d+)', cfg)
    if not rot:
        return None
    every = re.search(r'\b(daily|weekly|monthly|yearly)\b', cfg)
    return f'Rotated {every.group(1) if every else "by size"} by logrotate; {rot.group(1)} old files are kept.'


def _kind(name, family):
    n = name.lower()
    if 'slow' in n:
        return 'Slow query log'
    if 'general' in n or n.endswith('.general'):
        return 'General query log'
    if n.endswith('.csv'):
        return 'Server log (CSV)'
    if n.endswith('.json'):
        return 'Server log (JSON)'
    return 'Error log' if family != 'postgresql' else 'Server log'


def _places(t, ctx):
    """[(folder, name pattern)] where this server writes its logs, and what keeps them: {'how', 'keeps'}."""
    places, keeps = [], {}
    if ctx.profile['family'] == 'postgresql':
        s, units = _pg_settings(t, ctx)
        folder = s.get('log_directory') or 'log'
        if not folder.startswith('/'):
            folder = s.get('data_directory', '').rstrip('/') + '/' + folder
        if s.get('logging_collector') == 'on':
            places.append((folder, '*'))
        places.append(('/var/log/postgresql', 'postgresql*'))       # Debian / Ubuntu: pg_ctlcluster writes here
        fn, trunc = s.get('log_filename', ''), s.get('log_truncate_on_rotation') == 'on'
        if s.get('logging_collector') != 'on':
            keeps['summary'] = _logrotate(t, '/etc/logrotate.d/postgresql*') or 'Until removed: the server log is not rotated (no logrotate rule found).'
        elif trunc and '%a' in fn:
            keeps['summary'] = 'About 7 days: one file per weekday, overwritten the next week.'
        elif trunc and '%d' in fn and '%m' not in fn:
            keeps['summary'] = 'About a month: one file per day of the month, overwritten the next month.'
        elif trunc and '%H' in fn and '%d' not in fn:
            keeps['summary'] = 'About 24 hours: one file per hour, overwritten the next day.'
        else:
            keeps['summary'] = 'Until removed: PostgreSQL does not delete old files with these settings (logrotate or a cron job may).'
        keeps['settings'] = [{'name': k, 'value': s.get(k, '') + (f' {units[k]}' if units.get(k) else '')} for k in ('logging_collector', 'log_directory', 'log_filename', 'log_rotation_age',
                                                                        'log_rotation_size', 'log_truncate_on_rotation', 'log_destination')]
        keeps['parameters'] = True
    else:
        row = ops._rows(t, ctx, 'SELECT @@log_error, @@slow_query_log_file, @@general_log_file, @@datadir, @@slow_query_log, @@general_log', timeout=20)[0]
        datadir = (row[3] or '/var/lib/mysql').rstrip('/')
        for path in row[:3]:
            if path and path not in ('stderr', ''):
                full = path if path.startswith('/') else datadir + '/' + path.lstrip('./')
                folder, base = full.rsplit('/', 1)
                places.append((folder, base + '*'))
        keeps['summary'] = _logrotate(t, '/etc/logrotate.d/mysql* /etc/logrotate.d/mariadb*') or 'Until removed: no logrotate rule for the database was found.'
        keeps['settings'] = [{'name': 'log_error', 'value': row[0]}, {'name': 'slow_query_log', 'value': f'{row[4]} ({row[1]})'},
                             {'name': 'general_log', 'value': f'{row[5]} ({row[2]})'}]
        keeps['parameters'] = True
    return places, keeps


def _run(t, ctx, cmd, timeout=60):
    r = t.run(cmd, timeout=timeout)
    if r.rc != 0 or not r.out.strip():
        r2 = ctx.as_service(t, cmd, timeout=timeout)       # log folders are often readable only by the database account
        if r2.rc == 0:
            return r2
    return r


def files(t, ctx, days):
    """The log files changed in the last `days` days, newest first."""
    places, keeps = _places(t, ctx)
    out, seen = [], set()
    for folder, pattern in places:
        r = _run(t, ctx, f'find {quote(folder)} -maxdepth 1 -type f -name {quote(pattern)} -mtime -{int(days)} -printf "%T@\\t%s\\t%f\\n" 2>/dev/null')
        for line in r.out.splitlines():
            parts = line.strip().split('\t')
            if len(parts) != 3 or (folder, parts[2]) in seen:
                continue
            seen.add((folder, parts[2]))
            out.append({'name': parts[2], 'folder': folder, 'modified': float(parts[0]), 'size': int(parts[1]),
                        'kind': _kind(parts[2], ctx.profile['family'])})
    out.sort(key=lambda f: -f['modified'])
    return {'files': out, 'keeps': keeps, 'places': [p[0] for p in places]}


def fetch(t, ctx, folder, name, days):
    """The content of one listed log file (bytes; a .gz stays compressed). Only files the listing shows."""
    if not _NAME.match(name or ''):
        raise ops.OpError('Not a log file name.')
    listed = next((f for f in files(t, ctx, days)['files'] if f['name'] == name and f['folder'] == folder), None)
    if not listed:
        raise ops.OpError('This file is not in the list of log files (any more). Refresh the list.')
    if listed['size'] > MAX_BYTES:
        raise ops.OpError('The file is larger than 2 GB: copy it from the server directly.')
    path = f'{folder}/{name}'
    packed = name.endswith('.gz')
    cmd = f'base64 -w 76 {quote(path)}' if packed else f'gzip -c {quote(path)} | base64 -w 76'
    from . import filecheck
    # between markers (login messages are left out), and only when this account may read the file: otherwise nothing
    # is printed and the database account is asked instead
    r = _run(t, ctx, f'test -r {quote(path)} && {{ {filecheck.marked(cmd)}; }}', timeout=900)
    if r.rc != 0:
        raise ops.OpError(r.text.strip() or 'The file could not be read.')
    data = filecheck.b64_data(r.out)
    if data is None:
        raise ops.OpError('The file did not come back complete. Try again.')
    return data if packed else gzip.decompress(data)


__all__ = ['files', 'fetch', 'TransportError']
