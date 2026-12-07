"""
Safe replacement of a file on a server, with proof that nothing changed except what was asked for.

Every file the portal backs up and rewrites (postgresql.conf, pg_hba.conf, the MySQL / MariaDB configuration block,
package-source files) goes through here:
  1. checksum (SHA-256, computed ON the server) of the original;
  2. backup copy, whose checksum must equal the original's;
  3. the new content written from an exact upload, whose checksum on the server must equal what the portal meant;
  4. both files read back byte for byte (each proven by its checksum) and compared line by line in full: every line
     that differs must be one of the requested changes; anything else (a missing, altered or extra line) puts the
     backup back - its checksum checked again - and the change fails, naming those lines.
Restoring a backup (rollback, undo) also checks the checksum afterwards.
The checksums are computed on the server, so the check sees the files as they are on disk, whatever the transport.
"""
import base64
import binascii
import difflib
import hashlib
import re
import time

from .ops import OpError, _stage
from .transport.base import quote

_SHA = re.compile(r'\b([0-9a-f]{64})\b')


def checksum(t, run, path):
    """SHA-256 of a file, computed on the server (None when it cannot be read)."""
    r = run(t, f'sha256sum {quote(path)} 2>/dev/null', timeout=120)
    m = _SHA.search(r.out or '')
    return m.group(1) if r.rc == 0 and m else None


def backup(t, run, path, log, copy=None):
    """Copies `path` beside itself and proves the copy is identical. -> (backup path, checksum)."""
    before = checksum(t, run, path)
    if not before:
        raise OpError(f'The checksum of {path} could not be read (is sha256sum installed?). Nothing was changed.')
    copy = copy or f'{path}.fleetwarden_bkp_{time.strftime("%Y%m%d_%H%M%S")}'
    r = run(t, f'cp -p {quote(path)} {quote(copy)}', timeout=60)
    if r.rc != 0:
        raise OpError((r.text or '').strip()[:300] or f'Could not back up {path}. Nothing was changed.')
    if checksum(t, run, copy) != before:
        run(t, f'rm -f {quote(copy)}', timeout=30)
        raise OpError(f'The backup copy of {path} is not identical to it. Nothing was changed.')
    log(f'Backup: {copy} (SHA-256 {before[:16]}..., identical to the original)')
    return copy, before


def write(t, run, path, content, log):
    """Writes `content` (text) to `path` from an exact upload and proves the file now holds exactly that."""
    data = content.encode('utf-8')
    want = hashlib.sha256(data).hexdigest()
    staged = _stage(t, data)
    try:
        r = run(t, f'cat {quote(staged)} > {quote(path)}', timeout=60)
    finally:
        t.run('rm -f ' + quote(staged))
    if r.rc != 0:
        raise OpError((r.text or '').strip()[:300] or f'Could not write {path}')
    got = checksum(t, run, path)
    if got != want:
        raise OpError(f'{path} does not hold what the portal wrote (SHA-256 {str(got)[:16]} instead of {want[:16]}).')
    log(f'Written: {path} (SHA-256 {got[:16]}..., exactly what the portal meant to write)')
    return got


_BEGIN, _END = 'FLEETWARDEN-DATA-BEGIN', 'FLEETWARDEN-DATA-END'


def marked(cmd):
    """`cmd` with its output between two marker lines: whatever the account's login prints around it ("Last login",
    a message of the day, an echo in .bash_profile - su - runs a login shell) can then be told apart from the data."""
    return f'echo {_BEGIN}; {cmd} && echo {_END}'               # no end marker when the command failed


_B64_LINE = re.compile(r'^[A-Za-z0-9+/]+={0,2}$')


def b64_data(out):
    """The bytes of the base64 lines that follow the begin marker, up to the first line that is not base64 (the end
    marker, or anything else a server prints). None when there are none. Whoever uses it proves the bytes by a
    checksum, so taking the lines generously can never let a wrong copy through."""
    text = (out or '').replace('\r', '')
    a = text.rfind(_BEGIN + '\n')
    if a < 0:
        return None
    lines = []
    for line in text[a + len(_BEGIN) + 1:].split('\n'):
        line = line.strip()
        if not _B64_LINE.match(line):
            break
        lines.append(line)
    if not lines:
        return b'' if text[a + len(_BEGIN) + 1:].lstrip('\n').startswith(_END) else None
    try:
        return base64.b64decode(''.join(lines), validate=True)
    except (ValueError, binascii.Error):
        return None


def _what_came(r):
    """What came back, in a few words, for an error message (to see why a read did not work)."""
    text = (r.out or '').replace('\r', '')
    return (f'exit code {r.rc}, {len(text)} characters, begin mark {"seen" if _BEGIN in text else "missing"}, '
            f'end mark {"seen" if _END in text else "missing"}, ends with: {text[-120:]!r}')


def read_exact(t, run, path, sha):
    """The file's exact bytes (sent as base64 after a marker, so no terminal and no login message can alter them),
    proven by its checksum on the server."""
    r = run(t, marked(f'base64 {quote(path)}'), timeout=120)
    data = b64_data(r.out)
    if data is None:
        raise OpError(f'{path} could not be read back for the line check. Nothing was changed. ({_what_came(r)})')
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        raise OpError(f'{path} read back with a different checksum ({got[:16]} instead of {sha[:16]}, {len(data)} bytes): it may have '
                      f'been changed at the same moment. Nothing was changed; try again. ({_what_came(r)})')
    return data.decode('utf-8', 'replace')


def read(t, run, path):
    """A file's exact text, as the start of an edit: read byte for byte and proven by its checksum on the server
    (a plain read through a terminal can lose the last newline or turn line ends around)."""
    sha = checksum(t, run, path)
    if not sha:
        raise OpError(f'Could not read {path} (or compute its checksum: is sha256sum installed?).')
    return read_exact(t, run, path, sha)


def changed_lines(t, run, old, old_sha, new, new_sha):
    """Every line that differs between two files on the server: [('-', line), ('+', line)]. Both files are read
    byte for byte (checksums proven) and compared in full; works on servers without diff."""
    a = read_exact(t, run, old, old_sha).split('\n')
    b = read_exact(t, run, new, new_sha).split('\n')
    # autojunk off: with it, lines common in config files (blank, "#") are skipped when matching, and the result
    # shows blank lines moved around that did not move
    lines = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != 'equal':
            lines += [('-', x) for x in a[i1:i2]] + [('+', x) for x in b[j1:j2]]
    return lines


def restore(t, run, copy, path, expected, log):
    """Puts a backup copy back and proves the file is the original again."""
    r = run(t, f'cat {quote(copy)} > {quote(path)}', timeout=60)
    if r.rc != 0:
        raise OpError((r.text or '').strip()[:300] or f'Could not put {copy} back.')
    got = checksum(t, run, path)
    if expected and got != expected:
        raise OpError(f'{path} was put back from {copy}, but its checksum ({str(got)[:16]}) is not the original\'s ({expected[:16]}). Check the file by hand.')
    log(f'Put back: {path} from {copy} (SHA-256 {str(got)[:16]}..., the original)')


def replace(t, run, path, content, allowed, log, describe='the requested changes', copy=None):
    """The whole safe replacement: backup (proven identical), write (proven exact), every changed line checked
    against `allowed(sign, line)`; anything else -> the original back (proven) and OpError naming the lines.
    -> {'file', 'backup', 'sha_before', 'sha_after', 'changed'}."""
    copy, before = backup(t, run, path, log, copy)
    try:
        after = write(t, run, path, content, log)
    except OpError:
        restore(t, run, copy, path, before, log)
        raise
    try:
        diff = changed_lines(t, run, copy, before, path, after)
    except OpError:
        restore(t, run, copy, path, before, log)
        raise
    unexpected = [f'{s} {line}' for s, line in diff if not allowed(s, line)]
    if unexpected:
        log('Lines other than ' + describe + ' would have changed:')
        for u in unexpected[:20]:
            log('  ' + u)
        restore(t, run, copy, path, before, log)
        raise OpError(f'Rolled back: lines other than {describe} would have changed in {path} ({len(unexpected)} line(s), e.g. '
                      f'"{unexpected[0][:120]}"). The original file is back (checksum verified); nothing was applied.')
    log(f'Checked line by line (both files read back exactly): only {describe} differ from the backup ({len(diff)} line(s)); every other line is identical.')
    for s, line in diff[:40]:
        log(f'  {s} {line}')
    return {'file': path, 'backup': copy, 'sha_before': before, 'sha_after': after, 'changed': [f'{s} {line}' for s, line in diff][:200]}
