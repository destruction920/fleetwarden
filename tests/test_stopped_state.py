"""A database stopped from the portal is "Stopped" (not a fault); one that should run and does not answer is "Database down"."""


def test_stopped_on_purpose_is_not_a_fault_and_is_forgotten_once_running(home):
    from fleetwarden import host_health as hh
    hh.record_check('a', 'db_down', 'down', 'could not connect', {'code': 'db.down'})
    assert hh.get_health()['a']['status'] == 'db_down'                          # nobody stopped it: a fault
    hh.set_intent('a', 'stopped', 'alice')
    hh.record_check('a', 'db_down', 'down', 'could not connect', {'code': 'db.down'})
    r = hh.get_health()['a']
    assert (r['status'], r['database'], r['detail'], r['diagnosis']) == ('stopped', 'stopped', None, None) and r['intent']['by'] == 'alice'
    hh.record_health(['a'], [], [])                                              # a connection test keeps the state
    assert hh.get_health()['a']['status'] == 'stopped'
    hh.record_check('a', 'ready', 'up')                                          # started outside the portal
    assert hh.get_health()['a']['intent'] is None
    hh.record_check('a', 'db_down', 'down', 'crashed')                           # and now it should be running
    assert hh.get_health()['a']['status'] == 'db_down'


def test_starting_from_the_portal_clears_stopped(home):
    from fleetwarden import host_health as hh
    hh.set_intent('b', 'stopped', 'admin')
    hh.set_intent('b', 'running', 'admin')
    hh.record_check('b', 'db_down', 'down', 'crashed')
    assert hh.get_health()['b']['status'] == 'db_down'
