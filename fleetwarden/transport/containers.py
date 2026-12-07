"""
Transports that need no network login: this machine, Docker, Podman and Kubernetes.

They run the tool's own command line (docker exec, podman exec, kubectl exec) as a subprocess of the
portal. That works the same on Windows, Linux and macOS: no WSL and no automation layer in between.
Extra folders to search for the tools can be given with FLEETWARDEN_PATH_PREFIX.
"""
import os
import shutil
import subprocess

from .base import Result, Transport, TransportError, quote


def find_tool(name):
    """The full path of docker / podman / kubectl, honouring FLEETWARDEN_PATH_PREFIX."""
    prefix = os.environ.get('FLEETWARDEN_PATH_PREFIX', '').strip()
    path = (prefix + os.pathsep + os.environ.get('PATH', '')) if prefix else None
    found = None
    if os.name == 'nt':
        # a bare "docker" file next to docker.exe is a helper script for WSL, not something Windows can run
        for ext in ('.exe', '.cmd', '.bat', '.com'):
            found = shutil.which(name + ext, path=path)
            if found:
                break
    else:
        found = shutil.which(name, path=path)
    if not found:
        raise TransportError(f'{name}: command not found')
    return found


def _run(argv, stdin, timeout):
    try:
        p = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise TransportError(f'Connection timed out: the command took longer than {timeout}s.') from exc
    except FileNotFoundError as exc:
        raise TransportError(f'{os.path.basename(argv[0])}: command not found') from exc
    except OSError as exc:
        raise TransportError(str(exc)) from exc
    return Result(p.returncode, p.stdout.decode('utf-8', 'replace'), p.stderr.decode('utf-8', 'replace'))


def _stream(argv, sink, stdin, idle_timeout, source, err_sink=None):
    """Runs argv, gives its output to sink chunk by chunk; input: `stdin` bytes, then the file `source`."""
    import threading
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise TransportError(f'{os.path.basename(argv[0])}: command not found') from exc
    err = bytearray()

    def feed():
        try:
            if stdin:
                p.stdin.write(stdin)
            if source is not None:
                for block in iter(lambda: source.read(65536), b''):
                    p.stdin.write(block)
        except OSError:
            pass
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass

    def errors():
        for block in iter(lambda: p.stderr.read1(65536) if hasattr(p.stderr, 'read1') else p.stderr.read(65536), b''):
            if err_sink:
                err_sink(block)
            err.extend(block)
            del err[:-200000]
    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=errors, daemon=True).start()
    for block in iter(lambda: p.stdout.read(262144), b''):
        sink(block)
    p.wait()
    return Result(p.returncode, '', err.decode('utf-8', 'replace'))


class _CommandTransport(Transport):
    """Shared behaviour: build an argv that runs `sh -c command` somewhere, optionally as another user."""

    def _argv(self, command, user=None, interactive=False):
        raise NotImplementedError

    def run(self, command, *, timeout=60, stdin=None):
        return _run(self._argv(command, None, stdin is not None), stdin, timeout)

    def run_as(self, user, command, *, timeout=60, stdin=None, method='su', password=None, on_output=None):
        return _run(self._argv(command, user, stdin is not None), stdin, timeout)

    def stream(self, command, sink, *, stdin=None, idle_timeout=300, source=None, err_sink=None):
        return _stream(self._argv(command, None, True), sink, stdin, idle_timeout, source, err_sink)

    def put(self, remote_path, data, mode=0o600):
        r = _run(self._argv(f'umask 077; cat > {quote(remote_path)} && chmod {mode:o} {quote(remote_path)}', None, True), data, 60)
        if r.rc != 0:
            raise TransportError(f'Could not write {remote_path}: {r.text}')

    def get(self, remote_path):
        argv = self._argv(f'cat {quote(remote_path)}', None, False)
        try:
            p = subprocess.run(argv, capture_output=True, timeout=60)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise TransportError(f'Could not read {remote_path}: {exc}') from exc
        if p.returncode != 0:
            raise TransportError(f'Could not read {remote_path}: {p.stderr.decode("utf-8", "replace")}')
        return p.stdout


class DockerTransport(_CommandTransport):
    """docker exec / podman exec. The account switch is the CLI's own --user, so no password is needed."""
    def __init__(self, container, tool='docker'):
        self.container, self.tool = container, tool
        self.name = tool
        self.cli = find_tool(tool)

    def _argv(self, command, user=None, interactive=False):
        argv = [self.cli, 'exec']
        if interactive:
            argv.append('-i')
        if user:
            argv += ['--user', user]
        return argv + [self.container, 'sh', '-c', command]


class KubernetesTransport(_CommandTransport):
    """kubectl exec. Switching accounts uses su inside the pod, which works when the container runs as root."""
    name = 'kubernetes'

    def __init__(self, pod, namespace=None):
        self.pod, self.namespace = pod, namespace
        self.cli = find_tool('kubectl')

    def _argv(self, command, user=None, interactive=False):
        argv = [self.cli, 'exec']
        if interactive:
            argv.append('-i')
        if self.namespace:
            argv += ['-n', self.namespace]
        argv += [self.pod, '--']
        if user:
            command = f'su - {quote(user)} -s /bin/sh -c {quote(command)}'
        return argv + ['sh', '-c', command]


class LocalTransport(Transport):
    """The machine that runs the portal (Linux and macOS)."""
    name = 'local'

    def __init__(self):
        if os.name == 'nt':
            raise TransportError('The "This machine" connection is available when the portal runs on Linux or macOS. '
                                 'Use SSH or Docker to reach a database from Windows.')

    def run(self, command, *, timeout=60, stdin=None):
        return _run(['/bin/sh', '-c', command], stdin, timeout)

    def stream(self, command, sink, *, stdin=None, idle_timeout=300, source=None, err_sink=None):
        return _stream(['/bin/sh', '-c', command], sink, stdin, idle_timeout, source, err_sink)

    def run_as(self, user, command, *, timeout=60, stdin=None, method='su', password=None, on_output=None):
        if os.geteuid() == 0:
            return _run(['su', '-', user, '-s', '/bin/sh', '-c', command], stdin, timeout)
        return _run(['sudo', '-n', '-u', user, '--', 'sh', '-c', command], stdin, timeout)

    def put(self, remote_path, data, mode=0o600):
        try:
            with open(remote_path, 'wb') as f:
                f.write(data)
            os.chmod(remote_path, mode)
        except OSError as exc:
            raise TransportError(f'Could not write {remote_path}: {exc}') from exc

    def get(self, remote_path):
        try:
            with open(remote_path, 'rb') as f:
                return f.read()
        except OSError as exc:
            raise TransportError(f'Could not read {remote_path}: {exc}') from exc
