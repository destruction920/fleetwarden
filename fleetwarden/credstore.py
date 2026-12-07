"""
Encrypted credential store.

Passwords that servers need (an SSH password, a database login, the privilege
password) are kept here instead of in the inventory file.

  * AES-256-GCM, one authenticated envelope for the whole store: any change to the
    file, or the wrong key, makes decryption fail instead of returning garbage
  * the master key is NOT in the data file: it comes from the FLEETWARDEN_MASTER_KEY
    environment variable (base64, 32 bytes) when set - so a secrets manager can supply
    it - and otherwise from <home>/secrets/master.key, created on first use
  * secrets are write-only through the API: nothing here returns a secret except
    `reveal()`, which only the automation layer calls, for the length of one run
  * writes are atomic (temp file + rename); files are created owner-only where the
    operating system supports it
"""
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config

logger = logging.getLogger(__name__)

KINDS = {
    'ssh_password': {'label': 'SSH password', 'fields': ['username', 'password'], 'needs_username': True,
                     'description': 'Operating-system login used to reach a server over SSH.'},
    'database_login': {'label': 'Database login', 'fields': ['username', 'password'], 'needs_username': True,
                       'description': 'A database account (user and password).'},
    'privilege_password': {'label': 'Privilege password', 'fields': ['password'], 'needs_username': False,
                           'description': 'Password of the account used to start and stop the service (root).'},
}
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}$')
USERNAME_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.@\-]{0,63}$')
# format labels bound into every encrypted value: they keep their original name, or saved passwords would not open
_AAD = b'dbfleet-credstore-v1'
_SEAL_AAD = b'dbfleet-sealed-v1'
# other parts of the portal that keep sealed values (alert contact points): called on a key rotation with
# (unseal_with_old_key, seal_with_new_key) so they re-seal what they keep
_resealers = []


def on_rotate(fn):
    _resealers.append(fn)
    return fn


_local = threading.local()


def _temporary():
    return getattr(_local, 'creds', None) or {}


class temporary:
    """Credentials that exist only inside this `with` block and this thread: never written anywhere.
    Used to check a server before it is saved, with the passwords typed in the form."""
    def __init__(self, creds):
        self.creds = creds

    def __enter__(self):
        _local.creds = dict(self.creds)
        return self

    def __exit__(self, *exc):
        _local.creds = None


class CredentialError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


class StoreCorrupt(RuntimeError):
    """The file cannot be decrypted: wrong master key or the file was modified."""


def _secure(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass   # not supported on this filesystem (for example Windows drives)


def _decode_key(text):
    raw = base64.b64decode(text.strip(), validate=True)
    if len(raw) != 32:
        raise ValueError('The master key must be 32 bytes (base64).')
    return raw


def new_master_key():
    return base64.b64encode(secrets.token_bytes(32)).decode('ascii')


class CredentialStore:
    def __init__(self, directory, key=None):
        self.dir = directory
        self.data_path = os.path.join(directory, 'credentials.enc')
        self.key_path = os.path.join(directory, 'master.key')
        self._lock = threading.RLock()
        self._explicit_key = key
        self._key = None

    # -------------------------------------------------------------------- key
    def key_source(self):
        if self._explicit_key or os.environ.get('FLEETWARDEN_MASTER_KEY'):
            return 'environment'
        return 'key file'

    def _load_key(self):
        if self._key:
            return self._key
        env = self._explicit_key or os.environ.get('FLEETWARDEN_MASTER_KEY')
        if env:
            self._key = _decode_key(env)
        else:
            os.makedirs(self.dir, exist_ok=True)
            if not os.path.exists(self.key_path):
                if os.path.exists(self.data_path):
                    raise StoreCorrupt('Stored credentials exist but the master key is missing. Restore master.key or FLEETWARDEN_MASTER_KEY.')
                with open(self.key_path, 'w', encoding='ascii') as f:
                    f.write(new_master_key())
                _secure(self.key_path)
                logger.info('Created a new credential-store master key at %s', self.key_path)
            with open(self.key_path, 'r', encoding='ascii') as f:
                self._key = _decode_key(f.read())
        return self._key

    def key_id(self):
        return hashlib.sha256(self._load_key()).hexdigest()[:12]

    # ----------------------------------------------------- single sealed values
    @staticmethod
    def _seal_with(key, text):
        nonce = secrets.token_bytes(12)
        ct = AESGCM(key).encrypt(nonce, str(text).encode('utf-8'), _SEAL_AAD)
        return 'v1:' + base64.b64encode(nonce + ct).decode('ascii')

    @staticmethod
    def _unseal_with(key, token):
        if not isinstance(token, str) or not token.startswith('v1:'):
            raise StoreCorrupt('A sealed value is not in the expected form.')
        raw = base64.b64decode(token[3:])
        try:
            return AESGCM(key).decrypt(raw[:12], raw[12:], _SEAL_AAD).decode('utf-8')
        except (InvalidTag, ValueError) as exc:
            raise StoreCorrupt('A sealed value could not be decrypted: the master key is wrong or the value was changed.') from exc

    def seal(self, text):
        """One secret (a webhook address with its token, an SMTP password) encrypted with the master key, for another
        file of the portal to keep. Only `unseal` turns it back."""
        return self._seal_with(self._load_key(), text)

    def unseal(self, token):
        return self._unseal_with(self._load_key(), token)

    # ------------------------------------------------------------ persistence
    def _read(self):
        self._load_key()   # fail early on a bad or missing key, even when there is no data yet
        if not os.path.exists(self.data_path):
            return {}
        with open(self.data_path, 'r', encoding='utf-8') as f:
            envelope = json.load(f)
        try:
            plain = AESGCM(self._load_key()).decrypt(base64.b64decode(envelope['nonce']), base64.b64decode(envelope['ct']), _AAD)
        except (InvalidTag, KeyError, ValueError) as exc:
            raise StoreCorrupt('The credential store could not be decrypted: the master key is wrong or the file was changed.') from exc
        return json.loads(plain.decode('utf-8')).get('credentials', {})

    def _write(self, credentials):
        os.makedirs(self.dir, exist_ok=True)
        nonce = secrets.token_bytes(12)
        plain = json.dumps({'credentials': credentials}, separators=(',', ':')).encode('utf-8')
        ct = AESGCM(self._load_key()).encrypt(nonce, plain, _AAD)
        envelope = {'v': 1, 'kid': self.key_id(), 'nonce': base64.b64encode(nonce).decode('ascii'), 'ct': base64.b64encode(ct).decode('ascii')}
        tmp = self.data_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(envelope, f)
        _secure(tmp)
        os.replace(tmp, self.data_path)

    # --------------------------------------------------------------- queries
    @staticmethod
    def _public(c):
        return {'id': c['id'], 'name': c['name'], 'kind': c['kind'], 'username': c.get('username', ''),
                'created_at': c['created_at'], 'updated_at': c['updated_at'], 'created_by': c.get('created_by'),
                'secret_updated_at': c.get('secret_updated_at')}

    def list(self):
        with self._lock:
            return sorted((self._public(c) for c in self._read().values()), key=lambda c: c['name'].lower())

    def find(self, ident):
        """Metadata by id or by (case-insensitive) name, or None."""
        temp = _temporary().get(str(ident))
        if temp is not None:
            return {'id': str(ident), 'name': str(ident), 'kind': temp['kind'], 'username': temp.get('username', ''),
                    'created_at': 0, 'updated_at': 0, 'created_by': None, 'secret_updated_at': 0}
        with self._lock:
            for c in self._read().values():
                if c['id'] == ident or c['name'].lower() == str(ident).lower():
                    return self._public(c)
        return None

    def reveal(self, ident):
        """{'username':..., 'password':...} - for the automation layer only."""
        temp = _temporary().get(str(ident))
        if temp is not None:
            return {'username': temp.get('username', ''), 'password': temp['password']}
        with self._lock:
            for c in self._read().values():
                if c['id'] == ident or c['name'].lower() == str(ident).lower():
                    return {'username': c.get('username', ''), 'password': c['password']}
        return None

    # -------------------------------------------------------------- mutations
    @staticmethod
    def _check(kind, name, username, password, partial=False):
        if kind not in KINDS:
            raise CredentialError('kind', 'Unknown credential type.')
        if name is not None and not NAME_RE.match(name):
            raise CredentialError('name', 'Use 1-63 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit.')
        if KINDS[kind]['needs_username'] and username == '':
            raise CredentialError('username', 'Enter the username.')
        if KINDS[kind]['needs_username'] and username is not None and not USERNAME_RE.match(username):
            raise CredentialError('username', 'The username may contain only letters, digits and . _ @ - (no spaces).')
        if password is not None and not (1 <= len(password) <= 1024 and '\x00' not in password and '\n' not in password):
            raise CredentialError('password', 'The password must be 1-1024 characters on a single line.')
        if not partial:
            if KINDS[kind]['needs_username'] and not username:
                raise CredentialError('username', 'Enter the username.')
            if not password:
                raise CredentialError('password', 'Enter the password.')

    def create(self, name, kind, username, password, user=None):
        name = (name or '').strip()
        username = (username or '').strip() if KINDS.get(kind, {}).get('needs_username') else ''
        self._check(kind, name, username, password)
        with self._lock:
            data = self._read()
            if any(c['name'].lower() == name.lower() for c in data.values()):
                raise CredentialError('name', f'A credential named "{name}" already exists.')
            now = time.time()
            cid = secrets.token_hex(6)
            data[cid] = {'id': cid, 'name': name, 'kind': kind, 'username': username, 'password': password,
                         'created_at': now, 'updated_at': now, 'secret_updated_at': now, 'created_by': user}
            self._write(data)
            return self._public(data[cid])

    def update(self, ident, name=None, username=None, password=None):
        with self._lock:
            data = self._read()
            cur = next((c for c in data.values() if c['id'] == ident), None)
            if cur is None:
                return None
            name = name.strip() if name is not None else None
            username = username.strip() if username is not None else None
            self._check(cur['kind'], name, username, password, partial=True)
            if name and any(c['name'].lower() == name.lower() and c['id'] != cur['id'] for c in data.values()):
                raise CredentialError('name', f'A credential named "{name}" already exists.')
            if name:
                cur['name'] = name
            if username is not None and KINDS[cur['kind']]['needs_username']:
                if not username:
                    raise CredentialError('username', 'Enter the username.')
                cur['username'] = username
            if password:
                cur['password'] = password
                cur['secret_updated_at'] = time.time()
            cur['updated_at'] = time.time()
            self._write(data)
            return self._public(cur)

    def delete(self, ident):
        with self._lock:
            data = self._read()
            if ident not in data:
                return False
            del data[ident]
            self._write(data)
            return True

    def rotate_master_key(self, new_key_b64=None):
        """Re-encrypts everything under a new key and returns it (base64). With the key file
        in use the file is replaced; with an environment key the caller must update the
        environment variable before the next start."""
        with self._lock:
            data = self._read()
            new_text = new_key_b64 or new_master_key()
            new_raw = _decode_key(new_text)
            old_raw = self._load_key()
            for fn in _resealers:
                fn(lambda tok: self._unseal_with(old_raw, tok), lambda txt: self._seal_with(new_raw, txt))
            self._key = new_raw
            self._write(data)
            if self.key_source() == 'key file':
                tmp = self.key_path + '.tmp'
                with open(tmp, 'w', encoding='ascii') as f:
                    f.write(new_text)
                _secure(tmp)
                os.replace(tmp, self.key_path)
            return new_text


_stores = {}


def get_store():
    directory = os.path.join(config.home(), 'secrets')
    if directory not in _stores:
        _stores[directory] = CredentialStore(directory)
    return _stores[directory]
