"""
"Make PostgreSQL N available": the smallest change to a server's package sources that lets it be offered a newer
PostgreSQL major version. Nothing is installed or upgraded, nothing restarts; the database is not touched.

RHEL family (PGDG, dnf / yum):
  - pgdgN defined but switched off  -> that one line set to enabled=1 in its file (a copy of the file is kept);
  - pgdgN not defined at all        -> ONE new file /etc/yum.repos.d/fleetwarden-pgdgN.repo, a copy of the server's own
                                       newest pgdgM entry with M changed to N (same signing key, same address pattern);
  - already on                      -> only the package lists are refreshed.
Debian / Ubuntu with PGDG (apt): one repository carries every version, so only the lists are refreshed.
Anything else (no PGDG at all, SUSE): not changed by the portal; what to do is said instead.

Every change is checked afterwards (postgresqlN-server must be offered) and undone when it is not; an applied change
can be undone later (the copy is put back / the new file removed).
"""
import re

from . import ops, upgrades
from .transport.base import quote

REPO_DIR = '/etc/yum.repos.d'


def _sections(t):
    """{N: {'file', 'enabled', 'text'}} for every [pgdgN] section in the repository files."""
    r = t.run(f'grep -l "^\\[pgdg[0-9]*\\]" {REPO_DIR}/*.repo 2>/dev/null', timeout=20)
    out = {}
    for path in [x.strip() for x in r.out.splitlines() if x.strip()]:
        text = t.run(f'cat {quote(path)}', timeout=20).out
        for m in re.finditer(r'^\[pgdg(\d+)\][^\[]*', text, re.M):
            body = m.group(0)
            en = re.search(r'^\s*enabled\s*=\s*(\d)', body, re.M)
            out[int(m.group(1))] = {'file': path, 'enabled': (en is None or en.group(1) == '1'), 'text': body.rstrip() + '\n'}
    return out


def plan(t, ctx, target):
    """What would change to make PostgreSQL `target` offered. Reads only."""
    target = int(target)
    info = upgrades._os(t)
    m = info['manager']
    base = {'target': target, 'manager': m, 'possible': False, 'action': None, 'file': None, 'change': '', 'steps': []}
    if m in ('dnf', 'yum'):
        secs = _sections(t)
        if not secs:
            return {**base, 'reason': 'This server has no PostgreSQL (PGDG) repository: its PostgreSQL comes from the operating system, '
                                      'which offers one version only. Add PGDG first (download.postgresql.org, "Linux downloads").'}
        if target in secs and secs[target]['enabled']:
            return {**base, 'possible': True, 'action': 'refresh', 'steps': [f'PostgreSQL {target} is already set up and switched on.',
                                                                              'Refresh the package lists (downloads them; installs nothing).']}
        if target in secs:
            return {**base, 'possible': True, 'action': 'enable', 'file': secs[target]['file'],
                    'change': f'In {secs[target]["file"]}, section [pgdg{target}]: enabled=0 -> enabled=1',
                    'steps': [f'Keep a copy of {secs[target]["file"]}.', f'Switch on [pgdg{target}] (one line).', 'Refresh the package lists.',
                              f'Check that PostgreSQL {target} is now offered; if not, put the copy back.']}
        source = max(secs)
        if target <= source:
            return {**base, 'reason': f'PostgreSQL {target} is older than the versions this server already knows ({", ".join(map(str, sorted(secs)))}).'}
        text = secs[source]['text']
        new = re.sub(rf'(?<![\d.]){source}(?![\d])', str(target), text)       # [pgdg17] -> [pgdg18], /yum/17/ -> /yum/18/, "PostgreSQL 17" -> "18"
        new = re.sub(r'^\s*enabled\s*=\s*\d', 'enabled=1', new, flags=re.M)
        path = f'{REPO_DIR}/fleetwarden-pgdg{target}.repo'
        return {**base, 'possible': True, 'action': 'add', 'file': path, 'source': source,
                'change': f'New file {path} (a copy of your [pgdg{source}] entry with {source} changed to {target}):\n' +
                          f'# Added by FleetWarden: PostgreSQL {target} from PGDG. Remove this file to undo.\n' + new,
                'content': f'# Added by FleetWarden: PostgreSQL {target} from PGDG. Remove this file to undo.\n' + new,
                'steps': [f'Add {path} (one new file; no existing file changes).', 'Refresh the package lists.',
                          f'Check that PostgreSQL {target} is now offered; if not, remove the file again.']}
    if m == 'apt':
        has = t.run("grep -rlE 'apt\\.postgresql\\.org' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null", timeout=20).out.strip()
        if has:
            return {**base, 'possible': True, 'action': 'refresh', 'steps': ['PostgreSQL\'s own repository (PGDG) is set up; it carries every version.',
                                                                              'Refresh the package lists (downloads them; installs nothing).']}
        return {**base, 'reason': 'This server uses only the operating system\'s PostgreSQL, which offers one version. Add PostgreSQL\'s own '
                                  'repository (apt.postgresql.org) to get newer versions.'}
    return {**base, 'reason': f'The portal changes package sources only for PGDG on dnf/yum and apt servers (this one uses {m or "no known package manager"}).'}


def _offered(t, ctx, target):
    info = upgrades._os(t)
    if info['manager'] == 'apt':
        out = t.run(f"apt-cache policy postgresql-{int(target)} 2>/dev/null", timeout=60).out
        return bool(re.search(r'Candidate:\s*(?!\(none\))\S+', out))
    out = t.run(upgrades._dnf_list(info['manager'], f'postgresql{int(target)}-server'), timeout=240).out
    return f'postgresql{int(target)}-server' in out


def apply(t, ctx, target, log):
    """Makes the change the plan describes, checks it, and undoes it when the version is still not offered.
    -> {'action', 'file', 'backup', 'change'} (what undo needs)."""
    if not ops._has_root(ctx):
        raise ops.OpError('Changing package sources needs root: save the root password, or use sudo (Properties, Permissions).')
    p = plan(t, ctx, target)
    if not p['possible']:
        raise ops.OpError(p.get('reason') or 'Nothing can be changed here.')
    for step in p['steps']:
        log(f'Plan: {step}')
    backup = sha_before = None
    root = lambda tt, c, **k: ctx.as_root(tt, c, **k)  # noqa: E731
    if p['action'] == 'enable':
        from . import filecheck
        text = filecheck.read(t, root, p['file'])          # exact bytes, checksum proven
        # only the enabled line of [pgdgN] changes (checked on the server against the backup)
        new = re.sub(rf'(^\[pgdg{int(target)}\][^\[]*?^\s*enabled\s*=\s*)0', r'\g<1>1', text, count=1, flags=re.M | re.S)
        info = filecheck.replace(t, root, p['file'], new, lambda sign, line: re.match(r'^\s*enabled\s*=\s*[01]\s*$', line) is not None,
                                 log, describe=f'the enabled line of [pgdg{target}]')
        backup, sha_before = info['backup'], info['sha_before']
        log(f'Switched on: [pgdg{target}] in {p["file"]}')
    elif p['action'] == 'add':
        staged = ops._stage(t, p['content'].encode('utf-8'))
        try:
            r = ctx.as_root(t, f'install -m 0644 {quote(staged)} {quote(p["file"])}', timeout=30)
        finally:
            t.run('rm -f ' + quote(staged))
        if r.rc != 0:
            raise ops.OpError(r.text or 'The file could not be written.')
        log(f'Added: {p["file"]}')

    def put_back(reason):
        if p['action'] == 'enable':
            from . import filecheck
            filecheck.restore(t, root, backup, p['file'], sha_before, log)
        elif p['action'] == 'add':
            ctx.as_root(t, f'rm -f {quote(p["file"])}', timeout=30)
        try:
            upgrades.refresh_lists(t, ctx, log)
        except ops.OpError:
            pass
        raise ops.OpError(f'Rolled back: {reason} The package sources are as they were.')
    try:
        upgrades.refresh_lists(t, ctx, log)
    except ops.OpError as exc:
        if p['action'] == 'refresh':
            raise
        put_back(f'Refreshing the package lists failed with the change ({exc.text[:300]}).')
    if not _offered(t, ctx, target):
        if p['action'] == 'refresh':
            raise ops.OpError(f'The package lists are fresh, but PostgreSQL {target} is not offered for this operating system release (yet).')
        put_back(f'PostgreSQL {target} is still not offered after the change (PGDG may not publish it for this release yet).')
    log(f'PostgreSQL {target} is now offered (postgresql{target}-server). Nothing was installed.')
    return {'action': p['action'], 'file': p.get('file'), 'backup': backup, 'sha_before': sha_before, 'change': p.get('change', ''), 'target': int(target)}


def undo(t, ctx, change, log):
    """Puts the package sources back as they were before `change` (what apply returned)."""
    if not ops._has_root(ctx):
        raise ops.OpError('Changing package sources needs root: save the root password, or use sudo (Properties, Permissions).')
    action, path = change.get('action'), change.get('file') or ''
    if action == 'add':
        if not re.match(rf'^{REPO_DIR}/(?:fleetwarden|dbfleet)-pgdg\d+\.repo$', path):      # dbfleet-: before the rename
            raise ops.OpError('Only a file the portal added can be removed.')
        ctx.as_root(t, f'rm -f {quote(path)}', timeout=30)
        log(f'Removed: {path}')
    elif action == 'enable':
        backup = change.get('backup') or ''
        if not backup.startswith((path + '.fleetwarden_bkp_', path + '.dbfleet_bkp_')):
            raise ops.OpError('The copy of the file is not known.')
        if ctx.as_root(t, f'test -f {quote(backup)}', timeout=30).rc != 0:
            raise ops.OpError(f'The copy {backup} is not there any more: switch the section off by hand (enabled=0).')
        from . import filecheck
        filecheck.restore(t, lambda tt, c, **k: ctx.as_root(tt, c, **k), backup, path, change.get('sha_before'), log)
    else:
        raise ops.OpError('Nothing to undo: only the package lists were refreshed.')
    upgrades.refresh_lists(t, ctx, log)
    return {'undone': action, 'file': path}
