import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """An isolated product home: its own data dir and its own EMPTY inventory.
    Tests must never read the developer's real inventory or any real server."""
    for var in ('FLEETWARDEN_HOME', 'FLEETWARDEN_ROOT', 'FLEETWARDEN_INVENTORY',
                'FLEETWARDEN_HOST', 'FLEETWARDEN_PORT'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('FLEETWARDEN_NO_BACKGROUND_CHECKS', '1')        # each test checks servers only when it asks to
    from fleetwarden import config, engines, secrets_vault
    config.init(home=str(tmp_path / 'home'))
    engines.reload()
    secrets_vault.clear()
    yield str(tmp_path / 'home')
    secrets_vault.clear()
