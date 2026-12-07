# Development

## Setup

You need Python 3.10 or newer. Docker is optional; some integration tests use it.

```sh
git clone https://github.com/destruction920/fleetwarden.git && cd fleetwarden
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## The development portal

```sh
python tools/dev.py
```

This runs the portal from your checkout on <http://127.0.0.1:8090>. It uses its own data folder (`.dev/home`) and
never touches an installed portal.

| Change | How to see it |
|---|---|
| `fleetwarden/static/` (pages, styles) | Refresh the browser |
| Python files | Restart `tools/dev.py` |

| Option | Meaning |
|---|---|
| `--dir <folder>` | The dev folder. Default: `$FLEETWARDEN_DEV_DIR`, otherwise `.dev` |
| `--port <port>` | Default 8090 |
| `--fresh` | Start from an empty portal. The previous data is moved aside, not deleted. |

Settings that would go in `service.conf` can go in `<dir>/dev.conf`, as `NAME=value` lines.

### Email without a mail account

`tools/dev.py` also starts a mail catcher on `127.0.0.1:2525`. Under **Email**, choose *Other mail server*, enter
server `127.0.0.1`, port `2525`, security *None*, and no user name. Caught emails are saved in `<dir>/mail`, and their
links are printed in the console.

### Test servers

Never point a development portal at servers you care about. `tests/testbed/` has Dockerfiles for disposable SSH
servers with PostgreSQL, MySQL, MariaDB and a RHEL-family system.

## Tests

```sh
pytest                                   # the fast suite: no network, no real servers
pytest -m integration                    # also real database containers (needs Docker)
FLEETWARDEN_TRANSPORT_TESTS=1 pytest -m transport
FLEETWARDEN_NATIVE_TESTS=1 pytest -m native
```

Every feature works on PostgreSQL, MySQL and MariaDB alike. Add tests for all three engines.

## Code quality

```sh
ruff check .
bandit -q -r fleetwarden
pip-audit
```

## Building the Windows installer

On Windows, with the .NET Framework 4 compiler (included with Windows):

```sh
python packaging/windows/build_windows.py
```

The script bundles a private Python runtime and the dependencies, runs a smoke test, and writes
`dist/FleetWarden-Setup-<version>.exe`. The installer, service host and uninstaller are a single C# program
(`packaging/windows/setup.cs`, `service.cs`) with no third-party installer tooling.

## Building the Linux packages and the Docker image

On any computer with Docker (Windows, Linux or macOS):

```sh
python packaging/linux/build_linux.py              # deb, rpm, archive and Docker image, x86_64 and ARM64
python packaging/linux/test_packages.py            # installs each one in a throwaway container and checks it
```

The build downloads a portable CPython (python-build-standalone) and nfpm, both pinned and checked against SHA-256
sums, and the dependency wheels from PyPI at the versions in your virtual environment. Packaging runs inside a
`debian:12` container. Building and testing for ARM64 on an x86_64 computer needs Docker's emulation (included in
Docker Desktop). Files: `packaging/linux/` (service, settings, package scripts, nfpm config) and
`packaging/docker/Dockerfile`.

## Making a release

1. Set the version in `fleetwarden/__init__.py` and move the *Unreleased* notes in `CHANGELOG.md` under it.
2. Commit, then tag and push: `git tag v0.2.0 && git push origin v0.2.0`.
3. The **Release** workflow builds the Windows installer, the deb and rpm packages, the archives and the Docker
   images for x86_64 and ARM64, install-tests them, and attaches them with a `SHA256SUMS.txt` to a draft release.
4. Check the draft on the repository's Releases page and publish it.

## Documentation

User documentation lives in `docs/`. The portal serves these files in its **Help** section, so a change here shows
up in the app and on the repository alike. Screens should stay short: one plain sentence, plus a link to the right
help page for details.
