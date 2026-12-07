"""
Builds the Windows installer:  dist/FleetWarden-Setup-<version>.exe

    .venv\\Scripts\\python.exe packaging\\windows\\build_windows.py

Run it on Windows with the project's virtual environment (its packages are what gets bundled). Nothing to download:
  - the Python runtime is a trimmed copy of the Python this venv was made from (no tkinter, tests, IDLE, pip),
    with a ._pth file so it never reads another Python's settings or packages
  - the packages are exactly the closure of pyproject's [project].dependencies (no dev tools, nothing else from
    the venv)
  - setup.exe and FleetWardenService.exe are compiled with the C# compiler that ships with Windows (.NET Framework 4.x)

Output:
  build/windows/stage/            what gets installed (runtime/, FleetWardenService.exe, fleetwarden.ico, LICENSE, NOTICE, notices)
  build/windows/setup-test.exe    the same installer without the administrator prompt, for /STAGE and /SHOTS tests
  dist/FleetWarden-Setup-<version>.exe
"""
import compileall
import os
import re
import shutil
import struct
import subprocess
import sys
import tomllib
import zipfile
import zlib
from importlib import metadata

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
BUILD = os.path.join(ROOT, 'build', 'windows')
STAGE = os.path.join(BUILD, 'stage')
RT = os.path.join(STAGE, 'runtime')
SITE = os.path.join(RT, 'Lib', 'site-packages')
DIST = os.path.join(ROOT, 'dist')
CSC = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Microsoft.NET', 'Framework64', 'v4.0.30319', 'csc.exe')

LIB_SKIP = {'site-packages', 'test', 'idlelib', 'tkinter', 'turtledemo', 'ensurepip', 'lib2to3', 'pydoc_data', 'venv',
            '__pycache__', 'turtle.py'}
DLL_SKIP = re.compile(r'^(_tkinter|tcl|tk|_test|_ctypes_test|xxlimited)', re.I)


def log(text):
    print(text, flush=True)


def version():
    with open(os.path.join(ROOT, 'fleetwarden', '__init__.py'), encoding='utf-8') as f:
        return re.search(r"__version__\s*=\s*['\"]([^'\"]+)", f.read()).group(1)


def runtime():
    base = sys.base_prefix
    ver = f'{sys.version_info.major}{sys.version_info.minor}'
    log(f'Python runtime from {base}')
    os.makedirs(RT)
    for name in ('python.exe', 'pythonw.exe', 'python3.dll', f'python{ver}.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'LICENSE.txt'):
        if os.path.exists(os.path.join(base, name)):
            shutil.copy2(os.path.join(base, name), RT)
    os.makedirs(os.path.join(RT, 'DLLs'))
    for name in os.listdir(os.path.join(base, 'DLLs')):
        if not DLL_SKIP.match(name) and os.path.isfile(os.path.join(base, 'DLLs', name)):
            shutil.copy2(os.path.join(base, 'DLLs', name), os.path.join(RT, 'DLLs'))
    shutil.copytree(os.path.join(base, 'Lib'), os.path.join(RT, 'Lib'),
                    ignore=lambda d, names: [n for n in names if n in LIB_SKIP or n.endswith('.pyc')])
    os.makedirs(SITE)
    # isolated: only these folders, never PYTHONPATH/PYTHONHOME or a user's site-packages. No "import site": it would add
    # the per-user site-packages of whoever runs it (environment variables cannot turn that off in ._pth mode)
    with open(os.path.join(RT, f'python{ver}._pth'), 'w', encoding='ascii') as f:
        f.write('Lib\nLib\\site-packages\nDLLs\n')


def dependencies():
    with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as f:
        wanted = tomllib.load(f)['project']['dependencies']
    seen, todo = {}, list(wanted)
    while todo:
        req = Requirement(todo.pop())
        key = canonicalize_name(req.name)
        if key in seen:
            continue
        dist = metadata.distribution(req.name)
        seen[key] = dist
        for r in dist.requires or []:
            rr = Requirement(r)
            if rr.marker is None or rr.marker.evaluate({'extra': ''}):
                todo.append(r)
    return seen


def copy_packages(dists):
    for _key, dist in sorted(dists.items()):
        n = 0
        for f in dist.files or []:
            rel = str(f).replace('/', os.sep)
            if rel.startswith('..') or '__pycache__' in rel or rel.endswith('.pyc'):
                continue
            src = str(dist.locate_file(f))
            if not os.path.isfile(src):
                continue
            dst = os.path.join(SITE, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            n += 1
        log(f'  {dist.metadata["Name"]} {dist.version} ({n} files)')
    shutil.copytree(os.path.join(ROOT, 'fleetwarden'), os.path.join(SITE, 'fleetwarden'),
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # the user guides: the portal shows them under Help
    shutil.copytree(os.path.join(ROOT, 'docs'), os.path.join(SITE, 'fleetwarden', 'docs'), ignore=shutil.ignore_patterns('*.png', '*.svg'))


def notices(dists, ver):
    lines = [f'FleetWarden {ver} - third-party software included in this installation', '',
             f'Python {sys.version.split()[0]} - Python Software Foundation License (runtime\\LICENSE.txt)', '']
    for _key, dist in sorted(dists.items()):
        md = dist.metadata
        classifiers = [c.split('::')[-1].strip() for c in md.get_all('Classifier') or [] if c.startswith('License ::')]
        lic = md.get('License-Expression') or (classifiers[0] if classifiers else '')             or ((md.get('License') or '').strip().splitlines() or ['see its dist-info folder'])[0]
        lines.append(f'{md["Name"]} {dist.version} - {lic}')
    lines += ['', 'The license texts are in runtime\\Lib\\site-packages\\<package>.dist-info.']
    with open(os.path.join(STAGE, 'THIRD-PARTY-NOTICES.txt'), 'w', encoding='utf-8') as f:
        f.write('\r\n'.join(lines) + '\r\n')


# ---------------------------------------------------------------------------------------------- icon (no imaging library)
def _png(size, rgba):
    raw = b''.join(b'\x00' + bytes(rgba[y * size * 4:(y + 1) * size * 4]) for y in range(size))
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def _draw(size):
    """A blue rounded square with a white database cylinder (the portal's mark), 4x4 supersampled."""
    blue, white = (11, 99, 206), (255, 255, 255)
    cx, rx = 0.5, 0.25
    top, bot, ry = 0.29, 0.71, 0.085
    stroke = max(0.045, 1.6 / size)

    def inside_round(x, y, r=0.2, m=0.03):
        lo, hi = m + r, 1 - m - r
        dx, dy = max(lo - x, 0, x - hi), max(lo - y, 0, y - hi)
        return x >= m and x <= 1 - m and y >= m and y <= 1 - m and dx * dx + dy * dy <= r * r

    def ell(x, y, cy):
        return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2

    def colour(x, y):
        if not inside_round(x, y):
            return None
        in_body = abs(x - cx) <= rx and top <= y <= bot
        in_cyl = in_body or ell(x, y, top) <= 1 or ell(x, y, bot) <= 1
        if not in_cyl:
            return blue
        # blue lines: the lid's rim and two bands (lower halves of ellipses)
        if abs(ell(x, y, top) ** 0.5 - 1) * ry < stroke / 2:
            return blue
        for cy in (top + 0.14, top + 0.28):
            if y >= cy and abs(ell(x, y, cy) ** 0.5 - 1) * ry < stroke / 2:
                return blue
        return white

    out = bytearray(size * size * 4)
    n = 4
    for py in range(size):
        for px in range(size):
            r = g = b = a = 0
            for sy in range(n):
                for sx in range(n):
                    c = colour((px + (sx + 0.5) / n) / size, (py + (sy + 0.5) / n) / size)
                    if c:
                        r += c[0]; g += c[1]; b += c[2]; a += 1
            i = (py * size + px) * 4
            if a:
                out[i:i + 4] = bytes((r // a, g // a, b // a, a * 255 // (n * n)))
    return out


def icon(path):
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images = [_png(s, _draw(s)) for s in sizes]
    head = struct.pack('<HHH', 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b''
    for s, img in zip(sizes, images):
        entries += struct.pack('<BBBBHHII', s % 256, s % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    with open(path, 'wb') as f:
        f.write(head + entries + b''.join(images))


# ---------------------------------------------------------------------------------------------- compile and package
def csc(*args):
    cmd = [CSC, '/nologo', '/optimize+'] + list(args)
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        log(out.stdout + out.stderr)
        raise SystemExit('C# compile failed')
    warn = [ln for ln in out.stdout.splitlines() if 'warning' in ln]
    for ln in warn:
        log('  ' + ln)


def smoke_test():
    env = {k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}
    py = os.path.join(RT, 'python.exe')
    out = subprocess.run([py, '-c', 'import sys, fleetwarden.app, waitress, paramiko, segno, yaml, cryptography, flask; '
                                    'print(sys.prefix); print([p for p in sys.path])'], capture_output=True, text=True, env=env)
    if out.returncode:
        log(out.stdout + out.stderr)
        raise SystemExit('The bundled runtime cannot import the portal')
    paths = out.stdout.strip().splitlines()[-1]
    if 'Python312' in paths and STAGE.lower() not in paths.lower():
        raise SystemExit('The bundled runtime looks outside its own folder: ' + paths)
    log('  the bundled runtime imports the portal and its packages')


def main():
    ver = version()
    num = '.'.join((re.findall(r'\d+', ver) + ['0', '0', '0'])[:3]) + '.0'
    if not os.path.exists(CSC):
        raise SystemExit(f'No C# compiler at {CSC} (.NET Framework 4.x is part of Windows 10 and 11).')
    log(f'Building FleetWarden {ver} for Windows')
    shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(STAGE)
    runtime()
    dists = dependencies()
    log(f'Packages ({len(dists)}):')
    copy_packages(dists)
    notices(dists, ver)
    log('Compiling the Python files')
    compileall.compile_dir(os.path.join(RT, 'Lib'), quiet=1, workers=0)
    smoke_test()

    ico = os.path.join(STAGE, 'fleetwarden.ico')
    icon(ico)
    for name in ('LICENSE', 'NOTICE'):
        shutil.copy2(os.path.join(ROOT, name), os.path.join(STAGE, name + '.txt'))
    with open(os.path.join(BUILD, 'version.cs'), 'w', encoding='utf-8') as f:
        f.write('using System.Reflection;\n'
                f'[assembly: AssemblyProduct("FleetWarden")]\n[assembly: AssemblyTitle("FleetWarden")]\n'
                f'[assembly: AssemblyVersion("{num}")]\n[assembly: AssemblyFileVersion("{num}")]\n'
                f'[assembly: AssemblyInformationalVersion("{ver}")]\n'
                f'static class BuildInfo {{ public const string Version = "{ver}"; }}\n')

    log('Compiling FleetWardenService.exe')
    csc('/target:exe', f'/out:{os.path.join(STAGE, "FleetWardenService.exe")}', f'/win32icon:{ico}', '/r:System.ServiceProcess.dll',
        os.path.join(HERE, 'service.cs'), os.path.join(BUILD, 'version.cs'))

    log('Packing')
    payload = os.path.join(BUILD, 'payload.zip')
    count = 0
    with zipfile.ZipFile(payload, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for d, _, files in os.walk(STAGE):
            for name in files:
                full = os.path.join(d, name)
                z.write(full, os.path.relpath(full, STAGE).replace(os.sep, '/'))
                count += 1
    log(f'  {count} files, {os.path.getsize(payload) / 1048576:.1f} MB')

    refs = ['/r:System.ServiceProcess.dll', '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll', '/r:System.IO.Compression.dll']
    common = ['/target:winexe', f'/win32icon:{ico}', f'/resource:{payload},payload.zip'] + refs + [os.path.join(HERE, 'setup.cs'), os.path.join(BUILD, 'version.cs')]
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f'FleetWarden-Setup-{ver}.exe')
    log('Compiling the installer')
    csc(f'/out:{out}', f'/win32manifest:{os.path.join(HERE, "setup.manifest")}', *common)
    test_manifest = os.path.join(BUILD, 'test.manifest')
    with open(os.path.join(HERE, 'setup.manifest'), encoding='utf-8') as f:
        open(test_manifest, 'w', encoding='utf-8').write(f.read().replace('requireAdministrator', 'asInvoker'))
    csc(f'/out:{os.path.join(BUILD, "setup-test.exe")}', f'/win32manifest:{test_manifest}', *common)
    log(f'Done: {out} ({os.path.getsize(out) / 1048576:.1f} MB)')


if __name__ == '__main__':
    main()
