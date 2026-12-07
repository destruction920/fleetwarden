import pytest

from fleetwarden import engines
from fleetwarden.sqlguard import validate_database, validate_sql

PG_OK = [
    "select version()", "SELECT 1;", "select 1;  ", "select 1; -- trailing comment",
    "  with x as (select 1) select * from x", "show max_connections", "table pg_stat_activity",
    "values (1),(2)", "explain select * from pg_class", "(select 1) union (select 2)",
    "select 'a;b' as s", "select $$x;y$$", 'select "weird;col" from (select 1 as "weird;col") t',
    "/* hi */ select 1", "select 'it''s'",
    "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database order by 2 desc",
]
PG_BAD = [
    "", "   ", "delete from t", "update t set a=1", "insert into t values (1)", "drop table t",
    "create table t(a int)", "select 1; select 2", "select 1; drop table t",
    "select 1 /* x */; delete from t", "\\! rm -rf /", "\\dt", "set role postgres", "commit",
    "do $$ begin end $$", "copy t to '/tmp/x'", "select pg_terminate_backend(123)",
    "SELECT PG_TERMINATE_BACKEND(1)", "select pg_read_file('/etc/passwd')",
    "select set_config('x','y',false)", "select * from dblink('x','y') as t(a int)",
    "select 'unterminated", "/* unterminated select 1", "select nextval('s')", "call p()",
    "select 1 where 1=1; -- ok\n; select 2", "select 1\x00", "select " + "x" * 21000,
]
MY_OK = [
    "select version()", "SELECT 1;", "show variables like 'max%'", "describe mysql.user",
    "desc mysql.db", "explain select * from mysql.db", "with x as (select 1) select * from x",
    "select 'a;b'", "select `weird;col` from (select 1 as `weird;col`) t",
    "select 'it\\'s fine; really'", "select 1 # comment; with semicolon",
    "select 1 -- comment", "/* plain comment */ select 1",
    "select user, host from mysql.user order by 1",
]
MY_BAD = [
    "delete from t", "update t set a=1", "insert into t values (1)", "drop database x",
    "select 1; select 2", "select 1; drop table t",
    "select /*!50000 sleep(5) */ 1", "/*!50000 drop table t */", "select /*M!100100 1 */ 1",
    "select * from t into outfile '/tmp/x'", "select * from t INTO DUMPFILE '/tmp/x'",
    "select load_file('/etc/passwd')", "select * from t for update", "select * from t lock in share mode",
    "select get_lock('a',1)", "select sleep(100)", "select benchmark(100000000, md5('a'))",
    "load data infile '/etc/passwd' into table t", "call p()", "do sleep(1)", "handler t open",
    "select 'unterminated", "select `unterminated", "set global x=1", "use mysql",
    "select 'x\\'; drop table t; --",
]


@pytest.mark.parametrize('engine_id,ok,bad', [
    ('postgresql', PG_OK, PG_BAD),
    ('mysql', MY_OK, MY_BAD),
    ('mariadb', MY_OK, MY_BAD),
])
def test_guard_accepts_and_refuses_the_right_statements(home, engine_id, ok, bad):
    profile = engines.get(engine_id)
    wrong = []
    for q in ok:
        cleaned, err = validate_sql(q, profile)
        if err:
            wrong.append(('should pass', q, err))
    for q in bad:
        cleaned, err = validate_sql(q, profile)
        if not err:
            wrong.append(('should be refused', q, cleaned))
    assert wrong == []


def test_trailing_semicolon_is_removed_but_comment_kept(home):
    pg = engines.get('postgresql')
    assert validate_sql('select 1;  ', pg)[0] == 'select 1'
    assert validate_sql('select 1; -- c', pg)[0] == 'select 1; -- c'


def test_the_same_text_can_be_valid_for_one_engine_and_not_another(home):
    # '#' starts a comment only in MySQL-family SQL; in PostgreSQL it is an operator.
    pg, my = engines.get('postgresql'), engines.get('mysql')
    assert validate_sql('select 1 # x; select 2', my)[1] is None
    assert validate_sql('select 1 # x; select 2', pg)[1] is not None
    # backslash escapes a quote in MySQL strings but not in PostgreSQL strings
    assert validate_sql("select 'a\\'; drop table t; --'", my)[1] is None
    assert validate_sql("select 'a\\'; drop table t; --'", pg)[1] is not None


@pytest.mark.parametrize('engine_id', ['postgresql', 'mysql', 'mariadb'])
@pytest.mark.parametrize('sql', [
    'select 1 \\! id',          # mysql client "system" command in the middle of a line
    'select 1\n\\! id',
    '\\! id',
    'select 1 \\g',
    'select 1 \\gexec',         # psql meta-command
])
def test_backslash_commands_outside_strings_are_refused(home, engine_id, sql):
    assert validate_sql(sql, engines.get(engine_id))[1] is not None


@pytest.mark.parametrize('engine_id', ['postgresql', 'mysql', 'mariadb'])
def test_a_backslash_inside_a_string_is_fine(home, engine_id):
    assert validate_sql("select 'a\\\\b'", engines.get(engine_id))[1] is None


def test_allowed_words_are_per_engine(home):
    assert validate_sql('describe t', engines.get('mysql'))[1] is None
    assert validate_sql('describe t', engines.get('postgresql'))[1] is not None


def test_error_message_names_the_allowed_statements(home):
    _, err = validate_sql('drop table t', engines.get('mysql'))
    assert 'SELECT' in err and 'DESCRIBE' in err


@pytest.mark.parametrize('name,ok', [
    ('postgres', True), ('my-db_1', True), ('9db', True), ('', True),
    ('x; drop', False), ("a'b", False), ('a b', False), ('../etc', False), ('x' * 64, False),
])
def test_database_name_validation(name, ok):
    value, err = validate_database(name)
    assert (err is None) == ok
