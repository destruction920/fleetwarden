"""
Builds the Linux packages and the Docker image:

    python packaging/linux/build_linux.py [--arch x86_64,aarch64] [--no-docker-image]

Output in dist/:
    fleetwarden_<version>-1_amd64.deb / _arm64.deb     Debian, Ubuntu and derivatives
    fleetwarden-<version>-1.x86_64.rpm / .aarch64.rpm  RHEL, Rocky, Alma, Oracle Linux, Fedora, openSUSE / SLES
    fleetwarden-<version>-linux-<arch>.tar.gz          any Linux: unpack and run fleetwarden/bin/fleetwarden
    fleetwarden-<version>-docker-<arch>.tar.gz         Docker image (docker load -i ...)

Runs on Windows, Linux or macOS with Docker. Every package brings its own Python (a portable CPython build), so it
works the same on every distribution whatever Python it has. Downloads are pinned and checked against SHA-256 sums:
  - CPython from github.com/astral-sh/python-build-standalone
  - nfpm (builds deb and rpm) from github.com/goreleaser/nfpm
  - the dependencies as wheels from PyPI, at the versions this project's virtual environment was tested with
"""
import argparse
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from importlib import metadata

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
BUILD = os.path.join(ROOT, 'build', 'linux')
DIST = os.path.join(ROOT, 'dist')
BASE_IMAGE = 'debian:12'               # the build container (any Linux would do)

PBS = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261201/'
DOWNLOADS = {
    'python-x86_64.tar.gz': (PBS + 'cpython-3.12.16%2B20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz',
                             '9c494efad4224aa6f6ed2e0083ff26abd2a743c6698451fd99758974b453a617'),
    'python-aarch64.tar.gz': (PBS + 'cpython-3.12.16%2B20261201-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz',
                              '75e8448caee1ad84d8ed3b923e7f48046da746b5f944acc9ff0834b5d27d4f67'),
    'nfpm.tar.gz': ('https://github.com/goreleaser/nfpm/releases/download/v2.49.0/nfpm_2.49.0_Linux_x86_64.tar.gz',
                    '2afaa5ffb5e3493402e31e7c67a5a1fb42133e3f66fc315ca0051934125561c7'),
}
LINUX = {'extra': '', 'sys_platform': 'linux', 'platform_system': 'Linux', 'os_name': 'posix'}
DOCKER_ARCH = {'x86_64': 'amd64', 'aarch64': 'arm64'}


def log(text):
    print(text, flush=True)


def run(*cmd, **kw):
    log('  $ ' + ' '.join(cmd))
    subprocess.run(cmd, check=True, **kw)


def version():
    with open(os.path.join(ROOT, 'fleetwarden', '__init__.py'), encoding='utf-8') as f:
        return re.search(r"__version__\s*=\s*['\"]([^'\"]+)", f.read()).group(1)


def package_version(v):
    """PEP 440 to what deb and rpm sort correctly: 0.1.0.dev0 -> 0.1.0-dev0 (nfpm writes 0.1.0~dev0)."""
    m = re.match(r'^(\d+\.\d+\.\d+)(?:[.-]?((?:a|b|rc|dev)\d*))?$', v)
    if not m:
        raise SystemExit(f'Cannot turn version {v} into a package version')
    return m.group(1) + (f'-{m.group(2)}' if m.group(2) else '')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def fetch(dl_dir):
    os.makedirs(dl_dir, exist_ok=True)
    for name, (url, want) in DOWNLOADS.items():
        path = os.path.join(dl_dir, name)
        if os.path.exists(path) and sha256(path) == want:
            log(f'  {name}: already here, checksum matches')
            continue
        log(f'  {name}: downloading')
        req = urllib.request.Request(url, headers={'User-Agent': 'fleetwarden-build'})
        with urllib.request.urlopen(req, timeout=300) as r, open(path + '.part', 'wb') as f:   # noqa: S310 - pinned https URL
            shutil.copyfileobj(r, f)
        got = sha256(path + '.part')
        if got != want:
            os.remove(path + '.part')
            raise SystemExit(f'{name}: checksum {got} does not match the pinned {want}')
        os.replace(path + '.part', path)
        log(f'  {name}: checksum matches')


def requirements():
    """The tested versions: the closure of [project].dependencies as installed in this environment, for Linux."""
    with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as f:
        todo = list(tomllib.load(f)['project']['dependencies'])
    pins = {}
    while todo:
        req = Requirement(todo.pop())
        if req.marker and not req.marker.evaluate(LINUX):
            continue
        key = canonicalize_name(req.name)
        if key in pins:
            continue
        try:
            dist = metadata.distribution(req.name)
        except metadata.PackageNotFoundError:
            pins[key] = req.name                     # Linux only: pip picks a version that fits the others
            continue
        pins[key] = f'{dist.metadata["Name"]}=={dist.version}'
        todo += dist.requires or []
    return sorted(pins.values(), key=str.lower)


def wheels(wheel_dir, arches):
    reqs = requirements()
    os.makedirs(wheel_dir, exist_ok=True)
    with open(os.path.join(wheel_dir, 'requirements.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(reqs) + '\n')
    log('  ' + ', '.join(reqs))
    for arch in arches:
        out = os.path.join(wheel_dir, arch)
        os.makedirs(out, exist_ok=True)
        run(sys.executable, '-m', 'pip', 'download', '--quiet', '--disable-pip-version-check', '--dest', out,
            '--only-binary=:all:', '--implementation', 'cp', '--python-version', '3.12',
            '--platform', f'manylinux2014_{arch}', '--platform', f'manylinux_2_17_{arch}', '--platform', f'manylinux_2_28_{arch}',
            '-r', os.path.join(wheel_dir, 'requirements.txt'))


def stage(ver, arches, dl_dir, wheel_dir):
    os.makedirs(DIST, exist_ok=True)
    for f in os.listdir(DIST):                       # this build's earlier output (the Windows installer stays)
        if f.startswith('fleetwarden') and (f.endswith(('.deb', '.rpm')) or '-linux-' in f or '-docker-' in f):
            os.remove(os.path.join(DIST, f))
    script = 'sed "s/\\r$//" /src/packaging/linux/stage.sh > /tmp/stage.sh && sh /tmp/stage.sh "$@"'
    run('docker', 'run', '--rm', '--platform', 'linux/amd64',
        '-v', f'{ROOT}:/src:ro', '-v', f'{dl_dir}:/dl:ro', '-v', f'{wheel_dir}:/wheels:ro', '-v', f'{DIST}:/out',
        BASE_IMAGE, 'sh', '-c', script, 'stage', ver, package_version(ver), *arches)


def docker_image(ver, arch):
    ctx = os.path.join(BUILD, f'docker-{arch}')
    shutil.rmtree(ctx, ignore_errors=True)
    os.makedirs(ctx)
    shutil.copy2(os.path.join(DIST, f'fleetwarden-{ver}-linux-{arch}.tar.gz'), os.path.join(ctx, 'fleetwarden-linux.tar.gz'))
    shutil.copy2(os.path.join(ROOT, 'packaging', 'docker', 'Dockerfile'), os.path.join(ctx, 'Dockerfile'))
    tag = f'fleetwarden:{ver}-{DOCKER_ARCH[arch]}'
    run('docker', 'build', '--platform', f'linux/{DOCKER_ARCH[arch]}', '--build-arg', f'VERSION={ver}', '-t', tag, ctx)
    raw = os.path.join(BUILD, f'docker-{arch}.tar')
    run('docker', 'save', '-o', raw, tag)
    out = os.path.join(DIST, f'fleetwarden-{ver}-docker-{DOCKER_ARCH[arch]}.tar.gz')
    with open(raw, 'rb') as src, gzip.open(out, 'wb', compresslevel=6) as dst:      # docker load reads it as it is
        shutil.copyfileobj(src, dst, 1 << 20)
    os.remove(raw)
    log(f'  {os.path.basename(out)}')


def main():
    p = argparse.ArgumentParser(description='Build the Linux packages and the Docker image.')
    p.add_argument('--arch', default='x86_64,aarch64', help='comma-separated: x86_64, aarch64')
    p.add_argument('--no-docker-image', action='store_true')
    a = p.parse_args()
    arches = [x.strip() for x in a.arch.split(',') if x.strip()]
    if not set(arches) <= set(DOCKER_ARCH):
        raise SystemExit('Architectures: x86_64, aarch64')
    ver = version()
    log(f'Building FleetWarden {ver} for Linux ({", ".join(arches)})')
    dl_dir, wheel_dir = os.path.join(BUILD, 'downloads', 'pinned'), os.path.join(BUILD, 'wheels')
    log('Downloads')
    fetch(dl_dir)
    log('Dependencies')
    shutil.rmtree(wheel_dir, ignore_errors=True)
    wheels(wheel_dir, arches)
    log('Packages')
    stage(ver, arches, dl_dir, wheel_dir)
    if not a.no_docker_image:
        log('Docker image')
        for arch in arches:
            docker_image(ver, arch)
    log('Done:')
    for f in sorted(os.listdir(DIST)):
        if f.startswith('fleetwarden'):
            log(f'  dist/{f}  ({os.path.getsize(os.path.join(DIST, f)) / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()
