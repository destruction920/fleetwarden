import copy
import os

import pytest
import yaml

from fleetwarden import engines


def test_builtin_engines_load(home):
    assert set(engines.engine_ids()) >= {'postgresql', 'mysql', 'mariadb'}
    assert engines.load_errors() == {}


@pytest.mark.parametrize('engine_id', ['postgresql', 'mysql', 'mariadb'])
def test_each_builtin_profile_is_valid(home, engine_id):
    assert engines.validate(engines.get(engine_id)) == []


def test_mariadb_is_in_the_mysql_family(home):
    assert engines.get('mariadb')['family'] == 'mysql'
    assert engines.get('mysql')['family'] == 'mysql'
    assert engines.get('postgresql')['family'] == 'postgresql'


def test_unknown_engine_is_a_clear_error(home):
    with pytest.raises(engines.ProfileError) as exc:
        engines.get('oracle')
    assert 'postgresql' in str(exc.value)


def test_public_view_leaks_no_commands_or_paths(home):
    view = engines.public_view(engines.get('postgresql'))
    flat = repr(view)
    assert '/usr/' not in flat and 'psql' not in flat and 'sql' not in view


def test_feature_flags_are_honest_about_unfinished_work(home):
    for engine in ('postgresql', 'mysql', 'mariadb'):           # built and tested on real servers of each engine
        assert engines.get(engine)['features']['parameters_set'] is True
    assert engines.get('mariadb')['features']['backup_status'] is False


def _good():
    return copy.deepcopy(engines.get('postgresql'))


@pytest.mark.parametrize('mutate,fragment', [
    (lambda p: p.pop('id'), 'id must be'),
    (lambda p: p.update(id='Bad-Id'), 'id must be'),
    (lambda p: p.update(schema=99), 'schema must be'),
    (lambda p: p.update(default_port=0), 'default_port'),
    (lambda p: p.update(default_port=True), 'default_port'),
    (lambda p: p['service'].update(unit_candidates=[]), 'service.unit_candidates'),
    (lambda p: p['service'].update(unit_candidates=['x-{bogus}']), 'unknown placeholder'),
    (lambda p: p['client'].update(binaries='psql'), 'client.binaries'),
    (lambda p: p['sql'].update(denied_patterns=['(unclosed']), 'invalid regular expression'),
    (lambda p: p['sql']['lexer'].pop('hash_comments'), 'hash_comments'),
    (lambda p: p['features'].update(made_up_feature=True), 'not a known feature'),
    (lambda p: p['features'].pop('control'), 'features.control'),
    (lambda p: p['client'].pop('os_user'), 'client.os_user'),
])
def test_validation_rejects_bad_profiles(home, mutate, fragment):
    profile = _good()
    mutate(profile)
    problems = engines.validate(profile)
    assert any(fragment in p for p in problems), problems


def _write_custom(home, filename, data):
    d = os.path.join(home, 'engines.d')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, filename), 'w', encoding='utf-8') as f:
        yaml.safe_dump(data, f)


def test_custom_engine_can_be_added(home):
    prof = _good()
    prof.update(id='percona', name='Percona Server', family='mysql', default_port=3306)
    prof.pop('source', None)
    _write_custom(home, 'percona.yml', prof)
    engines.reload()
    assert 'percona' in engines.engine_ids()
    assert engines.get('percona')['source'] == 'custom'


def test_broken_custom_profile_is_rejected_but_builtins_survive(home):
    bad = _good()
    bad.update(id='broken', default_port=-5)
    _write_custom(home, 'broken.yml', bad)
    with open(os.path.join(home, 'engines.d', 'notyaml.yml'), 'w', encoding='utf-8') as f:
        f.write('a: [unclosed')
    engines.reload()
    assert 'broken' not in engines.engine_ids()
    assert {'postgresql', 'mysql', 'mariadb'} <= set(engines.engine_ids())
    errors = engines.load_errors()
    assert 'broken.yml' in errors and 'notyaml.yml' in errors


def test_custom_profile_cannot_replace_a_builtin(home):
    dup = _good()
    dup.pop('source', None)
    _write_custom(home, 'pg_again.yml', dup)
    engines.reload()
    assert engines.get('postgresql')['source'] == 'built-in'
    assert 'already used' in ' '.join(engines.load_errors()['pg_again.yml'])


def test_render_placeholders(home):
    assert engines.render('/usr/pgsql-{version}/bin', version='16') == '/usr/pgsql-16/bin'
    assert engines.render('{data_dir}/postgresql.conf', data_dir='/d') == '/d/postgresql.conf'
    assert engines.render('x-{version}') == 'x-{version}'
