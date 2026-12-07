import os

import pytest

from fleetwarden import config


def test_new_install_has_an_empty_server_list_and_no_sample_servers(home):
    import json
    data = json.load(open(config.inventory_path(), encoding='utf-8'))
    assert data['groups']['db_fleet'] == {'hosts': [], 'group_vars': {}}


def test_the_product_contains_no_trace_of_the_old_automation_tool():
    """The product must not mention, call or depend on it anywhere (source, UI, data, packaging)."""
    word = 'ans' + 'ible'
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hits = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ('.venv', '.git', '__pycache__', '.pytest_cache', 'node_modules')]
        for f in files:
            path = os.path.join(folder, f)
            if f.endswith(('.pyc', '.png', '.ico', '.woff', '.woff2')):
                continue
            try:
                text = open(path, encoding='utf-8').read().lower()
            except (UnicodeDecodeError, OSError):
                continue
            if word in text or word in f.lower():
                hits.append(os.path.relpath(path, root))
    assert hits == [], f'still mentioned in: {hits}'


def test_state_lives_under_home_only(home):
    assert config.runtime_dir().startswith(home)
    assert config.inventory_path().startswith(home)


def test_default_listen_address_is_loopback(home):
    assert config.listen_address() == ('127.0.0.1', 8080)


def test_environment_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv('FLEETWARDEN_HOST', '0.0.0.0')
    monkeypatch.setenv('FLEETWARDEN_PORT', '9001')
    config.init(home=str(tmp_path / 'h2'))
    assert config.listen_address() == ('0.0.0.0', 9001)


def test_settings_defaults_and_update(home):
    assert config.get_settings()['product_name'] == 'FleetWarden'
    config.update_settings({'product_name': 'Acme Data Portal', 'inventory_group': 'prod_dbs'})
    got = config.get_settings()
    assert got['product_name'] == 'Acme Data Portal'
    assert got['inventory_group'] == 'prod_dbs'
    assert 'default_engine' not in got


@pytest.mark.parametrize('changes,fragment', [
    ({'nope': 'x'}, 'unknown setting'),
    ({'product_name': ''}, 'non-empty'),
    ({'product_name': 'x' * 61}, 'too long'),
    ({'inventory_group': '1bad'}, 'letters, digits'),
    ({'inventory_group': 'has space'}, 'letters, digits'),
    ({'default_engine': 'oracle'}, 'unknown setting'),
    ({'product_name': 5}, 'non-empty'),
    ('notadict', 'object'),
])
def test_settings_validation(home, changes, fragment):
    with pytest.raises(ValueError) as exc:
        config.update_settings(changes)
    assert fragment in str(exc.value)


def test_failed_update_changes_nothing(home):
    with pytest.raises(ValueError):
        config.update_settings({'product_name': 'Fine', 'inventory_group': '9bad'})
    assert config.get_settings()['product_name'] == 'FleetWarden'


def test_corrupt_settings_file_falls_back_to_defaults(home):
    with open(os.path.join(home, 'settings.json'), 'w', encoding='utf-8') as f:
        f.write('{not json')
    assert config.get_settings()['product_name'] == 'FleetWarden'


def test_a_second_copy_cannot_start_on_a_port_already_in_use(tmp_path):
    import socket
    from fleetwarden.__main__ import main, port_is_free
    with socket.socket() as busy:
        busy.bind(('127.0.0.1', 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert port_is_free('127.0.0.1', port) is False
        assert main(['--port', str(port), '--home', str(tmp_path / 'h')]) == 1
    assert port_is_free('127.0.0.1', port) is True
