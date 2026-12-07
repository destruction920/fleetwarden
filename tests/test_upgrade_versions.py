"""How package versions are read and ordered (apt, dnf, yum, microdnf), without any server."""
from fleetwarden.upgrades import _versions_in, _vkey


def test_versions_are_ordered_by_every_number_release_included():
    assert _vkey('16.16-2PGDG.rhel8.10') > _vkey('16.16-1PGDG.rhel8.10') > _vkey('16.15-1PGDG.rhel8.10')
    assert _vkey('8.4.13-1.el9') > _vkey('8.4.9-1.el9')
    assert _vkey('16.16-1.pgdg13+1') > _vkey('16.15-1.pgdg13+2')
    assert _vkey('1:11.8.9+maria~ubu2404') > _vkey('1:11.8.3+maria~ubu2404')
    assert _vkey('10.5.29-5.el9') > _vkey('10.5.29-4.el9')


def test_the_architecture_is_not_part_of_the_version():
    out = 'mysql-community-server-minimal-8.4.11-1.el9.x86_64\nmysql-community-server-minimal-8.4.13-1.el9.x86_64\n'
    assert _versions_in('mysql-community-server-minimal', out) == ['8.4.11-1.el9', '8.4.13-1.el9']
    dnf = 'Installed Packages\npostgresql16-server.x86_64   16.16-2PGDG.rhel8.10   @pgdg16\nAvailable Packages\npostgresql16-server.x86_64   16.15-1PGDG.rhel8.10   pgdg16\n'
    assert _versions_in('postgresql16-server', dnf) == ['16.16-2PGDG.rhel8.10', '16.15-1PGDG.rhel8.10']
