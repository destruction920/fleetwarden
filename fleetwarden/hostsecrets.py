"""
Which stored credentials a server uses. A server (or the fleet defaults) names credentials by id in the
server list; this module answers "who uses this credential" so one that is in use cannot be deleted.
The secrets themselves are read from the credential store (credstore.py) only at the moment they are needed.
"""
from . import config
from .fleet_store import FleetStore

# setting that holds the credential id
SSH_CREDENTIAL = 'ssh_credential'
SERVICE_CREDENTIAL = 'service_credential'
PRIVILEGE_CREDENTIAL = 'privilege_credential'
DB_CREDENTIAL = 'db_credential'
READER_CREDENTIAL = 'reader_credential'
KEY_PASSPHRASE = 'ssh_key_passphrase'
CREDENTIAL_VARS = (SSH_CREDENTIAL, SERVICE_CREDENTIAL, PRIVILEGE_CREDENTIAL, DB_CREDENTIAL, READER_CREDENTIAL, KEY_PASSPHRASE)


def _groups():
    return FleetStore.load(config.inventory_path()).to_dict()['groups']


def credential_usage():
    """{credential id: [places that use it]}"""
    usage = {}
    for group in _groups().values():
        for var, value in (group.get('group_vars') or {}).items():
            if var in CREDENTIAL_VARS and value:
                usage.setdefault(value, []).append('fleet defaults')
        for host in group['hosts']:
            for var in CREDENTIAL_VARS:
                if host['vars'].get(var):
                    usage.setdefault(host['vars'][var], []).append(host['name'])
    return {k: sorted(set(v)) for k, v in usage.items()}
