"""
Native transports: how the portal runs commands on a server. See base.py.

`open_for_server(server, ...)` builds the right one from a server as the API describes it
(its connection method, address, SSH settings, stored credentials).
"""
from .. import credstore
from .base import Result, Transport, TransportError  # noqa: F401
from .containers import DockerTransport, KubernetesTransport, LocalTransport  # noqa: F401
from .ssh import SshTransport  # noqa: F401


def _secret(settings, key):
    name = settings.get(key)
    return credstore.get_store().reveal(name) if name else None


def open_for_server(server, connect_timeout=10):
    """A connected Transport for `server` (the dict api_v1 builds). Raises TransportError."""
    method = server['connection']
    s = {**server['inherited'], **server['settings']}
    address = server['address'] or server['name']
    if method in ('ssh', 'ssh_password'):
        user, password = s.get('ssh_user'), None
        if method == 'ssh_password':
            cred = _secret(s, 'ssh_credential')
            if cred is None:
                raise TransportError('No credential named the chosen SSH login. Create it under Credentials first.')
            user, password = cred['username'], cred['password']
        passphrase = _secret(s, 'ssh_key_passphrase') if method == 'ssh' and s.get('ssh_key') else None
        return SshTransport(address, s.get('ssh_port') or 22, user, key_file=s.get('ssh_key') if method == 'ssh' else None,
                            key_passphrase=(passphrase or {}).get('password'),
                            password=password, jump=s.get('ssh_jump'), jump_key=s.get('ssh_jump_key'), connect_timeout=connect_timeout)
    if method == 'local':
        return LocalTransport()
    if method == 'docker':
        return DockerTransport(address, 'docker')
    if method == 'podman':
        return DockerTransport(address, 'podman')
    if method == 'kubernetes':
        return KubernetesTransport(address, s.get('namespace'))
    raise TransportError(f'The connection method "{method}" has no command transport.')
