# Architecture

FleetWarden is a Flask application with a JavaScript front end that needs no build step. It stores its state in
files in one data folder and reaches database servers directly. Nothing is installed on those servers.

```text
browser ──HTTP──> Flask app (waitress) ──SSH / docker / podman / kubectl──> database machines
                      │                  └─database protocol─────────────> PostgreSQL / MySQL / MariaDB
                      └── data folder: accounts, inventory, encrypted secrets, metrics (SQLite), logs
```

## Back end (`fleetwarden/`)

| Area | Modules |
|---|---|
| Application and routes | `app.py` (pages, users, roles, settings), `api_v1.py` (servers, fleet, alerts), `account_api.py` (sign-in, accounts) |
| Access control | `auth.py` (sessions, decorators), `rbac.py` (permissions, roles, scopes), `accounts.py` (policy, two-factor, recovery keys), `users.py` |
| Reaching servers | `transport/` (SSH, Docker, Podman, Kubernetes), `ops.py` (operations on one server), `engines/` (per-engine profiles in YAML) |
| Monitoring | `metrics_collector.py`, `metrics_store.py`, `host_health.py`, `alerts.py`, `notify.py` (email and contact points) |
| Database features | `sqlrunner.py` and `sqlguard.py` (read-only SQL), `queryinsight.py`, `dbload.py`, `tuning.py`, `upgrades.py`, `backups.py` |
| Storage | `config.py` (paths), `credstore.py` (encrypted secrets), `fleet_store.py`, `audit_log.py` |

Every route checks permissions on the server through `auth.requires` or `on_server`. The page hiding a button is
only a convenience.

## Front end (`fleetwarden/static/`)

Plain ES modules with no framework and no bundler. `js/main.js` routes by URL hash. `js/pages/` has one module per
page, and `js/ui.js` has the small DOM helpers (`h`, `dialog`, `toast`). `css/app.css` holds all styles.

## Engines

Engine differences live in `fleetwarden/engines/profiles/*.yml` and in `ops.py`, not scattered through pages. A feature
counts as done only when it works on PostgreSQL, MySQL and MariaDB.

## Packaging

`packaging/windows/` builds a self-contained installer: a private Python runtime, a Windows service host
(`service.cs`), and an installer and uninstaller (`setup.cs`). On other systems the portal is installed with `pip`.
