"""
Transport: one small interface for "run a command on the server and move a file".

Every way of reaching a server (SSH, this machine, Docker, Podman, Kubernetes) implements it, so the
rest of the portal never knows or cares which one is in use. This replaces the automation layer that
used to sit between the portal and the servers.

Errors: a failure to reach or log in raises TransportError carrying text written like the standard
tools' own messages (OpenSSH, docker, kubectl), which diagnosis.py explains. A command that runs and
exits non-zero is NOT an error: it is a Result with rc != 0.
"""
import shlex
from dataclasses import dataclass


class TransportError(Exception):
    """The server could not be reached, logged in to, or the command could not be started."""
    def __init__(self, text):
        super().__init__(text)
        self.text = text


@dataclass
class Result:
    rc: int
    out: str
    err: str = ''

    @property
    def ok(self):
        return self.rc == 0

    @property
    def text(self):
        return (self.err.strip() + ('\n' if self.err.strip() and self.out.strip() else '') + self.out.strip()).strip()


def quote(arg):
    return shlex.quote(str(arg))


def join(argv):
    """A shell command line from an argument list (every part quoted)."""
    return ' '.join(quote(a) for a in argv)


class Transport:
    """Subclasses implement run(), put(), get() and close()."""
    name = 'transport'

    def run(self, command, *, timeout=60, stdin=None):
        """Runs `command` (a shell command line) as the login user. -> Result"""
        raise NotImplementedError

    def run_as(self, user, command, *, timeout=60, stdin=None, method='su', password=None, on_output=None):
        """Runs `command` as another account (the database service account, or root). -> Result"""
        raise NotImplementedError

    def stream(self, command, sink, *, stdin=None, idle_timeout=300, source=None, err_sink=None):
        """Runs `command` as the login user and hands its standard output, chunk by chunk, to `sink(bytes)`
        (`err_sink(bytes)`, when given, receives its messages - standard error - as they come)
        (a backup file is written while it arrives, never held in memory). `source` is an open binary file whose
        content is sent as the command's input after `stdin` (to give a backup file back to pg_restore).
        Fails when nothing arrives for `idle_timeout` seconds. -> Result (out is empty; err holds the messages)"""
        raise TransportError(f'{self.name}: streaming is not available for this connection.')

    def put(self, remote_path, data, mode=0o600):
        raise NotImplementedError

    def get(self, remote_path):
        raise NotImplementedError

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ----------------------------------------------------------------- helpers
    def check(self, timeout=30):
        """Proves a command can run: raises TransportError with the tool's own message otherwise."""
        result = self.run('echo fleetwarden-ok', timeout=timeout)
        if result.rc != 0 or 'fleetwarden-ok' not in result.out:
            raise TransportError(result.text or f'The command exited with code {result.rc}.')

    def read_text(self, remote_path):
        return self.get(remote_path).decode('utf-8', 'replace')
