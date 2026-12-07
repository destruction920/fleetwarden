"""Server logs become readable, auditable entries; the logging parameters say how to read them and what they hold."""
import json

from fleetwarden import logparse

PREFIX = '%m [%p] user=%u db=%d app=%a client=%h '


def test_plain_log_is_split_with_the_servers_own_prefix():
    lines = [
        '2026-11-18 00:43:00.026 IST [10623] user= db= app= client= LOG:  cron job 73 COMMAND completed: DO',
        'NOTICE:  <NULL>',
        '2026-11-18 00:43:48.138 IST [20473] user=postgres db=postgres app=fleetwarden-portal client=[local] LOG:  duration: 2.433 ms  statement: SELECT 1',
        '2026-11-18 00:44:01.001 IST [20501] user=bob db=sales app=psql client=10.0.0.5 FATAL:  password authentication failed for user "bob"',
        '2026-11-18 00:44:01.001 IST [20501] user=bob db=sales app=psql client=10.0.0.5 DETAIL:  Connection matched pg_hba.conf line 99',
        '2026-11-18 00:45:00.000 IST [77] user= db= app= client= LOG:  checkpoint complete: wrote 10 buffers',
        '2026-11-18 00:46:00.000 IST [80] user=amy db=sales app=app client=10.0.0.9 ERROR:  relation "nope" does not exist at character 15',
        '2026-11-18 00:46:00.000 IST [80] user=amy db=sales app=app client=10.0.0.9 STATEMENT:  select * from nope',
        '\twhere x = 1',
    ]
    e = logparse.parse(lines, 'postgresql', 'stderr', PREFIX)
    assert [x['category'] for x in e] == ['Scheduled jobs', 'Slow queries', 'Authentication', 'Checkpoints', 'Errors']
    assert e[0]['extra'] == [{'label': 'Notice', 'text': '<NULL>'}]                       # job output under the job
    assert e[1]['portal'] and e[1]['app'] == 'fleetwarden-portal' and not e[2]['portal']
    auth = e[2]
    assert (auth['user'], auth['db'], auth['client'], auth['level'], auth['severity']) == ('bob', 'sales', '10.0.0.5', 'FATAL', 'error')
    assert auth['extra'][0]['label'] == 'Detail'
    assert e[4]['extra'][0]['text'] == 'select * from nope\n\twhere x = 1'                    # a long statement stays whole


def test_without_a_known_prefix_the_usual_fields_are_still_found():
    e = logparse.parse(['2026-11-18 01:00:00 UTC [42] LOG:  database system is ready to accept connections'], 'postgresql')
    assert e[0]['category'] == 'Server start and stop' and e[0]['pid'] == '42' and e[0]['ts'].startswith('2026-11-18 01:00:00')


def test_csv_and_json_logs_give_every_field_exactly():
    row = ['2026-11-18 00:44:01.001 IST', 'bob', 'sales', '20501', '10.0.0.5:51234', 's1', '1', 'authentication', '', '3/1', '0',
           'FATAL', '28P01', 'password authentication failed for user "bob"', 'Connection matched pg_hba.conf line 99', '', '', '', '', '', '', '', 'psql', 'client backend', '', '0']
    line = ','.join('"%s"' % c.replace('"', '""') for c in row)
    c = logparse.parse([line], 'postgresql', 'csvlog')[0]
    assert (c['user'], c['db'], c['sqlstate'], c['category'], c['app']) == ('bob', 'sales', '28P01', 'Authentication', 'psql')
    j = logparse.parse([json.dumps({'timestamp': '2026-11-18 00:44:01.001 IST', 'user': 'amy', 'dbname': 'sales', 'pid': 9,
                                    'error_severity': 'ERROR', 'state_code': '42P01', 'message': 'relation "nope" does not exist',
                                    'statement': 'select * from nope', 'application_name': 'fleetwarden-sql-reader'})], 'postgresql', 'jsonlog')[0]
    assert j['severity'] == 'error' and j['extra'] == [{'label': 'Statement', 'text': 'select * from nope'}] and not j['portal']


def test_mysql_and_mariadb_error_logs():
    e = logparse.parse(['2026-11-18T00:43:00.123456Z 12 [Warning] [MY-010055] [Server] IP address could not be resolved',
                        "2026-11-18T00:44:00.000000Z 13 [Note] [MY-010926] [Server] Access denied for user 'x'@'10.0.0.5' (using password: YES)",
                        '2026-11-18  0:45:00 0 [Note] mariadbd: ready for connections.'], 'mysql')
    assert [x['severity'] for x in e] == ['warning', 'info', 'info']
    assert [x['category'] for x in e] == ['Warnings', 'Authentication', 'Server start and stop']


def test_the_logging_parameters_say_what_is_recorded():
    rec = {r['param']: r for r in logparse.recording({'log_connections': 'on', 'log_disconnections': 'off', 'log_min_duration_statement': '1',
                                                       'log_statement': 'ddl', 'log_autovacuum_min_duration': '-1', 'log_min_messages': 'warning'})}
    assert rec['log_connections']['on'] and not rec['log_disconnections']['on']
    assert rec['log_min_duration_statement']['value'] == 'over 1 ms' and rec['log_statement']['value'] == 'schema changes (DDL)'
    assert not rec['log_autovacuum_min_duration']['on'] and rec['log_min_messages']['value'] == 'warning'
