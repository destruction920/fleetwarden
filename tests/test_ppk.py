"""PuTTY keys (.ppk): every key below was made by PuTTYgen 0.78 (see fixtures/ppk), so this checks the real format."""
import os
import shutil

import paramiko
import pytest

from fleetwarden import diagnosis
from fleetwarden.transport import TransportError, ppk
from fleetwarden.transport.ssh import _load_key

F = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'ppk')
PASS = 'Ppk-pass-1'


def _pub(name):
    return open(os.path.join(F, name), encoding='utf-8').read().split()[1]


@pytest.mark.parametrize('version', [2, 3])
@pytest.mark.parametrize('kind,name', [('rsa', 'ssh-rsa'), ('ed25519', 'ssh-ed25519'), ('ecdsa', 'ecdsa-sha2-nistp256')])
def test_every_key_type_and_version_loads_and_matches_its_public_key(version, kind, name):
    key = _load_key(os.path.join(F, f'v{version}_{kind}.ppk'))
    assert key.get_name() == name and key.get_base64() == _pub(f'{kind}.pub')
    assert key.can_sign()


@pytest.mark.parametrize('version', [2, 3])
def test_a_passphrase_protected_key_needs_the_right_passphrase(version, tmp_path):
    path = os.path.join(F, f'v{version}_encrypted.ppk')
    assert _load_key(path, PASS).get_base64() == _pub('encrypted.pub')
    for given, expected in ((None, 'none was given'), ('wrong-pass', 'incorrect passphrase')):
        with pytest.raises(TransportError) as exc:
            _load_key(path, given)
        assert expected in exc.value.text
        d = diagnosis.diagnose(exc.value.text, 'ssh')
        assert d['code'] == 'ssh.key_passphrase' and 'Key passphrase' in ' '.join(d['fixes'])


def test_a_damaged_file_is_reported_as_damaged_not_as_a_wrong_passphrase(tmp_path):
    src = open(os.path.join(F, 'v3_ed25519.ppk'), encoding='utf-8').read()
    broken = src.replace('Private-MAC: ', 'Private-MAC: 00', 1)
    path = tmp_path / 'broken.ppk'
    path.write_text(broken, encoding='utf-8')
    with pytest.raises(TransportError) as exc:
        _load_key(str(path))
    assert 'invalid format' in exc.value.text and 'damaged' in exc.value.text
    assert diagnosis.diagnose(exc.value.text, 'ssh')['code'] == 'ssh.key_missing'


def test_unsupported_variants_say_what_to_do(tmp_path):
    src = open(os.path.join(F, 'v3_encrypted.ppk'), encoding='utf-8').read().replace('Key-Derivation: Argon2id', 'Key-Derivation: Argon2i')
    path = tmp_path / 'argon2i.ppk'
    path.write_text(src, encoding='utf-8')
    with pytest.raises(TransportError) as exc:
        _load_key(str(path), PASS)
    assert 'Argon2i' in exc.value.text and 'Argon2id' in exc.value.text
    path.write_text('PuTTY-User-Key-File-9: ssh-rsa\n', encoding='utf-8')
    with pytest.raises(TransportError) as exc:
        _load_key(str(path))
    assert 'version 9' in exc.value.text


def test_windows_line_endings_are_fine(tmp_path):
    path = tmp_path / 'crlf.ppk'
    path.write_bytes(open(os.path.join(F, 'v3_rsa.ppk'), 'rb').read().replace(b'\n', b'\r\n'))
    assert _load_key(str(path)).get_base64() == _pub('rsa.pub')


def test_openssh_keys_with_a_passphrase_work_too(tmp_path):
    key = paramiko.Ed25519Key.from_private_key_file  # noqa: F841 - make sure the class exists in this paramiko
    rsa = paramiko.RSAKey.generate(2048)
    path = str(tmp_path / 'id_rsa')
    rsa.write_private_key_file(path, password='Open-pass-1')
    assert _load_key(path, 'Open-pass-1').get_base64() == rsa.get_base64()
    with pytest.raises(TransportError) as exc:
        _load_key(path)
    assert diagnosis.diagnose(exc.value.text, 'ssh')['code'] == 'ssh.key_passphrase'


def test_is_ppk_only_by_content(tmp_path):
    p = tmp_path / 'looks.ppk'
    p.write_text('-----BEGIN OPENSSH PRIVATE KEY-----\n', encoding='utf-8')
    assert ppk.is_ppk(str(p)) is False
    shutil.copy(os.path.join(F, 'v2_rsa.ppk'), tmp_path / 'no_extension')
    assert ppk.is_ppk(str(tmp_path / 'no_extension')) is True
