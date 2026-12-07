"""
Upgrades on every Linux distribution family, for every engine, the way each distribution ships it.

One disposable container per (distribution, engine), built by tests/testbed/distro (an OLDER build is installed
wherever the repositories keep one, so the update, its automatic rollback and going back down really run).
Each test: the portal finds the database, the advisor reads versions with the right package manager, the package
lists are refreshed, Validate runs, then - when a newer build is offered - a forced failure must roll back, the real
update must succeed with its output live, and a downgrade must put the earlier build back; a major upgrade is
validated where one is offered. What could not be tested on a bed (e.g. its repository keeps one build only) is
written to the report, never hidden.

Opt-in:  FLEETWARDEN_DISTRO_TESTS=1   (Docker; downloads the base images and packages)
Report:  FLEETWARDEN_DISTRO_REPORT=<file.json>   (one line per bed: what was tested, what was not and why)
"""
import json
import os
import socket
import subprocess
import time

import paramiko
import pytest

pytestmark = pytest.mark.native
if os.environ.get('FLEETWARDEN_DISTRO_TESTS') != '1':
    pytest.skip('set FLEETWARDEN_DISTRO_TESTS=1 to run the distribution tests', allow_module_level=True)

HERE = os.path.dirname(os.path.abspath(__file__))
LOGIN = 'dbfleet_t_login'
# id, base image, engine, source, package manager the portal must find
BEDS = [
    ('debian12-postgresql-pgdg', 'debian:12', 'postgresql', 'pgdg', 'apt'),
    ('ubuntu2404-postgresql', 'ubuntu:24.04', 'postgresql', 'distro', 'apt'),
    ('debian12-mariadb', 'debian:12', 'mariadb', 'distro', 'apt'),
    ('ubuntu2404-mariadb', 'ubuntu:24.04', 'mariadb', 'distro', 'apt'),
    ('ubuntu2404-mysql', 'ubuntu:24.04', 'mysql', 'distro', 'apt'),
    ('debian12-mysql-oracle', 'debian:12', 'mysql', 'mysql', 'apt'),
    ('rocky8-postgresql-pgdg', 'rockylinux/rockylinux:8', 'postgresql', 'pgdg', 'dnf'),
    ('rocky8-mysql', 'rockylinux/rockylinux:8', 'mysql', 'distro', 'dnf'),
    ('rocky8-mariadb', 'rockylinux/rockylinux:8', 'mariadb', 'distro', 'dnf'),
    ('alma9-postgresql-pgdg', 'almalinux:9', 'postgresql', 'pgdg', 'dnf'),
    ('alma9-mysql-oracle', 'almalinux:9', 'mysql', 'mysql', 'dnf'),
    ('alma9-mariadb', 'almalinux:9', 'mariadb', 'distro', 'dnf'),
    ('fedora-postgresql', 'fedora:latest', 'postgresql', 'distro', 'dnf'),
    ('fedora-mysql', 'fedora:latest', 'mysql', 'distro', 'dnf'),
    ('fedora-mariadb', 'fedora:latest', 'mariadb', 'distro', 'dnf'),
    ('amazon2023-postgresql', 'amazonlinux:2023', 'postgresql', 'distro', 'dnf'),
    ('amazon2023-mariadb', 'amazonlinux:2023', 'mariadb', 'distro', 'dnf'),
    ('amazon2023-mysql-oracle', 'amazonlinux:2023', 'mysql', 'mysql', 'dnf'),
    ('opensuse156-postgresql', 'opensuse/leap:15.6', 'postgresql', 'distro', 'zypper'),
    ('opensuse156-mariadb', 'opensuse/leap:15.6', 'mariadb', 'distro', 'zypper'),
    ('opensuse156-mysql-oracle', 'opensuse/leap:15.6', 'mysql', 'mysql', 'zypper'),
    # older releases still in use
    ('ubuntu2204-postgresql', 'ubuntu:22.04', 'postgresql', 'distro', 'apt'),
    ('ubuntu2204-mysql', 'ubuntu:22.04', 'mysql', 'distro', 'apt'),
    ('ubuntu2204-mariadb', 'ubuntu:22.04', 'mariadb', 'distro', 'apt'),
    ('debian11-postgresql', 'debian:11', 'postgresql', 'distro', 'apt'),
    ('debian11-mariadb', 'debian:11', 'mariadb', 'distro', 'apt'),
    # Oracle Linux
    ('oracle9-postgresql-pgdg', 'oraclelinux:9', 'postgresql', 'pgdg', 'dnf'),
    ('oracle9-mysql', 'oraclelinux:9', 'mysql', 'distro', 'dnf'),
    ('oracle9-mariadb', 'oraclelinux:9', 'mariadb', 'distro', 'dnf'),
    ('oracle8-postgresql-pgdg', 'oraclelinux:8', 'postgresql', 'pgdg', 'dnf'),
    # MariaDB's own repository (mariadb.org)
    ('debian12-mariadb-org', 'debian:12', 'mariadb', 'mariadb', 'apt'),
    ('alma9-mariadb-org', 'almalinux:9', 'mariadb', 'mariadb', 'dnf'),
    ('debian12-mariadb-mixed', 'debian:12', 'mariadb', 'mixed', 'apt'),
    # Red Hat's and SUSE's own free base images (RHEL UBI 9, SLES BCI 15.6)
    ('rhel9-postgresql-pgdg', 'registry.access.redhat.com/ubi9/ubi', 'postgresql', 'pgdg', 'dnf'),
    ('rhel9-mysql-oracle', 'registry.access.redhat.com/ubi9/ubi', 'mysql', 'mysql', 'dnf'),
    ('rhel9-mariadb-org', 'registry.access.redhat.com/ubi9/ubi', 'mariadb', 'mariadb', 'dnf'),
    ('sles156-postgresql', 'registry.suse.com/bci/bci-base:15.6', 'postgresql', 'distro', 'zypper'),
    ('sles156-mariadb', 'registry.suse.com/bci/bci-base:15.6', 'mariadb', 'distro', 'zypper'),
    ('sles156-mysql-oracle', 'registry.suse.com/bci/bci-base:15.6', 'mysql', 'mysql', 'zypper'),
]
ONLY = [x for x in os.environ.get('FLEETWARDEN_DISTRO_ONLY', '').split(',') if x]
REPORT = {}
LAST = {'output': []}


def dk(*args, timeout=300):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, errors='replace')


@pytest.fixture(scope='module')
def key(tmp_path_factory):
    if dk('version', '--format', '{{.Server.Version}}').returncode != 0:
        pytest.skip('the Docker engine is not running')
    k = paramiko.RSAKey.generate(2048)
    path = str(tmp_path_factory.mktemp('keys') / 'id')
    k.write_private_key_file(path)
    yield path, f'{k.get_name()} {k.get_base64()} test'
    out = os.environ.get('FLEETWARDEN_DISTRO_REPORT')
    if out:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(REPORT, f, indent=1)


def _bed(bed_id, base, engine, source, port, pub):
    image = f'fleetwarden-tb-distro:{bed_id}'
    if dk('image', 'inspect', image).returncode != 0:
        r = dk('build', '--build-arg', f'BASE={base}', '--build-arg', f'ENGINE={engine}', '--build-arg', f'SOURCE={source}',
               '-t', image, os.path.join(HERE, 'testbed', 'distro'), timeout=2400)
        assert r.returncode == 0, 'image build failed:\n' + (r.stdout + r.stderr)[-2500:]
    name = f'fleetwarden-tb-{bed_id}'
    dk('rm', '-f', name)
    assert dk('run', '-d', '--init', '--cap-add', 'SYS_NICE', '--name', name, '--label', 'fleetwarden-test=1',
              '-p', f'127.0.0.1:{port}:22', image).returncode == 0
    end = time.time() + 300
    while 'ready for start up' not in dk('logs', name).stdout:
        assert time.time() < end, f'{name} did not start:\n{dk("logs", name).stdout[-1500:]}'
        time.sleep(1)
    dk('exec', '-u', 'root', name, 'bash', '-c', f'mkdir -p /home/{LOGIN}/.ssh && echo "{pub}" > /home/{LOGIN}/.ssh/authorized_keys && '
                                                f'chown -R {LOGIN}:{LOGIN} /home/{LOGIN}/.ssh && chmod 700 /home/{LOGIN}/.ssh && chmod 600 /home/{LOGIN}/.ssh/authorized_keys')
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), 2).close()
            break
        except OSError:
            assert time.time() < end
            time.sleep(1)
    env = dict(line.split('=', 1) for line in dk('exec', name, 'cat', '/etc/tb_env').stdout.splitlines() if '=' in line)
    return name, env


def _follow(client, op_id, timeout=1500):
    end, live = time.time() + timeout, False
    while time.time() < end:
        o = client.get(f'/api/v1/operations/{op_id}').get_json()['operation']
        LAST['output'] = o['output']
        if o['status'] != 'running':
            return o, live
        out = o['output']
        i = next((n for n, line in enumerate(out) if line.startswith('Running: ')), None)
        live = live or (i is not None and any(line.startswith('  ') for line in out[i + 1:]))
        time.sleep(0.5)
    raise AssertionError('operation did not finish')


@pytest.mark.parametrize('bed', [b for b in BEDS if not ONLY or b[0] in ONLY], ids=[b[0] for b in BEDS if not ONLY or b[0] in ONLY])
def test_upgrades_on_this_distribution(bed, key, home, monkeypatch):
    from fleetwarden import ops
    from fleetwarden.app import create_app
    bed_id, base, engine, source, manager = bed
    rep = REPORT.setdefault(bed_id, {'engine': engine, 'base': base, 'source': source})
    port = 22400 + [b[0] for b in BEDS].index(bed_id)
    name, env = _bed(bed_id, base, engine, source, port, key[1])
    LAST['output'] = []
    try:
        c = create_app().test_client()
        assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
        body = {'name': 's', 'engine': engine, 'connection': 'ssh', 'address': '127.0.0.1',
                'settings': {'ssh_user': LOGIN, 'ssh_port': str(port), 'ssh_key': key[0], 'privilege_method': 'su'},
                'passwords': {'account': 'Svc-pass-1', 'root': 'Root-pass-1'},
                'db_logins': {'admin': {'username': 'dbadmin', 'password': 'Db-pass-1'}}}

        def version_now():
            if engine == 'postgresql':
                out = dk('exec', '-u', 'postgres', name, f'{env["PGBIN"]}/psql', '-Atc', 'SHOW server_version').stdout
            else:
                out = dk('exec', name, 'sh', '-c', '$(command -v mariadb || command -v mysql) -uroot -N -e "SELECT VERSION()"').stdout
            return out.strip().split()[0].split('-')[0] if out.strip() else ''

        # 1. the portal finds the database where this distribution keeps it
        p = c.post('/api/v1/servers/probe', json={**body, 'name': 'probe'}).get_json()['probe']
        assert (p.get('reach') or {}).get('ok') and (p.get('privilege') or {}).get('ok') and (p.get('signin') or {}).get('ok'), p
        assert (p['detected'].get('data_dir') or '').rstrip('/') == env['DATA'], (p['detected'], env)
        rep['found'] = f"{p['detected'].get('version')} in {env['DATA']}"
        assert c.post('/api/v1/servers', json=body).status_code == 201
        s = c.post('/api/v1/servers/s/health-check').get_json()['server']
        assert s['status'] == 'ready' and s['health']['database'] == 'up', s['health']

        # 2. the advisor reads it with this distribution's package manager
        j = c.get('/api/v1/servers/s/upgrades').get_json()
        assert 'upgrades' in j, j
        u = j['upgrades']
        assert u['manager'] == manager and u['server_package'], u
        rep['package'] = f"{u['server_package']['name']} {u['server_package']['version']}"
        r = c.post('/api/v1/servers/s/upgrades/refresh')
        op, _ = _follow(c, r.get_json()['operation']['id'])
        assert op['status'] == 'success', op['output'][-10:]
        u = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
        assert u['candidate'], u
        assert u['running'] == version_now(), (u['running'], version_now())
        rep['offered'] = {'newest': u['candidate'], 'older': u['older'][:3], 'majors': u['majors_available']}

        # 3. Validate (reads only)
        pre = c.post('/api/v1/servers/s/upgrades/precheck', json={'kind': 'minor'}).get_json()['precheck']
        bad = [x for x in pre['checks'] if x['blocking'] and not x['ok'] and x['name'] != 'Newer build available']
        assert not bad, bad
        pkg = u['server_package']['name']

        def package_version():
            if manager == 'apt':
                return dk('exec', name, 'dpkg-query', '-W', '-f=${Version}', pkg).stdout.strip()
            return dk('exec', name, 'rpm', '-q', '--qf', '%{VERSION}-%{RELEASE}', pkg).stdout.strip()

        # 4. update: a forced failure rolls back; then for real (output live); then back down
        if not u['minor']:
            rep['update'] = f'NOT TESTED: the repositories offer no newer build than {u["server_package"]["version"]}'
        else:
            before, pkg_before = version_now(), package_version()
            if pre['plan']['rollback'] == 'packages':
                real = ops.control
                state = {'failed': False}

                def fail_once(t, ctx, action, log):
                    if action == 'restart' and not state['failed']:
                        state['failed'] = True
                        raise ops.OpError('made to fail by the test, after the packages were installed')
                    return real(t, ctx, action, log)
                monkeypatch.setattr(ops, 'control', fail_once)
                op, _ = _follow(c, c.post('/api/v1/servers/s/upgrades', json={'kind': 'minor'}).get_json()['operation']['id'])
                monkeypatch.setattr(ops, 'control', real)
                assert op['status'] == 'failed' and op['error'].startswith('Rolled back'), (op['error'], op['output'][-15:])
                assert package_version() == pkg_before and version_now() == before, op['output'][-15:]
                rep['rollback after a failed update'] = f'OK: back on {before}'
            else:
                rep['rollback after a failed update'] = 'NOT TESTED: the repositories no longer offer the installed build'
            op, live = _follow(c, c.post('/api/v1/servers/s/upgrades', json={'kind': 'minor'}).get_json()['operation']['id'])
            assert op['status'] == 'success', op['output'][-15:]
            assert version_now() != before or package_version() != pkg_before, op['output'][-10:]
            assert live, 'the package manager output did not arrive while the update ran'
            rep['update'] = f'OK: {before} -> {version_now()}' + ('' if version_now() != before else f' (new build {package_version()} of the same version)') + ' (output live)'
            u2 = c.get('/api/v1/servers/s/upgrades').get_json()['upgrades']
            target = next((v for v in u2['older'] if v.split(':')[-1] == pkg_before.split(':')[-1]), None)
            refused = None
            if target:
                pre_d = c.post('/api/v1/servers/s/upgrades/precheck', json={'kind': 'downgrade', 'target': target}).get_json()['precheck']
                refused = next((x for x in pre_d['checks'] if x['name'] == 'Downgrade supported' and not x['ok']), None)
            if not target:
                rep['downgrade'] = f'NOT TESTED: {pkg_before} is not offered any more'
            elif refused:
                # MySQL outside an LTS series: refused before anything changes (the earlier build could not start)
                pkg_now = package_version()
                op, _ = _follow(c, c.post('/api/v1/servers/s/upgrades', json={'kind': 'downgrade', 'target': target}).get_json()['operation']['id'])
                assert op['status'] == 'failed' and ('did not start' in op['error'] or 'pre-check failed' in op['error'].lower()), op['error']
                assert package_version() == pkg_now, 'a refused downgrade changed packages'
                rep['downgrade'] = f'REFUSED as it must be: {refused["detail"][:120]}'
            else:
                op, _ = _follow(c, c.post('/api/v1/servers/s/upgrades', json={'kind': 'downgrade', 'target': target}).get_json()['operation']['id'])
                assert op['status'] == 'success', op['output'][-15:]
                assert version_now() == before and package_version() == pkg_before, op['output'][-15:]
                rep['downgrade'] = f'OK: back to {before}'

        # 5. a major upgrade is validated where one is offered
        if u['majors_available']:
            target = str(u['majors_available'][-1])
            m = c.post('/api/v1/servers/s/upgrades/precheck', json={'kind': 'major', 'target': target}).get_json()['precheck']
            offered = next(x for x in m['checks'] if x['name'] == 'Target version offered')
            assert offered['ok'], m['checks']
            rep['major'] = f'validated: {target} offered' + ('' if m['ok'] else ' (other checks: ' + ', '.join(x['name'] for x in m['checks'] if x['blocking'] and not x['ok']) + ')')
        else:
            rep['major'] = 'none offered by these repositories'

        # 6. the database still restarts normally
        op, _ = _follow(c, c.post('/api/v1/servers/s/actions/restart').get_json()['operation']['id'], timeout=300)
        assert op['status'] == 'success', op['output'][-10:]
        rep['result'] = 'PASSED'
    except BaseException as exc:
        rep['result'] = f'FAILED: {str(exc)[:400]}'
        rep['last operation output'] = LAST['output'][-60:]
        raise
    finally:
        dk('rm', '-f', name)
