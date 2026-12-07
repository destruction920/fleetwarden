# FleetWarden

[![CI](https://github.com/destruction920/fleetwarden/actions/workflows/ci.yml/badge.svg)](https://github.com/destruction920/fleetwarden/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

A self-hosted web portal for running fleets of **PostgreSQL**, **MySQL** and **MariaDB** servers: monitoring,
alerts, parameters, access rules, backups, upgrades and read-only SQL, across one server or hundreds.

It reaches your servers over SSH (or Docker, Podman and Kubernetes) and the database port. **Nothing is installed on
them.** It ships as a Windows installer, deb and rpm packages, and a Docker image.

## Features

- **One place for every server:** status, health checks and metrics, with history and plain-language diagnoses
- **Fleet mode:** compare parameters across servers, and start, stop, restart, reload or reconfigure many servers at
  once (one at a time or in parallel)
- **Parameters and access:** edit configuration with validation, PostgreSQL `pg_hba.conf` rules, and MySQL/MariaDB
  account hosts
- **Query performance:** top queries, database load, what is running now, and tuning advice
- **Alerts:** rules on any metric, contact points, notification policies and silences
- **Backups and upgrades:** `pg_dump` / `mysqldump` backups streamed to the portal, plus minor and major version
  upgrades
- **Read-only SQL reader:** across one or many servers, with results and CSV export
- **Fine-grained access control:** 22 permissions, 10 built-in roles and custom roles, scoped to all servers, chosen
  servers or servers with a tag
- **Accounts:** password policy, two-factor sign-in, recovery keys, invitations and an activity log

## Quick start

Download the package for your system from the [releases page](https://github.com/destruction920/fleetwarden/releases):

| System | Install |
|---|---|
| Windows | run `FleetWarden-Setup-<version>.exe` |
| Debian, Ubuntu | `sudo apt install ./fleetwarden_<version>-1_amd64.deb` |
| RHEL, Rocky, Alma, Oracle Linux, Fedora | `sudo dnf install ./fleetwarden-<version>-1.x86_64.rpm` |
| openSUSE, SLES | `sudo zypper install --allow-unsigned-rpm ./fleetwarden-<version>-1.x86_64.rpm` |
| Docker | `docker load -i fleetwarden-<version>-docker-amd64.tar.gz`, then see [Installation](docs/installation.md#docker) |
| Any other Linux | unpack `fleetwarden-<version>-linux-x86_64.tar.gz` into `/opt` |

Linux packages and the Docker image are also built for ARM64. Every package brings its own Python. Supported
versions: [Installation](docs/installation.md#supported-systems).

**From source** (macOS, or anywhere with Python 3.10+):

```sh
python -m venv .venv && . .venv/bin/activate
pip install .
python -m fleetwarden --home ./data
```

Open <http://localhost:8080> and create the administrator account. See [Getting started](docs/getting-started.md).

## Documentation

The full documentation is in [`docs/`](docs/README.md). The portal also serves it under **Help**.

- [Installation](docs/installation.md) and [Configuration](docs/configuration.md)
- [Users and roles](docs/users-and-roles.md)
- [Sign-in and account recovery](docs/sign-in-and-recovery.md)
- [Security](docs/security.md)

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and the [development guide](docs/development.md).
Please report security issues privately, as described in [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE).
