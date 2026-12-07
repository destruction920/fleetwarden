"""Saved changes that are not in effect yet are remembered (old -> new) until they are, and PostgreSQL's own
pending_restart flags correct the list."""


def test_a_later_save_never_wipes_an_earlier_pending_restart(home):
    from fleetwarden import pending_state as ps
    ps.set_pending('db', [], ['max_connections'], ['max_connections'], {'max_connections': {'old': '5000', 'new': '5001'}}, 'admin')
    ps.clear_pending_for_hosts(['db'], 'reload')                  # "Save, restart later": reloaded, still waits
    ps.set_pending('db', ['work_mem'], [], ['work_mem'], {'work_mem': {'old': '4MB', 'new': '8MB'}}, 'alice')
    p = ps.get_pending()['db']
    assert p['pending'] == 'restart' and p['restart_required_params'] == ['max_connections'] and p['reload_only_params'] == ['work_mem']
    assert p['params']['max_connections']['old'] == '5000' and p['params']['max_connections']['new'] == '5001'
    ps.clear_pending_for_hosts(['db'], 'reload')
    p = ps.get_pending()['db']
    assert p['changed_params'] == ['max_connections']             # the reload settled work_mem only
    ps.clear_pending_for_hosts(['db'], 'restart')
    assert 'db' not in ps.get_pending()


def test_changing_the_same_parameter_twice_keeps_the_original_old_value(home):
    from fleetwarden import pending_state as ps
    ps.set_pending('db', [], ['shared_buffers'], ['shared_buffers'], {'shared_buffers': {'old': '128MB', 'new': '256MB'}})
    ps.set_pending('db', [], ['shared_buffers'], ['shared_buffers'], {'shared_buffers': {'old': '128MB', 'new': '512MB'}})
    p = ps.get_pending()['db']['params']['shared_buffers']
    assert (p['old'], p['new']) == ('128MB', '512MB')


def test_what_the_server_reports_wins(home):
    from fleetwarden import pending_state as ps
    ps.set_pending('db', [], ['max_connections'], ['max_connections'], {'max_connections': {'old': '100', 'new': '200'}})
    ps.reconcile('db', [])                                         # not reloaded yet: the server cannot know, keep it
    assert ps.get_pending()['db']['changed_params'] == ['max_connections']
    ps.clear_pending_for_hosts(['db'], 'reload')
    ps.reconcile('db', [])                                         # reloaded, and no longer pending: restarted outside the portal
    assert 'db' not in ps.get_pending()
    ps.reconcile('db', ['wal_level'], {'wal_level': {'old': 'replica', 'new': 'logical'}})    # pending on the server, not made through the portal
    p = ps.get_pending()['db']
    w = p['params']['wal_level']
    assert p['pending'] == 'restart' and w['outside'] and (w['old'], w['new']) == ('replica', 'logical')


def test_entries_from_earlier_versions_still_read(home):
    import json
    import os
    from fleetwarden import config, pending_state as ps
    with open(os.path.join(config.runtime_dir(), 'pending_changes.json'), 'w') as f:
        json.dump({'old': {'pending': 'restart', 'changed_params': ['a', 'b'], 'reload_only_params': ['b'], 'restart_required_params': ['a']}}, f)
    p = ps.get_pending()['old']
    assert p['restart_required_params'] == ['a'] and p['reload_only_params'] == ['b']
