"""The Help section serves the user guides from docs/, without signing in, and nothing else."""
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def client(home):
    from fleetwarden.app import create_app
    return create_app().test_client()


def test_every_help_page_exists_and_has_a_title(client):
    from fleetwarden.app import HELP_PAGES
    pages = client.get('/api/help').get_json()['pages']
    assert [p['slug'] for p in pages] == list(HELP_PAGES)
    for p in pages:
        body = client.get(f'/api/help/{p["slug"]}').get_json()
        assert body['title'] == p['title'] and body['markdown'].startswith('# ')


def test_help_is_public_but_serves_only_the_guides(client):
    assert client.get('/api/help/getting-started').status_code == 200          # nobody signed in
    for bad in ('development', 'README', '..%2FREADME', '..%2F..%2Fpyproject', 'architecture', 'nope'):
        assert client.get(f'/api/help/{bad}').status_code == 404, bad


def test_links_between_guides_point_at_guides_that_exist():
    import re
    from fleetwarden.app import HELP_PAGES
    docs = os.path.join(ROOT, 'docs')
    for slug in HELP_PAGES:
        with open(os.path.join(docs, slug + '.md'), encoding='utf-8') as f:
            text = f.read()
        for target in re.findall(r'\]\(([a-z0-9-]+)\.md(?:#[^)]*)?\)', text):
            assert os.path.exists(os.path.join(docs, target + '.md')), f'{slug}.md links to a missing {target}.md'


def test_the_documented_permissions_match_the_code():
    from fleetwarden import rbac
    with open(os.path.join(ROOT, 'docs', 'users-and-roles.md'), encoding='utf-8') as f:
        text = f.read()
    for p in rbac.PERMISSIONS:
        assert f'| {p["label"]}' in text, f'docs/users-and-roles.md does not describe "{p["label"]}"'
    for r in rbac.BUILTIN_ROLES:
        assert f'| {r["name"]} |' in text, f'docs/users-and-roles.md does not describe the role "{r["name"]}"'
