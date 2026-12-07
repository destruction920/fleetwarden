"""
Installs each Linux package in a throwaway container and checks that the portal works:

    python packaging/linux/test_packages.py [--only deb-ubuntu,rpm-rocky,...]

For every package: install, the service account and permissions, the command line, the portal answering (health,
help pages, first-run state, TLS certificates found), installing again (the upgrade path), removal keeping the data.
The plain archive: unpacks and runs. The Docker image: loads, starts, answers and reports healthy. Nothing outside the containers is touched.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
DIST = os.path.join(ROOT, 'dist')

CHECK = r'''
set -eu
PY=/opt/fleetwarden/runtime/bin/python3
fleetwarden --version
fleetwarden --help | grep -q set-password
[ "$(stat -c %U:%G:%a /var/lib/fleetwarden)" = "fleetwarden:fleetwarden:700" ] || { echo "data folder: $(stat -c %U:%G:%a /var/lib/fleetwarden)"; exit 1; }
[ "$(stat -c %U:%G:%a /etc/fleetwarden/fleetwarden.conf)" = "root:fleetwarden:640" ] || { echo "settings: $(stat -c %U:%G:%a /etc/fleetwarden/fleetwarden.conf)"; exit 1; }
fleetwarden list-users | grep -q "No accounts yet"
fleetwarden > /tmp/portal.log 2>&1 &
PORTAL=$!
$PY - <<'EOF'
import json, ssl, time, urllib.request
base = 'http://127.0.0.1:8080'
for _ in range(90):
    try:
        urllib.request.urlopen(base + '/healthz', timeout=2)
        break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit('the portal did not answer:\n' + open('/tmp/portal.log').read()[-3000:])
assert len(json.load(urllib.request.urlopen(base + '/api/help'))['pages']) == 8
assert json.load(urllib.request.urlopen(base + '/api/auth/status'))['bootstrap_needed'] is True
import glob, os
certs = ssl.create_default_context().cert_store_stats()['x509_ca']    # a CA file is read at once
if not certs:                                                         # a CA folder is read as needed: count its entries
    capath = ssl.get_default_verify_paths().capath or ''
    certs = len(glob.glob(os.path.join(capath, '*.0')))
assert certs > 10, f'only {certs} CA certificates found'
print(f'portal answers; {certs} CA certificates')
EOF
[ "$(stat -c %U /var/lib/fleetwarden/runtime)" = "fleetwarden" ] || { echo "the portal does not run as fleetwarden"; exit 1; }
kill $PORTAL 2>/dev/null || true
'''

# the documented commands; apt also brings in ca-certificates, which the bare images lack
APT = 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq {p} >/dev/null'
TARGETS = {
    # name: (image, platform, package glob, install, reinstall, remove)
    'deb-ubuntu-24.04': ('ubuntu:24.04', 'linux/amd64', '*_amd64.deb', APT, 'dpkg -i {p}', 'dpkg -r fleetwarden'),
    'deb-debian-12': ('debian:12', 'linux/amd64', '*_amd64.deb', APT, 'dpkg -i {p}', 'dpkg -r fleetwarden'),
    'deb-debian-12-arm64': ('debian:12', 'linux/arm64', '*_arm64.deb', APT, 'dpkg -i {p}', 'dpkg -r fleetwarden'),
    'rpm-rocky-9': ('rockylinux:9', 'linux/amd64', '*.x86_64.rpm', 'dnf install -y -q {p}', 'rpm -Uvh --replacepkgs {p}', 'dnf remove -y -q fleetwarden'),
    'rpm-rocky-9-arm64': ('rockylinux:9', 'linux/arm64', '*.aarch64.rpm', 'rpm -i {p}', 'rpm -Uvh --replacepkgs {p}', 'rpm -e fleetwarden'),
    'rpm-oracle-9': ('oraclelinux:9', 'linux/amd64', '*.x86_64.rpm', 'rpm -i {p}', 'rpm -Uvh --replacepkgs {p}', 'rpm -e fleetwarden'),
}
# more distributions, on the images the distribution tests build (tests/testbed/distro); run with --only
_DEB, _RPM = ('*_amd64.deb', 'dpkg -i {p}', 'dpkg -i {p}', 'dpkg -r fleetwarden'), ('*.x86_64.rpm', 'rpm -i {p}', 'rpm -Uvh --replacepkgs {p}', 'rpm -e fleetwarden')
MORE = {
    'deb-debian-11': ('fleetwarden-tb-distro:debian11-postgresql', 'linux/amd64', *_DEB),
    'deb-ubuntu-22.04': ('fleetwarden-tb-distro:ubuntu2204-postgresql', 'linux/amd64', *_DEB),
    'rpm-rocky-8': ('fleetwarden-tb-distro:rocky8-postgresql-pgdg', 'linux/amd64', *_RPM),
    'rpm-oracle-8': ('fleetwarden-tb-distro:oracle8-postgresql-pgdg', 'linux/amd64', *_RPM),
    'rpm-alma-9': ('fleetwarden-tb-distro:alma9-postgresql-pgdg', 'linux/amd64', *_RPM),
    'rpm-rhel-9': ('fleetwarden-tb-distro:rhel9-postgresql-pgdg', 'linux/amd64', *_RPM),
    'rpm-amazon-2023': ('fleetwarden-tb-distro:amazon2023-postgresql', 'linux/amd64', *_RPM),
    # Fedora's rpm refuses unsigned packages; dnf, the documented command, installs a local one
    'rpm-fedora': ('fleetwarden-tb-distro:fedora-postgresql', 'linux/amd64', '*.x86_64.rpm', "dnf install -y -q --disablerepo='*' {p}",
                   "dnf reinstall -y -q --disablerepo='*' {p}", "dnf remove -y -q --disablerepo='*' fleetwarden"),
    'rpm-opensuse-15.6': ('fleetwarden-tb-distro:opensuse156-postgresql', 'linux/amd64', *_RPM),
    'rpm-sles-15.6': ('fleetwarden-tb-distro:sles156-postgresql', 'linux/amd64', *_RPM),
}


def package_test(name, image, platform, pattern, install, reinstall, remove):
    found = glob.glob(os.path.join(DIST, pattern))
    if len(found) != 1:
        return f'expected one {pattern} in dist/, found {len(found)}'
    pkg = '/dist/' + os.path.basename(found[0])
    script = '\n'.join([
        'set -eu',
        install.format(p=pkg),
        CHECK,
        reinstall.format(p=pkg),
        'test -x /opt/fleetwarden/runtime/bin/python3 && fleetwarden --version',
        remove,
        'test ! -e /opt/fleetwarden/bin/fleetwarden || { echo "program files left after removal"; exit 1; }',
        'test -d /var/lib/fleetwarden/runtime || { echo "the data was deleted on removal"; exit 1; }',
        'echo REMOVED-KEEPING-DATA',
    ])
    r = subprocess.run(['docker', 'run', '--rm', '--platform', platform, '-v', f'{DIST}:/dist:ro', '--entrypoint', 'sh', image, '-c', script],
                       capture_output=True, text=True, timeout=900)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or 'REMOVED-KEEPING-DATA' not in out:
        return out[-2500:]
    print(f'  {name}: ' + ' | '.join(line for line in out.splitlines() if re.match(r'^(fleetwarden \d|portal answers)', line)))
    return None


ARCHIVE = r'''
set -eu
tar -xzf /dist/fleetwarden-*-linux-x86_64.tar.gz -C /opt
/opt/fleetwarden/bin/fleetwarden --version
/opt/fleetwarden/bin/fleetwarden --home /tmp/data > /tmp/portal.log 2>&1 &
/opt/fleetwarden/runtime/bin/python3 -c "
import time, urllib.request
for _ in range(90):
    try:
        urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2); print('portal answers'); break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit(open('/tmp/portal.log').read()[-2000:])"
echo REMOVED-KEEPING-DATA
'''


def archive_test():
    """The plain archive on a bare system: unpack, run as an ordinary process."""
    r = subprocess.run(['docker', 'run', '--rm', '--platform', 'linux/amd64', '-v', f'{DIST}:/dist:ro', 'ubuntu:24.04',
                        'sh', '-c', ARCHIVE], capture_output=True, text=True, timeout=600)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or 'portal answers' not in out:
        return out[-2500:]
    print('  archive-ubuntu-24.04: ' + ' | '.join(line for line in out.splitlines() if re.match(r'^(fleetwarden \d|portal answers)', line)))
    return None


def docker_test(arch):
    found = glob.glob(os.path.join(DIST, f'fleetwarden-*-docker-{arch}.tar.gz'))
    if len(found) != 1:
        return f'expected one docker image for {arch} in dist/'
    out = subprocess.run(['docker', 'load', '-i', found[0]], capture_output=True, text=True, check=True).stdout
    tag = re.search(r'Loaded image: (\S+)', out).group(1)
    name = f'fleetwarden-test-{arch}'
    port = 18080 if arch == 'amd64' else 18081
    subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    subprocess.run(['docker', 'run', '-d', '--name', name, '--platform', f'linux/{arch}', '-p', f'127.0.0.1:{port}:8080', tag],
                   check=True, capture_output=True)
    try:
        for _ in range(120):
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=2)
                break
            except OSError:
                time.sleep(1)
        else:
            return 'the container did not answer:\n' + subprocess.run(['docker', 'logs', name], capture_output=True, text=True).stdout[-2000:]
        status = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/api/auth/status', timeout=5))
        user = subprocess.run(['docker', 'exec', name, 'id', '-un'], capture_output=True, text=True).stdout.strip()
        for _ in range(60):
            health = subprocess.run(['docker', 'inspect', '-f', '{{.State.Health.Status}}', name], capture_output=True, text=True).stdout.strip()
            if health != 'starting':
                break
            time.sleep(2)
        if not status.get('bootstrap_needed') or user != 'fleetwarden' or health != 'healthy':
            return f'status {status}, user {user}, health {health}'
        print(f'  docker-{arch}: {tag} answers, runs as {user}, {health}')
        return None
    finally:
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)


ALL = [*TARGETS, 'archive', 'docker-amd64', 'docker-arm64']


def main():
    p = argparse.ArgumentParser(description='Install-test the Linux packages in throwaway containers.')
    p.add_argument('--only', help='comma-separated test names: ' + ', '.join([*ALL, *MORE]))
    a = p.parse_args()
    names = a.only.split(',') if a.only else ALL
    failed = []
    for n in names:
        if n == 'archive':
            err = archive_test()
        elif n.startswith('docker-'):
            err = docker_test(n.split('-', 1)[1])
        else:
            err = package_test(n, *(TARGETS.get(n) or MORE[n]))
        if err:
            failed.append(n)
            print(f'  {n}: FAILED\n{err}\n')
    print('all passed' if not failed else 'failed: ' + ', '.join(failed))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
