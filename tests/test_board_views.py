"""Saved views of the fleet Board: shared by everyone, cleaned to what the Board understands, changed or deleted only by
their author or someone who manages servers."""


def _portal(home):
    from fleetwarden.app import create_app
    c = create_app().test_client()
    assert c.post('/api/setup', json={'username': 'admin', 'password': 'Correct-horse-battery-9'}).status_code in (200, 201)
    return c


def test_views_roundtrip(home):
    c = _portal(home)
    spec = {'layout': 'records', 'groupBy': 'tag:env', 'q': 'drill',
            'filters': {'engine': ['PostgreSQL', 'PostgreSQL'], 'version': ['PostgreSQL 16'], 'status': ['ready', 'pending'], 'group': [],
                        'tags': {'env': ['prod'], 'team': []}, 'evil': ['x']}, 'extra': 1}
    r = c.post('/api/v1/fleet/views', json={'name': 'Prod PG', 'spec': spec})
    assert r.status_code == 201, r.get_json()
    v = r.get_json()['view']
    assert v['spec'] == {'layout': 'records', 'groupBy': 'tag:env', 'q': 'drill',
                         'filters': {'engine': ['PostgreSQL'], 'version': ['PostgreSQL 16'], 'status': ['ready', 'pending'], 'group': [], 'tags': {'env': ['prod']}}}
    assert c.post('/api/v1/fleet/views', json={'name': 'prod pg', 'spec': {}}).status_code == 422          # same name
    assert c.post('/api/v1/fleet/views', json={'name': ' ', 'spec': {}}).status_code == 422
    # nonsense in the shape is dropped, not stored
    w = c.post('/api/v1/fleet/views', json={'name': 'Odd', 'spec': {'layout': 'carousel', 'groupBy': 'drop table', 'filters': {'engine': 'PostgreSQL'}}}).get_json()['view']
    assert w['spec']['layout'] == 'tiles' and w['spec']['groupBy'] == '' and w['spec']['filters']['engine'] == []
    listed = c.get('/api/v1/fleet/views').get_json()
    assert [x['name'] for x in listed['views']] == ['Odd', 'Prod PG'] and listed['user'] == 'admin'
    assert c.put(f"/api/v1/fleet/views/{v['id']}", json={'name': 'Prod PostgreSQL', 'spec': {'layout': 'list'}}).status_code == 200
    assert c.get('/api/v1/fleet/views').get_json()['views'][1]['spec']['layout'] == 'list'
    assert c.delete(f"/api/v1/fleet/views/{v['id']}").status_code == 204
    assert c.delete(f"/api/v1/fleet/views/{v['id']}").status_code == 404


def test_only_the_author_or_a_manager_changes_a_view(home):
    from fleetwarden import board_views
    v = board_views.create('Someone else', {}, 'alice')
    import pytest
    with pytest.raises(PermissionError):
        board_views.update(v['id'], 'Mine now', {}, 'bob', may_manage=False)
    with pytest.raises(PermissionError):
        board_views.delete(v['id'], 'bob', may_manage=False)
    assert board_views.update(v['id'], 'Renamed', {}, 'carol', may_manage=True)['name'] == 'Renamed'
    board_views.delete(v['id'], 'alice', may_manage=False)
    assert board_views.listing() == []
