"""
Reads PuTTY private key files (.ppk), versions 2 and 3, so a key made with PuTTYgen works as it is:
no conversion to OpenSSH format is needed.

Supported: RSA, Ed25519 and ECDSA (nistp256/384/521) keys, unencrypted or protected with a passphrase
(version 3 with Argon2id, which is PuTTYgen's default, and version 2). The file's integrity code is
always checked, so a wrong passphrase and a damaged file are told apart.

Only the cryptography library is used; the key is handed to paramiko in its own format.
"""
import base64
import hashlib
import hmac
import io
import struct

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = 'PuTTY-User-Key-File-'
_CURVES = {'nistp256': ec.SECP256R1(), 'nistp384': ec.SECP384R1(), 'nistp521': ec.SECP521R1()}


class PpkError(ValueError):
    """kind: 'format' (damaged or unsupported), 'passphrase_needed', 'passphrase_wrong'."""
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def is_ppk(path):
    try:
        with open(path, 'rb') as f:
            return f.read(len(MAGIC)) == MAGIC.encode()
    except OSError:
        return False


class _Reader:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def string(self):
        if self.pos + 4 > len(self.data):
            raise PpkError('format', 'the key data is shorter than it should be')
        (n,) = struct.unpack('>I', self.data[self.pos:self.pos + 4])
        self.pos += 4
        if self.pos + n > len(self.data):
            raise PpkError('format', 'the key data is shorter than it should be')
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def mpint(self):
        return int.from_bytes(self.string(), 'big', signed=False)


def _ssh_string(b):
    return struct.pack('>I', len(b)) + b


def parse(text):
    """The fields of a .ppk file: {'version', 'algorithm', 'encryption', 'comment', 'public', 'private', 'mac', ...}."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    fields, i = {}, 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        key, sep, value = line.partition(': ')
        if not sep:
            raise PpkError('format', f'unexpected line {i}')
        if key in ('Public-Lines', 'Private-Lines'):
            try:
                count = int(value)
            except ValueError:
                raise PpkError('format', f'"{key}" is not a number') from None
            blob = ''.join(lines[i:i + count])
            i += count
            try:
                fields[key.split('-')[0].lower()] = base64.b64decode(blob, validate=True)
            except ValueError:
                raise PpkError('format', f'the {key.split("-")[0].lower()} key data is not valid base64') from None
        else:
            fields[key] = value.strip()
    head = next((k for k in fields if k.startswith(MAGIC)), None)
    if head is None:
        raise PpkError('format', 'this is not a PuTTY key file')
    version = head[len(MAGIC):]
    if version not in ('2', '3'):
        raise PpkError('format', f'PuTTY key file version {version} is not supported (versions 2 and 3 are)')
    for need in ('Encryption', 'public', 'private', 'Private-MAC'):
        if need not in fields:
            raise PpkError('format', f'the "{need}" part is missing')
    return {'version': int(version), 'algorithm': fields[head], 'encryption': fields['Encryption'], 'comment': fields.get('Comment', ''),
            'public': fields['public'], 'private': fields['private'], 'mac': fields['Private-MAC'].lower(), 'fields': fields}


def _keys(p, passphrase):
    """(cipher key, iv, mac key, mac hash) for this file and passphrase."""
    pw = (passphrase or '').encode('utf-8')
    if p['version'] == 2:      # the PuTTY v2 file format is defined with SHA-1; such files are read here, never written
        mac_key = hashlib.sha1(b'putty-private-key-file-mac-key' + (pw if p['encryption'] != 'none' else b'')).digest()  # nosec B324
        cipher_key = (hashlib.sha1(b'\0\0\0\0' + pw).digest() + hashlib.sha1(b'\0\0\0\1' + pw).digest())[:32]  # nosec B324
        return cipher_key, b'\0' * 16, mac_key, hashlib.sha1
    if p['encryption'] == 'none':
        return None, None, b'', hashlib.sha256
    f = p['fields']
    flavour = f.get('Key-Derivation', '')
    if flavour != 'Argon2id':
        raise PpkError('format', f'the key is protected with {flavour or "an unknown method"}; only Argon2id (PuTTYgen\'s default) is supported')
    try:
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
        out = Argon2id(salt=bytes.fromhex(f['Argon2-Salt']), length=80, iterations=int(f['Argon2-Passes']),
                       lanes=int(f['Argon2-Parallelism']), memory_cost=int(f['Argon2-Memory'])).derive(pw)
    except (KeyError, ValueError) as exc:
        raise PpkError('format', f'the passphrase settings in the file are damaged ({exc})') from None
    return out[:32], out[32:48], out[48:], hashlib.sha256


def _private_key(algorithm, public, private):
    pub, priv = _Reader(public), _Reader(private)
    if pub.string().decode('ascii', 'replace') != algorithm:
        raise PpkError('format', 'the public key does not match the key type')
    if algorithm == 'ssh-rsa':
        e, n = pub.mpint(), pub.mpint()
        d, p, q, iqmp = priv.mpint(), priv.mpint(), priv.mpint(), priv.mpint()
        return rsa.RSAPrivateNumbers(p, q, d, d % (p - 1), d % (q - 1), iqmp, rsa.RSAPublicNumbers(e, n)).private_key()
    if algorithm == 'ssh-ed25519':
        pub.string()
        return ed25519.Ed25519PrivateKey.from_private_bytes(priv.string()[:32])
    if algorithm.startswith('ecdsa-sha2-'):
        curve = _CURVES.get(pub.string().decode('ascii', 'replace'))
        if curve is None:
            raise PpkError('format', f'the curve of this {algorithm} key is not supported')
        return ec.derive_private_key(priv.mpint(), curve)
    raise PpkError('format', f'{algorithm} keys are not supported (RSA, Ed25519 and ECDSA are)')


def load(path, passphrase=None):
    """A paramiko key from a .ppk file. Raises PpkError."""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            p = parse(f.read())
    except OSError as exc:
        raise PpkError('format', str(exc)) from None
    if p['encryption'] not in ('none', 'aes256-cbc'):
        raise PpkError('format', f'encryption "{p["encryption"]}" is not supported')
    encrypted = p['encryption'] != 'none'
    if encrypted and not passphrase:
        raise PpkError('passphrase_needed', 'this key is protected with a passphrase, and none was given')
    cipher_key, iv, mac_key, digest = _keys(p, passphrase)
    private = p['private']
    if encrypted:
        if len(private) % 16:
            raise PpkError('format', 'the encrypted key data has the wrong length')
        dec = Cipher(algorithms.AES(cipher_key), modes.CBC(iv)).decryptor()
        private = dec.update(private) + dec.finalize()
    signed = b''.join(_ssh_string(x) for x in (p['algorithm'].encode(), p['encryption'].encode(), p['comment'].encode(), p['public'], private))
    if not hmac.compare_digest(hmac.new(mac_key, signed, digest).hexdigest(), p['mac']):
        if encrypted:
            raise PpkError('passphrase_wrong', 'incorrect passphrase supplied to decrypt private key')
        raise PpkError('format', 'the file is damaged (its integrity check does not match)')
    key = _private_key(p['algorithm'], p['public'], private)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()).decode()
    cls = {'ssh-rsa': paramiko.RSAKey, 'ssh-ed25519': paramiko.Ed25519Key}.get(p['algorithm'], paramiko.ECDSAKey)
    loaded = cls.from_private_key(io.StringIO(pem))
    if loaded.asbytes() != p['public']:
        raise PpkError('format', 'the private key does not belong to the public key in the same file')
    return loaded
