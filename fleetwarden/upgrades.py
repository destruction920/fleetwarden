"""
Database upgrades: what is running, what is installed, what the server's own package repositories offer.

The advisor and refreshing the package lists only read (a refresh changes nothing but the package manager's own
lists). The pre-check reads too. The minor update installs the database's own packages, only from repositories the
server already uses, restarts the database and proves the new version runs; when anything fails it puts the
previous packages back and starts the database again.

Package managers: apt (Debian, Ubuntu), dnf / yum / microdnf (RHEL, Oracle Linux, Rocky, Alma, Fedora).
"""
import re
import time

from . import ops
from .transport.base import quote

# the server package of each engine, by package family: the package whose version is the server's version
_SERVER_PACKAGES = {
    'postgresql': {'deb': [r'^postgresql-(\d+)$'], 'rpm': [r'^postgresql(\d+)-server$', r'^postgresql-server$']},
    # MySQL: Oracle's packages; Debian/Ubuntu; RHEL/Rocky/Alma; Fedora (mysql8.0-server, older community-mysql-server)
    'mysql': {'deb': [r'^mysql-community-server$', r'^mysql-server(-core)?(-\d.*)?$'],
              'rpm': [r'^mysql-community-server(-minimal)?$', r'^mysql-server$', r'^mysql[\d.]+-server$', r'^community-mysql-server$']},
    # MariaDB: MariaDB's packages; Debian/Ubuntu; RHEL & Fedora (mariadb-server, mariadb10.11-server);
    # Amazon Linux 2023 (mariadb105-server); SUSE (the server package is called just "mariadb")
    'mariadb': {'deb': [r'^mariadb-server$', r'^mariadb-server-core$'],
                'rpm': [r'^MariaDB-server$', r'^mariadb-server$', r'^mariadb[\d.]+-server$', r'^mariadb$']},
}
_PATTERNS = {'postgresql': 'postgresql*', 'mysql': 'mysql* community-mysql*', 'mariadb': 'mariadb* MariaDB*'}


def _os(t):
    r = t.run('. /etc/os-release 2>/dev/null; echo "os|$ID|$VERSION_ID|$PRETTY_NAME"; '
              'for p in dnf yum microdnf apt-get zypper; do command -v $p >/dev/null 2>&1 && echo "pm|$p"; done', timeout=20)
    info = {'id': '', 'version': '', 'name': '', 'managers': []}
    for line in r.out.splitlines():
        parts = line.strip().split('|')
        if parts[0] == 'os' and len(parts) >= 4:
            info.update(id=parts[1], version=parts[2], name=parts[3])
        elif parts[0] == 'pm' and len(parts) == 2:
            info['managers'].append(parts[1])
    m = info['managers']
    info['manager'] = 'apt' if 'apt-get' in m else 'zypper' if 'zypper' in m else 'dnf' if 'dnf' in m else 'yum' if 'yum' in m else 'microdnf' if 'microdnf' in m else ''
    info['kind'] = 'deb' if info['manager'] == 'apt' else 'rpm' if info['manager'] else ''
    return info


def _installed(t, engine, kind):
    """[{'name', 'version'}] of the engine's installed packages."""
    pats = _PATTERNS[engine]
    if kind == 'deb':
        r = t.run(f"dpkg-query -W -f='${{Package}}|${{Version}}|${{db:Status-Status}}\\n' {pats} 2>/dev/null", timeout=30)
        rows = [line.split('|') for line in r.out.splitlines() if line.count('|') == 2]
        return [{'name': n, 'version': v} for n, v, st in rows if st.strip() == 'installed' and v]
    r = t.run("rpm -qa --qf '%{NAME}|%{VERSION}-%{RELEASE}\\n' 2>/dev/null", timeout=30)
    globs = [re.compile('^' + p.replace('*', '.*') + '$', re.I) for p in pats.split()]
    return [{'name': n, 'version': v} for n, v in (line.split('|', 1) for line in r.out.splitlines() if '|' in line) if any(g.match(n) for g in globs)]


def _server_package(engine, kind, installed, running_major):
    """The installed package that IS the running server (for PostgreSQL: the one of the running major version)."""
    for pattern in _SERVER_PACKAGES[engine].get(kind, []):
        rx = re.compile(pattern)
        hits = [p for p in installed if rx.match(p['name'])]
        if engine == 'postgresql' and running_major:
            same = [p for p in hits if (rx.match(p['name']).groups() or [None])[0] in (running_major, None)]
            hits = same or hits
        if hits:
            return hits[0]
    return None


def _candidate(t, info, package):
    """The newest version of `package` the configured repositories offer (from the lists the server has now)."""
    m = info['manager']
    if m == 'apt':
        r = t.run(f'apt-cache policy {quote(package)} 2>/dev/null', timeout=60)
        c = re.search(r'Candidate:\s*(\S+)', r.out)
        return c.group(1) if c and c.group(1) != '(none)' else None
    if m in ('dnf', 'yum'):
        r = t.run(_dnf_list(m, quote(package)), timeout=240)
    elif m == 'microdnf':
        r = t.run(f'microdnf repoquery {quote(package)} 2>/dev/null', timeout=180)
    elif m == 'zypper':
        versions = _zypper_versions(t, package)
        return sorted(set(versions), key=_vkey)[-1] if versions else None
    else:
        return None
    versions = _versions_in(package, r.out)
    return sorted(set(versions), key=_vkey)[-1] if versions else None


def _dnf_list(m, what):
    """Installed and available versions, from the package lists the system already has. A refresh runs as root and
    fills the system cache (/var/cache/dnf); the login user's own dnf would look in its own, empty cache, so read
    the system one first. Only when there is none does dnf fetch the lists itself."""
    # The system cache was verified by root when it was refreshed; a repository that also signs its metadata
    # (repo_gpgcheck, e.g. PGDG) would make dnf ask an ordinary user to import the key: reading needs no new check.
    # --assumeno: never wait for an answer.
    # dnf5 (Fedora 41+) takes --showduplicates only after the command; dnf 4 and yum take it there too.
    read = f'{m} -q --cacheonly --assumeno --setopt=*.repo_gpgcheck=0'
    return (f'{read} --setopt=cachedir=/var/cache/dnf list --showduplicates {what} </dev/null 2>/dev/null'
            f' || {read} --setopt=cachedir=/var/cache/libdnf5 list --showduplicates {what} </dev/null 2>/dev/null'
            f' || {read} list --showduplicates {what} </dev/null 2>/dev/null'
            f' || {m} -q --assumeno list --showduplicates {what} </dev/null 2>/dev/null')


_ARCH = re.compile(r'\.(x86_64|aarch64|noarch|i[3-6]86|ppc64le|s390x|armv7hl)$')


def _versions_in(package, out):
    """Versions of `package` in dnf / yum list or microdnf repoquery output. microdnf prints name-version.arch:
    the architecture is not part of the version (8.4.13-1.el9.x86_64 is 8.4.13-1.el9)."""
    found = re.findall(re.escape(package) + r'[.-](?:\S*\s+)?(?:\d+:)?(\d[\w.+~-]*)', out)
    return [_ARCH.sub('', v) for v in found]


def _vkey(v):
    """Sort key of a package version: the numbers in order, release included (16.16-2PGDG.rhel8.10 > 16.16-1PGDG...,
    8.4.13 > 8.4.9). Letters only separate numbers; the epoch (1:) is ignored."""
    return [int(x) for x in re.findall(r'\d+', re.sub(r'^\d+:', '', v or ''))][:8]


def _majors_available(t, engine, info):
    """Major versions of PostgreSQL the repositories offer (MySQL / MariaDB: the series the repository is for)."""
    m = info['manager']
    if engine == 'postgresql':
        if m == 'apt':
            out = t.run("apt-cache search --names-only '^postgresql-[0-9]+$' 2>/dev/null", timeout=60).out
            return sorted({int(x) for x in re.findall(r'^postgresql-(\d+)\s', out, re.M)})
        if m in ('dnf', 'yum'):
            out = t.run(_dnf_list(m, "'postgresql*-server'"), timeout=240).out
            return sorted({int(x) for x in re.findall(r'^postgresql(\d+)-server', out, re.M)})
        if m == 'zypper':
            out = t.run("zypper --no-refresh --non-interactive -q search 'postgresql*-server' 2>/dev/null", timeout=240).out
            return sorted({int(x) for x in re.findall(r'\|\s*postgresql(\d+)-server\s*\|', out)})
        return []
    # MySQL / MariaDB: the series written in the repository definition (one series per repository)
    out = t.run('cat /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources /etc/yum.repos.d/*.repo /etc/zypp/repos.d/*.repo 2>/dev/null', timeout=20).out
    if engine == 'mariadb':
        found = re.findall(r'mariadb[^\s]*?/(?:repo/)?(\d+\.\d+)', out, re.I)
    else:
        found = re.findall(r'mysql-(\d+\.\d+)(?:-lts)?-community', out, re.I) + re.findall(r'mysql-(\d+\.\d+)', out, re.I)
    return sorted(set(found), key=_vkey)


def _majors_installed(t, engine):
    if engine != 'postgresql':
        return []
    r = t.run('ls -d /usr/pgsql-*/bin/pg_ctl /usr/lib/postgresql/*/bin/pg_ctl /usr/lib/postgresql[0-9]*/bin/pg_ctl 2>/dev/null', timeout=20)
    return sorted({int(m) for m in re.findall(r'/(?:pgsql-|postgresql/|postgresql)(\d+)/bin/pg_ctl', r.out)})


ADVISOR_SCHEMA = 4
_MYSQL_LTS = ('8.4',)       # MySQL long-term support series: in-place downgrades within the series are supported          # what advisor() returns; a kept answer of another schema is read again


def _major(engine, version):
    """16.4 -> 16 (PostgreSQL 10+), 9.6.24 -> 9.6, 8.0.36 -> 8.0 (MySQL / MariaDB: the series)."""
    parts = re.findall(r'\d+', version or '')
    if not parts:
        return ''
    if engine == 'postgresql':
        return parts[0] if int(parts[0]) >= 10 or len(parts) < 2 else f'{parts[0]}.{parts[1]}'
    return '.'.join(parts[:2])


def _not_older(running, candidate):
    """An update never goes below what runs (16.16 is not an update for a database running 17.11). The same version
    in a newer build (16.16-1 -> 16.16-2) is an update."""
    if not running or not re.match(r'^\d+\.\d+', running):
        return True
    return _vkey(_upstream(candidate)) >= _vkey(running)


class _ReadOnce:
    """The same read-only command asked twice in one look (the newest build and the earlier builds both come from
    one package list) runs once: each package manager call takes seconds."""
    def __init__(self, t):
        self._t, self._seen = t, {}

    def run(self, command, timeout=60, **kw):
        if kw:
            return self._t.run(command, timeout=timeout, **kw)
        if command not in self._seen:
            self._seen[command] = self._t.run(command, timeout=timeout)
        return self._seen[command]

    def __getattr__(self, name):
        return getattr(self._t, name)


def _pg_repo_sections(t, m):
    """PGDG on RHEL-type servers: {major: enabled} for every pgdgN repository defined on the server (also switched off)."""
    try:
        r = t.run(f'{m} -q --cacheonly repolist --all 2>/dev/null || {m} -q repolist --all 2>/dev/null', timeout=60)
    except ops.TransportError:
        return {}
    out = {}
    for line in r.out.splitlines():
        mm = re.match(r'^\s*pgdg(\d+)\s.*\b(enabled|disabled)\b', line)
        if mm:
            out[int(mm.group(1))] = mm.group(2) == 'enabled'
    return out


def _lists_state(t, info):
    """When the package lists on the server were last downloaded (seconds since 1970, or None), and the enabled
    repositories. Two servers that offer different versions usually differ here (old lists, a repository off)."""
    m = info['manager']
    if m == 'apt':
        when = "stat -c %Y /var/lib/apt/lists/partial /var/lib/apt/lists 2>/dev/null | sort -n | tail -n 1"
        repos = "grep -rhoE '^deb(-src)? +(\\[[^]]*\\] +)?[^ ]+ +[^ ]+' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null; grep -rhE '^(URIs|Suites):' /etc/apt/sources.list.d/*.sources 2>/dev/null"
    elif m in ('dnf', 'yum', 'microdnf'):
        when = "find /var/cache/dnf /var/cache/libdnf5 /var/cache/yum -maxdepth 3 -name 'repomd.xml' -printf '%T@\\n' 2>/dev/null | sort -n | tail -n 1"
        repos = f"{m} -q --cacheonly repolist --enabled 2>/dev/null || {m} -q repolist 2>/dev/null"
    elif m == 'zypper':
        when = "find /var/cache/zypp/raw -maxdepth 3 -name 'repomd.xml' -printf '%T@\\n' 2>/dev/null | sort -n | tail -n 1"
        repos = "zypper --no-refresh -q lr -E 2>/dev/null"
    else:
        return None, []
    try:
        w = t.run(when, timeout=20).out.strip().split('\n')[-1].strip()
        at = float(w) if w else None
        r = t.run(repos, timeout=60).out
    except ops.TransportError:
        return None, []
    names = []
    for line in r.splitlines():
        line = line.strip()
        if not line or line.lower().startswith(('repo id', 'repo name', '#', '---', 'alias')):
            continue
        if m == 'zypper':
            parts = [p.strip() for p in line.split('|')]
            name = parts[1] if len(parts) > 2 else ''
        else:
            name = line.split()[0] if m != 'apt' else line
        if name and name not in names:
            names.append(name[:120])
    return at, names[:60]


def advisor(t, ctx, known_version):
    """What the upgrades page shows. Reads only."""
    t = _ReadOnce(t)
    engine = ctx.profile['id']
    info = _os(t)
    major = (known_version or '').split('.')[0] if engine == 'postgresql' else '.'.join((known_version or '').split('.')[:2])
    out = {'schema': ADVISOR_SCHEMA, 'os': info['name'] or info['id'], 'manager': info['manager'], 'running': known_version, 'engine': engine,
           'installed': [], 'server_package': None, 'candidate': None, 'minor': None,
           'majors_installed': [], 'majors_available': [], 'older': [], 'notes': []}
    try:                                                     # the exact version (16.4), not only the major one
        now = running_version(t, ctx)
    except (ops.OpError, ops.TransportError) as exc:
        now = None
        if 'answered by another cluster' in str(getattr(exc, 'text', exc)):
            out['notes'].append(str(getattr(exc, 'text', exc)))
            out['other_cluster'] = True
    # this entry is the version it was saved as: what is shown is about that version's packages, also when the
    # database answering on its port runs another one (two clusters on one machine, or an upgrade made by hand)
    if now and known_version and _major(engine, now) != _major(engine, known_version):
        out['notes'].append(f'This entry is saved as {ctx.profile["name"]} {known_version}, but the database answering on its port runs {now}. '
                            f'Shown here: the packages of {known_version}. If this entry should be the {_major(engine, now)} cluster, '
                            'save that version (Overview) or point the entry at the right cluster (Properties: port, data folder).')
        out['other_running'] = now
    elif now:
        out['running'] = now
    if not major and now:                    # no version saved yet: compare with the one running
        major = now.split('.')[0] if engine == 'postgresql' else '.'.join(now.split('.')[:2])
    if not info['manager']:
        out['notes'].append('No package manager the portal knows (apt, dnf, yum, microdnf, zypper) was found on this server.')
        return out
    out['installed'] = _installed(t, engine, info['kind'])
    pkg = _server_package(engine, info['kind'], out['installed'], major)
    if not pkg:
        out['notes'].append('The database was not installed from packages the portal recognises (it may have been built or unpacked by hand), '
                            'so package upgrades are not offered.')
        return out
    out['server_package'] = pkg
    cand = _candidate(t, info, pkg['name'])
    try:
        offered = _offered(t, info, pkg['name'])
    except (ops.OpError, ops.TransportError):
        offered = []
    # MySQL / MariaDB: one package name for every series (mariadb-server 10.11 and 11.4). With two repositories (the
    # distribution's and the vendor's) the newest offered can be ANOTHER series: that is a major upgrade, never an
    # update. The update stays in the installed series, installed at exactly that build.
    series = _major(engine, _upstream(pkg['version'])) if engine != 'postgresql' else ''
    other_series = []
    if series:
        other_series = sorted({_major(engine, _upstream(v)) for v in offered + ([cand] if cand else [])
                               if _major(engine, _upstream(v)) != series and _vkey(_upstream(v)) > _vkey(series)}, key=_vkey)
        if cand and _major(engine, _upstream(cand)) != series:
            same = [v for v in offered if _major(engine, _upstream(v)) == series]
            out['notes'].append(f'The repositories also offer {ctx.profile["name"]} {", ".join(other_series)}: that is a major upgrade, '
                                f'not an update. Updates stay in {series}.')
            cand = max(same, key=_vkey) if same else None
            out['pinned'] = True
    out['candidate'] = cand
    if cand is None:
        out['notes'].append('The package lists on the server are empty or out of date: refresh them to see what is available.')
    elif _vkey(cand) > _vkey(pkg['version']) and _not_older(out['running'], cand):
        out['minor'] = {'from': pkg['version'], 'to': cand, 'package': pkg['name']}
    # earlier builds still offered (same series): what a downgrade can go back to
    out['older'] = sorted({v for v in offered if _vkey(v) < _vkey(pkg['version']) and (not series or _major(engine, _upstream(v)) == series)},
                          key=_vkey, reverse=True)[:20]
    out['majors_installed'] = _majors_installed(t, engine)
    out['lists_at'], out['repos'] = _lists_state(t, info)
    # read-only checks that explain a missing version: lists too old, a PostgreSQL version set up but switched off
    if out['lists_at'] and time.time() - out['lists_at'] > 7 * 86400:
        days = int((time.time() - out['lists_at']) / 86400)
        out['notes'].append(f'The package lists on this server are {days} days old, so newer versions may not show. Refresh them (Refresh package lists).')
    if engine == 'postgresql' and info['manager'] in ('dnf', 'yum', 'microdnf'):
        out['pg_repos'] = _pg_repo_sections(t, info['manager'])
        off = sorted(v for v, on in out['pg_repos'].items() if not on and major.isdigit() and v > int(major))
        if off:
            out['notes'].append(f'PostgreSQL {", ".join(map(str, off))} is set up on this server but switched off, so it is not offered. '
                                f'Switch it on (as root): ' + '; '.join(f'dnf config-manager --enable pgdg{v}' for v in off) + ', then refresh the package lists.')
    out['os_version'] = info.get('version') or ''
    avail = _majors_available(t, engine, info)
    if engine == 'postgresql':
        out['majors_available'] = [v for v in avail if major.isdigit() and v > int(major)]
    else:
        out['majors_available'] = sorted({v for v in list(avail) + other_series if _vkey(v) > _vkey(series or major)}, key=_vkey)
    # what "Check for updates" last found on the makers' own sites (nothing is fetched here): newer stable versions
    # this server's package sources do not offer yet
    from . import upstream
    pub = upstream.kept(ctx.server['name'], engine, info, (series or major) if engine != 'postgresql' else major)
    out['published'] = pub
    have = {str(v) for v in out['majors_available']}
    out['majors_new'] = [v for v in (pub or {}).get('versions') or [] if str(v) not in have]
    return out


def refresh_lists(t, ctx, log):
    """Downloads the package lists from the server's configured repositories (root or sudo). Changes nothing else."""
    info = _os(t)
    # </dev/null: a question (e.g. "import this key?") gets "no" at once and shows as an error, never waits
    cmd = {'apt': 'apt-get update </dev/null', 'dnf': 'dnf -q makecache </dev/null', 'yum': 'yum -q makecache </dev/null', 'microdnf': 'microdnf makecache </dev/null',
           'zypper': 'zypper --non-interactive --gpg-auto-import-keys refresh'}.get(info['manager'])
    if not cmd:
        raise ops.OpError('No package manager the portal knows was found on this server.')
    if not ops._has_root(ctx):
        raise ops.OpError('Refreshing the package lists needs root: save the root password, or use sudo (Properties, Permissions).')
    log(f'Running: {cmd} (as root)')
    # umask 022: the lists stay readable for the login account (the version check reads them without root); a
    # root shell with umask 077 would leave them unreadable and the check would find no versions at all
    r = ctx.as_root(t, 'umask 022; ' + cmd, timeout=600)
    for line in [x for x in (r.text or '').splitlines() if x.strip()][-40:]:
        log(line.strip())
    if r.rc != 0:
        raise ops.OpError((r.text or '').strip()[-800:] or f'{cmd} failed (exit code {r.rc}).')
    log('Package lists refreshed.')


# ------------------------------------------------------------------ pre-check (reads only)
def running_version(t, ctx):
    """The exact version the running server reports (16.4, 8.4.3, 11.8.2)."""
    # with its data folder: the database answering on this entry's port must be this entry's cluster
    sql = ("SELECT current_setting('server_version'), current_setting('data_directory')" if ctx.profile['family'] == 'postgresql'
           else 'SELECT VERSION(), @@datadir')
    row = (ops._rows(t, ctx, sql, timeout=20) or [['', '']])[0]
    other = ops.other_cluster(t, ctx, row[1] if len(row) > 1 else '', row[0])
    if other:
        raise ops.OpError(other)
    raw = row[0]
    m = re.match(r'(\d+(?:\.\d+)+)', raw.strip())
    return m.group(1) if m else raw.strip()


def _engine_packages(info, engine, installed, major):
    """The installed packages that belong to the running server (all of them move together in a minor update)."""
    if engine == 'postgresql':
        rx = re.compile(rf'^postgresql-?{re.escape(major)}(-|$)|^postgresql-(client-)?{re.escape(major)}$') if major else None
        versioned = [p for p in installed if rx and rx.search(p['name'])]
        if versioned:
            return versioned
        # one PostgreSQL per system, without the major in the name (Fedora, RHEL AppStream): postgresql, -server, -libs...
        return [p for p in installed if re.match(r'^postgresql(-(server|contrib|libs|private-libs|upgrade))?$', p['name'])]
    return [p for p in installed if not re.search(r'(-debuginfo|-devel|-test|-bench)$', p['name'])]


def _offered(t, info, package):
    """Every version of a package the repositories offer (from the lists the server has)."""
    m = info['manager']
    if m == 'apt':
        out = t.run(f'apt-cache madison {quote(package)} 2>/dev/null', timeout=60).out
        return [line.split('|')[1].strip() for line in out.splitlines() if line.count('|') >= 2]
    if m in ('dnf', 'yum'):
        out = t.run(_dnf_list(m, quote(package)), timeout=240).out
    elif m == 'microdnf':
        out = t.run(f'microdnf repoquery {quote(package)} 2>/dev/null', timeout=240).out
    elif m == 'zypper':
        return _zypper_versions(t, package)
    else:
        return []
    return _versions_in(package, out)


def _zypper_versions(t, package):
    """SUSE: every version of a package in the configured repositories (zypper search, from the lists it has)."""
    out = t.run(f'zypper --no-refresh --non-interactive -q search -s --match-exact {quote(package)} 2>/dev/null', timeout=240).out
    found = []
    for line in out.splitlines():
        cols = [c.strip() for c in line.split('|')]
        if len(cols) >= 5 and cols[1] == package and re.match(r'\d', cols[3]):
            found.append(cols[3])
    return found


def _same_version(a, b):
    return re.sub(r'^\d+:', '', a or '') == re.sub(r'^\d+:', '', b or '')


def _upstream(v):
    """The engine's own version inside a package version: 16.16-2PGDG.rhel8.10 -> 16.16, 1:10.11.19-0+deb12u1 -> 10.11.19."""
    return re.sub(r'^\d+:', '', v or '').split('-')[0].split('+')[0].split('~')[0]


def _prove_new_build(t, ctx, plan, before, after, target, log):
    """After the restart: the database must run the build that was installed. A new build of the SAME version
    (16.16-1 -> 16.16-2: the distribution rebuilt the package, e.g. with a security patch) reports the same number,
    so there the packages must have changed and the restart (already proven) loaded them."""
    if after != before:
        return
    if _upstream(target) != before:
        raise ops.OpError(f'The database still runs {after} after the restart.')
    now = {p['name']: p['version'] for p in _installed(t, ctx.profile['id'], _os(t)['kind'])}
    if all(_same_version(now.get(p['name']), p['version']) for p in plan['packages']):
        raise ops.OpError(f'The packages did not change: the database still runs the build it had ({before}).')
    log(f'{target} is a new build of the same version {before} (the package was rebuilt): the restart loaded it.')


def precheck(t, ctx, kind, target, version, backup_dir=None):
    """What has to be true before an upgrade, checked without changing anything.
    -> {'ok', 'checks': [{'name', 'ok', 'detail', 'blocking'}], 'plan': {...}}"""
    engine = ctx.profile['id']
    checks = []

    def add(name, ok, detail, blocking=True):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail, 'blocking': blocking})
    adv = advisor(t, ctx, version)
    info = _os(t)
    plan = {'kind': kind, 'manager': adv['manager'], 'packages': [], 'from': None, 'to': None, 'rollback': None}
    add('Package manager', adv['manager'], f'{adv["manager"]} on {adv["os"]}' if adv['manager'] else 'No package manager the portal knows (apt, dnf, yum, microdnf).')
    add('Root rights', ops._has_root(ctx), 'The portal installs packages as root (root password or sudo).' if ops._has_root(ctx)
        else 'Installing packages needs root: save the root password, or use sudo (Properties, Permissions).')
    pkg = adv['server_package']
    add('Installed from packages', pkg, f'{pkg["name"]} {pkg["version"]}' if pkg else 'The database was not installed from packages the portal recognises.')
    try:
        now = running_version(t, ctx)
        if version and _major(engine, now) != _major(engine, version):
            add('Database running', False, f'The database answering on this entry\'s port runs {now}, not this entry\'s {version}: '
                'it is another cluster, or the entry\'s version is out of date (Overview).')
            now = None
        else:
            add('Database running', True, f'{ctx.profile["name"]} {now} answers.')
    except (ops.OpError, ops.TransportError) as exc:
        now = None
        add('Database running', False, f'The database must run, so the new version can be proven afterwards ({getattr(exc, "text", exc)}).')
    plan['from'] = now
    if kind == 'minor':
        if not pkg:
            add('Newer build available', False, 'Unknown: the database was not installed from packages.')
        elif adv['candidate'] is None:
            add('Newer build available', False, 'The package lists are empty or out of date: refresh them first.')
        elif not adv['minor']:
            add('Newer build available', False, f'Already up to date ({pkg["version"]}) with what the repositories offer.')
        else:
            add('Newer build available', True, f'{pkg["version"]} → {adv["minor"]["to"]}')
            plan['to'] = adv['minor']['to']
            plan['pinned'] = bool(adv.get('pinned'))
        major = (version or now or '').split('.')[0] if engine == 'postgresql' else ''
        plan['packages'] = [{'name': p['name'], 'version': p['version']} for p in _engine_packages(info, engine, adv['installed'], major)]
        if pkg:
            offered = _offered(t, info, pkg['name'])
            back = any(_same_version(v, pkg['version']) for v in offered)
            plan['rollback'] = 'packages' if back else 'backup'
            add('Way back if it fails', True,
                f'The repositories still offer {pkg["version"]}: if the update fails, the portal reinstalls it and starts the database again.' if back
                else f'The repositories no longer offer {pkg["version"]}: if the update fails, the database can only be restored from a backup. Take one first.',
                blocking=False)
        r = t.run('df -Pk /var/cache 2>/dev/null | tail -n 1', timeout=20).out.split()
        free = int(r[3]) // 1024 if len(r) >= 4 and r[3].isdigit() else None
        add('Free disk space', free is None or free >= 300, f'{free} MB free for downloading packages.' if free is not None else 'Could not be read.', blocking=free is not None)
    elif kind == 'downgrade':
        older = adv.get('older') or []
        add('Earlier build offered', bool(target) and any(_same_version(v, target) for v in older),
            f'{target} is offered by the repositories this server uses.' if target and any(_same_version(v, target) for v in older)
            else f'{target or "No build"} is not offered (earlier builds offered: {", ".join(older[:5]) or "none"}).')
        plan['to'] = target
        major = (version or now or '').split('.')[0] if engine == 'postgresql' else ''
        plan['packages'] = [{'name': p['name'], 'version': p['version']} for p in _engine_packages(info, engine, adv['installed'], major)]
        if pkg:
            back = any(_same_version(v, pkg['version']) for v in _offered(t, info, pkg['name']))
            plan['rollback'] = 'packages' if back else 'backup'
            add('Way back if it fails', True, f'{pkg["version"]} is still offered: if the downgrade fails, the portal reinstalls it and starts the database again.'
                if back else f'{pkg["version"]} is no longer offered: if the downgrade fails, the database can only be restored from a backup.', blocking=False)
        if engine == 'mysql':
            # Oracle supports going back only within an LTS series (8.4): a newer 8.0 / innovation build upgrades the data
            # dictionary when it starts, and the earlier build then cannot start on it
            series = _major('mysql', now or version or '')
            add('Downgrade supported', series in _MYSQL_LTS,
                f'MySQL {series} is a long-term support series: going back to an earlier {series} build is supported.' if series in _MYSQL_LTS
                else f'MySQL {series or ""} cannot go back to an earlier build in place (the newer server already upgraded the data dictionary). '
                     'Restore a backup taken on the earlier build instead.')
        else:
            add('Same data format', True, 'Builds of the same major version share the data format: going back needs no conversion. '
                'Read the release notes of the builds in between in case one asks for an extra step (rare).', blocking=False)
    else:
        offered = [str(v) for v in adv['majors_available']]
        add('Target version offered', str(target) in offered,
            f'{ctx.profile["name"]} {target} is offered by the repositories this server uses.' if str(target) in offered
            else f'{ctx.profile["name"]} {target} is not offered by the repositories this server uses (offered: {", ".join(offered) or "none"}).')
        plan['to'] = str(target)
        if engine == 'postgresql':
            data_dir, _ = ops._paths(t, ctx)
            try:
                used = int((ctx.as_service(t, f'du -sk {quote(data_dir)} 2>/dev/null | cut -f1', timeout=300).out.strip() or '0'))
                df = t.run(f'df -Pk {quote(data_dir.rsplit("/", 2)[0] or "/")} | tail -n 1', timeout=20).out.split()
                free = int(df[3]) if len(df) >= 4 and df[3].isdigit() else 0
                add('Free disk space (copy method)', free > used * 1.1, f'Data {used // 1024} MB, free {free // 1024} MB next to it. '
                    'The copy method needs room for a second copy; the link method needs almost none.', blocking=False)
            except (ops.OpError, ops.TransportError, ValueError):
                add('Free disk space (copy method)', False, 'Could not be read.', blocking=False)
            try:
                exts = [r[0] for r in ops._rows(t, ctx, "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1")]
            except ops.OpError:
                exts = []
            add('Extensions', True, ('Installed in the default database: ' + ', '.join(exts) + f'. Each needs its package for {target} too.') if exts
                else 'No extensions besides plpgsql in the default database.', blocking=False)
        add('Backup first', True, 'A full backup of every database is taken before the upgrade starts (required for a major upgrade).', blocking=False)
    if backup_dir == '':
        add('Space for the backup', False, 'No backup folder is chosen yet: choose one (Fleet settings, or the Backups page), or upgrade without the backup.')
    elif backup_dir is not None:                    # a backup of every database is taken first: is there room for it?
        from . import backups
        import shutil
        try:
            size = backups._size(t, ctx, None)
            free = shutil.disk_usage(backup_dir).free
            enough = not size or free >= size * 0.5
            add('Space for the backup', enough, f'{backups._human(free)} free in {backup_dir}; the databases are about {backups._human(size)} '
                '(a compressed backup is usually much smaller).' + ('' if enough else ' Free some space, choose another backup folder, '
                'or upgrade without the backup.'))
        except (OSError, ops.OpError, ops.TransportError) as exc:
            add('Space for the backup', False, f'Could not be checked: {getattr(exc, "text", None) or exc}')
    ok = all(c['ok'] for c in checks if c['blocking'])
    return {'ok': ok, 'checks': checks, 'plan': plan}


# ------------------------------------------------------------------ minor update (changes the server)
def _install_cmd(m, packages):
    names = ' '.join(quote(p) for p in packages)
    if m == 'apt':
        return ('DEBIAN_FRONTEND=noninteractive apt-get install -y -q --only-upgrade '
                '-o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef ' + names)
    if m in ('dnf', 'yum'):
        return f'{m} -y -q upgrade {names}'
    if m == 'zypper':
        return f'zypper --non-interactive --no-refresh update {names}'
    return f'microdnf -y upgrade {names}'


def _reinstall_cmd(m, packages):
    """Puts exact earlier versions back: [{'name', 'version'}]."""
    if m == 'apt':
        return ('DEBIAN_FRONTEND=noninteractive apt-get install -y -q --allow-downgrades '
                '-o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef '
                + ' '.join(quote(f'{p["name"]}={p["version"]}') for p in packages))
    if m == 'zypper':                                # zypper: name=version, --oldpackage allows going down
        return 'zypper --non-interactive --no-refresh install --oldpackage ' + ' '.join(quote(f'{p["name"]}={p["version"]}') for p in packages)
    names = ' '.join(quote(f'{p["name"]}-{re.sub(r"^[0-9]+:", "", p["version"])}') for p in packages)
    if m in ('dnf', 'yum'):
        return f'{m} -y -q downgrade {names}'
    return f'microdnf -y install {names}'          # microdnf has no "downgrade": installing an exact older build does it


def _as_root_logged(t, ctx, cmd, log, timeout=1800):
    """Runs a package-manager command as root; every line it prints goes to the operation's log as it comes."""
    log(f'Running: {cmd} (as root)')
    seen = []

    def line(text):
        seen.append(text)
        log('  ' + text.strip())
    r = ctx.as_root(t, cmd + ' 2>&1', timeout=timeout, on_output=line)
    if not seen:                                 # a connection that cannot show it live: all of it at the end
        for text in [x for x in (r.text or '').splitlines() if x.strip()][-200:]:
            log('  ' + text.strip())
    return r


def minor_update(t, ctx, version, log, pre=None):
    """Installs the newest build of the same major version, restarts the database and proves it runs the new
    version. On any failure: the previous packages are put back and the database started again.
    `pre`: the pre-check already made (and logged) for this run."""
    if pre is None:
        log('Checking what the update needs (reads only)...')
        pre = precheck(t, ctx, 'minor', None, version)
        for c in pre['checks']:
            log(f'Check - {c["name"]}: {"OK" if c["ok"] else "NOT OK"} - {c["detail"]}')
    if not pre['ok']:
        failed = [c for c in pre['checks'] if c['blocking'] and not c['ok']]
        raise ops.OpError('The pre-check failed: ' + '; '.join(f'{c["name"]}: {c["detail"]}' for c in failed))
    plan = pre['plan']
    before = plan['from']
    names = [p['name'] for p in plan['packages']]
    log(f'Updating {ctx.profile["name"]} {before} → {plan["to"]}: ' + ', '.join(names))
    if plan.get('pinned'):
        # another series is offered too: install exactly this build (a plain upgrade would take the other series)
        info = _os(t)
        moving = [{'name': p['name'], 'version': plan['to']} for p in plan['packages']
                  if any(_same_version(v, plan['to']) for v in _offered(t, info, p['name']))]
        cmd = _set_versions_cmd(plan['manager'], moving, down=False)
        log('Installing exactly ' + plan['to'] + ' (the repositories also offer another series)')
    else:
        cmd = _install_cmd(plan['manager'], names)
    try:
        r = _as_root_logged(t, ctx, cmd, log)
        if r.rc != 0:
            raise ops.OpError('The package manager failed (exit code %s): %s' % (r.rc, (r.text or '').strip()[-400:]))
        log('Restarting the database to use the new build')
        ops.control(t, ctx, 'restart', log)
        after = running_version(t, ctx)
        _prove_new_build(t, ctx, plan, before, after, plan['to'], log)
        log(f'Done: {ctx.profile["name"]} {before} → {after}' + (f' (build {plan["to"]}).' if after == before else '.'))
        return {'from': before, 'to': after}
    except (ops.OpError, ops.TransportError) as exc:
        reason = (getattr(exc, 'text', None) or str(exc)).strip()
        log(f'Failed: {reason}')
        if plan['rollback'] != 'packages':
            raise ops.OpError(f'{reason} The previous version is no longer offered by the repositories, so it could not be reinstalled: '
                              'restore from the backup if the database does not work.')
        log('Rolling back: reinstalling the previous packages')
        try:
            now_installed = {p['name']: p['version'] for p in _installed(t, ctx.profile['id'], _os(t)['kind'])}
            changed = [p for p in plan['packages'] if not _same_version(now_installed.get(p['name']), p['version'])]
            if changed:
                r = _as_root_logged(t, ctx, _reinstall_cmd(plan['manager'], changed), log)
                if r.rc != 0:
                    raise ops.OpError((r.text or '').strip()[-400:] or f'exit code {r.rc}')
            else:
                log('No package was changed: nothing to reinstall.')
            plan_now = ops.find_service_plan(t, ctx)
            ops.control(t, ctx, 'restart' if plan_now['pid'] else 'start', log)
            back = running_version(t, ctx)
        except (ops.OpError, ops.TransportError) as exc2:
            raise ops.OpError(f'{reason} Putting the previous version back also failed: {getattr(exc2, "text", None) or exc2}')
        raise ops.OpError(f'Rolled back: {reason} The previous packages were reinstalled and the database runs {back} again.')


def _set_versions_cmd(m, packages, down):
    """Installs exact versions [{'name', 'version'}] - lower ones (down) or higher ones (back up again)."""
    if m in ('apt', 'microdnf', 'zypper') or (m in ('dnf', 'yum') and down):
        return _reinstall_cmd(m, packages)
    names = ' '.join(quote(f'{p["name"]}-{re.sub(r"^[0-9]+:", "", p["version"])}') for p in packages)
    return f'{m} -y -q install {names}'                     # dnf / yum: installing an exact newer build upgrades to it


def downgrade(t, ctx, version, target, log, pre=None):
    """Puts an earlier build of the same major version back (the repositories must still offer it), restarts the
    database and proves it runs that build. On failure: the build it had is put back and the database started."""
    if pre is None:
        log('Checking what the downgrade needs (reads only)...')
        pre = precheck(t, ctx, 'downgrade', target, version)
        for c in pre['checks']:
            log(f'Check - {c["name"]}: {"OK" if c["ok"] else "NOT OK"} - {c["detail"]}')
    if not pre['ok']:
        failed = [c for c in pre['checks'] if c['blocking'] and not c['ok']]
        raise ops.OpError('The pre-check failed: ' + '; '.join(f'{c["name"]}: {c["detail"]}' for c in failed))
    plan = pre['plan']
    info = _os(t)
    before = plan['from']
    # every package of the server that is offered in exactly that build moves with it (the others stay)
    moving = [{'name': p['name'], 'version': target} for p in plan['packages']
              if any(_same_version(v, target) for v in _offered(t, info, p['name']))]
    if not moving:
        raise ops.OpError(f'No package of the server is offered in {target}.')
    log(f'Going back: {ctx.profile["name"]} {before} → {target}: ' + ', '.join(p['name'] for p in moving))
    try:
        r = _as_root_logged(t, ctx, _set_versions_cmd(plan['manager'], moving, down=True), log)
        if r.rc != 0:
            raise ops.OpError('The package manager failed (exit code %s): %s' % (r.rc, (r.text or '').strip()[-400:]))
        log('Restarting the database to use the earlier build')
        ops.control(t, ctx, 'restart', log)
        after = running_version(t, ctx)
        _prove_new_build(t, ctx, plan, before, after, target, log)
        log(f'Done: {ctx.profile["name"]} {before} → {after}' + (f' (build {target}).' if after == before else '.'))
        return {'from': before, 'to': after}
    except (ops.OpError, ops.TransportError) as exc:
        reason = (getattr(exc, 'text', None) or str(exc)).strip()
        log(f'Failed: {reason}')
        if plan['rollback'] != 'packages':
            raise ops.OpError(f'{reason} The build it had is no longer offered by the repositories, so it could not be reinstalled: '
                              'restore from the backup if the database does not work.')
        log('Rolling back: reinstalling the build it had')
        try:
            now_installed = {p['name']: p['version'] for p in _installed(t, ctx.profile['id'], info['kind'])}
            changed = [p for p in plan['packages'] if not _same_version(now_installed.get(p['name']), p['version'])]
            if changed:
                r = _as_root_logged(t, ctx, _set_versions_cmd(plan['manager'], changed, down=False), log)
                if r.rc != 0:
                    raise ops.OpError((r.text or '').strip()[-400:] or f'exit code {r.rc}')
            plan_now = ops.find_service_plan(t, ctx)
            ops.control(t, ctx, 'restart' if plan_now['pid'] else 'start', log)
            back = running_version(t, ctx)
        except (ops.OpError, ops.TransportError) as exc2:
            raise ops.OpError(f'{reason} Putting the build it had back also failed: {getattr(exc2, "text", None) or exc2}')
        raise ops.OpError(f'Rolled back: {reason} The build it had was reinstalled and the database runs {back} again.')
