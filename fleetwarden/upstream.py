"""
Which versions the database's makers have published for a server's operating system release, asked from the
server itself (read-only HTTP requests to the official download sites - the same places its package manager
downloads from). So a newer major version is known even when the server's own package sources do not list it yet,
and even when no other server has it.

  PostgreSQL, RHEL family / Fedora: download.postgresql.org/pub/repos/yum/ (one folder per major version), then
            for each newer one: is there a repository for this release and CPU type (repodata/repomd.xml)?
  PostgreSQL, Debian / Ubuntu:      apt.postgresql.org, dists/<codename>-pgdg/Release (lists every major version).
  MySQL:    repo.mysql.com: the long-term-support series with a repository (mysql-8.4-lts, ...).
  MariaDB:  downloads.mariadb.org REST API: the stable major releases.

Asked at most once a day per server (kept in runtime/published_versions.json); a failure (no internet on the
server, a proxy) is kept for an hour and only means the portal does not know - nothing else depends on it.
"""
import json
import os
import re
import threading
import time

from . import config

DAY, HOUR = 86400, 3600
_lock = threading.Lock()


def _path():
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'published_versions.json')


def _load():
    try:
        with open(_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    tmp = _path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, _path())


def _get(t, url, timeout=20):
    """The body of `url`, fetched on the server (curl, else wget); None when it cannot be fetched."""
    q = "'" + url.replace("'", "") + "'"
    r = t.run(f'curl -fsSL --max-time {timeout} {q} 2>/dev/null || wget -qO- --timeout={timeout} {q} 2>/dev/null', timeout=timeout + 15)
    return r.out if r.rc == 0 and r.out.strip() else None


def _exists(t, url, timeout=15):
    q = "'" + url.replace("'", "") + "'"
    r = t.run(f'curl -fsSI --max-time {timeout} {q} >/dev/null 2>&1 || wget -q --spider --timeout={timeout} {q} 2>/dev/null', timeout=timeout + 15)
    return r.rc == 0


def _arch(t):
    out = t.run('uname -m', timeout=10).out.strip()
    return {'arm64': 'aarch64'}.get(out, out) or 'x86_64'


def _postgresql(t, info, newer_than):
    if info['manager'] == 'apt':
        code = t.run('. /etc/os-release 2>/dev/null; echo "$VERSION_CODENAME"', timeout=10).out.strip()
        if not code:
            raise LookupError('The release name (VERSION_CODENAME) of this server is not known.')
        # the repository's own list of components names future versions too (19, 20 before they exist): the
        # project's list of released versions says which are out; PGDG publishes every one for each supported release
        release = _get(t, f'https://apt.postgresql.org/pub/repos/apt/dists/{code}-pgdg/Release')
        if release is None:
            raise LookupError(f'apt.postgresql.org could not be reached from the server (or it has nothing for {code}).')
        m = re.search(r'^Components:\s*(.*)$', release, re.M)
        folders = {int(x) for x in (m.group(1) if m else '').split() if x.isdigit()}
        body = _get(t, 'https://www.postgresql.org/versions.json')
        try:
            rel = json.loads(body or '')
        except ValueError:
            raise LookupError('www.postgresql.org (the list of released versions) could not be read from the server.')
        out = {int(r['major']) for r in rel if r.get('supported') and re.fullmatch(r'\d+', str(r.get('major', '')))}
        return sorted(out & folders), 'apt.postgresql.org'
    if info['manager'] in ('dnf', 'yum', 'microdnf'):
        index = _get(t, 'https://download.postgresql.org/pub/repos/yum/')
        if index is None:
            raise LookupError('download.postgresql.org could not be reached from the server.')
        majors = sorted({int(x) for x in re.findall(r'href="(\d+)/"', index)})
        arch = _arch(t)
        rel = (info.get('version') or '').split('.')[0]
        if info.get('id') == 'fedora':
            folder = f'fedora/fedora-{rel}-{arch}'
        else:
            folder = f'redhat/rhel-{rel}-{arch}'
        # only the newer ones are checked for this release (one small request each)
        ok = [v for v in majors if v > newer_than and _exists(t, f'https://download.postgresql.org/pub/repos/yum/{v}/{folder}/repodata/repomd.xml')]
        return ok, 'download.postgresql.org'
    raise LookupError('Published versions are looked up for dnf / yum and apt servers.')


def _mysql(t, info, newer_than):
    if info['manager'] == 'apt':
        distro = 'ubuntu' if info.get('id') == 'ubuntu' else 'debian'
        code = t.run('. /etc/os-release 2>/dev/null; echo "$VERSION_CODENAME"', timeout=10).out.strip()
        body = _get(t, f'https://repo.mysql.com/apt/{distro}/dists/{code}/')
        found = re.findall(r'href="mysql-(\d+\.\d+)(?:-lts)?/"', body or '')
    else:
        body = _get(t, 'https://repo.mysql.com/yum/')
        found = re.findall(r'href="mysql-(\d+\.\d+)(?:-lts)?-community/"', body or '')
    if body is None:
        raise LookupError('repo.mysql.com could not be reached from the server.')
    return sorted(set(found), key=lambda v: [int(x) for x in v.split('.')]), 'repo.mysql.com'


def _mariadb(t, info, newer_than):
    body = _get(t, 'https://downloads.mariadb.org/rest-api/mariadb/')
    if body is None:
        raise LookupError('downloads.mariadb.org could not be reached from the server.')
    try:
        rel = json.loads(body).get('major_releases') or []
    except ValueError:
        raise LookupError('downloads.mariadb.org answered with something unexpected.')
    found = [r.get('release_id') for r in rel if str(r.get('release_status', '')).lower() == 'stable' and re.fullmatch(r'\d+\.\d+', str(r.get('release_id', '')))]
    return sorted(set(found), key=lambda v: [int(x) for x in v.split('.')]), 'downloads.mariadb.org'


def published(t, server_name, engine, info, current, force=False):
    """{'versions': [...] newer than `current` (major: 16, or series: '8.4'), 'source', 'at', 'error'} - kept a day."""
    key = f'{server_name}|{engine}|{info.get("id")}|{info.get("version")}'
    with _lock:
        kept = _load().get(key)
    now = time.time()
    if kept and not force and now - kept.get('at', 0) < (HOUR if kept.get('error') else DAY):
        found = kept
    else:
        found = {'at': now, 'versions': [], 'source': None, 'error': None}
        try:
            if engine == 'postgresql':
                cur = int(str(current or '0').split('.')[0] or 0)
                found['versions'], found['source'] = _postgresql(t, info, cur)
            elif engine == 'mariadb':
                found['versions'], found['source'] = _mariadb(t, info, current)
            else:
                found['versions'], found['source'] = _mysql(t, info, current)
        except LookupError as exc:
            found['error'] = str(exc)
        except Exception as exc:  # noqa: BLE001 - only a hint: never breaks the version check
            found['error'] = f'The published versions could not be read: {exc}'[:300]
        with _lock:
            data = _load()
            data[key] = found
            _save(data)
    return {**found, 'versions': [v for v in found.get('versions') or [] if _newer(engine, v, current)]}


def kept(server_name, engine, info, current):
    """What the last "Check for updates" found for this server (nothing is fetched), or None."""
    key = f'{server_name}|{engine}|{info.get("id")}|{info.get("version")}'
    with _lock:
        found = _load().get(key)
    if not found:
        return None
    return {**found, 'versions': [v for v in found.get('versions') or [] if _newer(engine, v, current)]}


def _newer(engine, v, current):
    nums = lambda x: [int(n) for n in re.findall(r'\d+', str(x))]  # noqa: E731
    if engine == 'postgresql':
        return nums(v)[:1] > nums(current)[:1]
    return nums(v)[:2] > nums(current)[:2]


def forget(server_name):
    with _lock:
        data = _load()
        for k in [k for k in data if k.split('|', 1)[0] == server_name]:
            data.pop(k)
        _save(data)
