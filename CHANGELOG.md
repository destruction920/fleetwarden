# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-07

First public release.

### Changed

- The project is now called **FleetWarden** (it was DB Fleet Portal). The command is `fleetwarden`, settings use the
  `FLEETWARDEN_` prefix, and the packages, service and folders carry the new name. Changes the portal made
  earlier on managed servers (MySQL and MariaDB settings blocks, added package sources) are still recognised.

### Added

- Fine-grained access control: 22 permissions in five groups, and new built-in roles (Fleet operator, Server manager,
  On call, Alert manager, Auditor).
- *Run fleet operations* is now its own permission. Acting on many servers at once needs it, in addition to the
  permission for the action on each server.
- Separate permissions for reading logs, seeing queries, changing who can connect, deleting backups, responding to
  alerts, managing notifications and reading everyone's activity.
- Recovery keys: each account can reset its own password without email or an administrator.
- `set-password` command for resetting a password on the portal's computer.
- Email page with presets for Gmail and Microsoft 365, a test email, and plain-language error messages.
  Email can also be set with `FLEETWARDEN_SMTP_*` settings.
- Guided tour and a setup checklist on the Home page.
- Help section in the portal, served from `docs/`.
- Linux packages (deb and rpm) for x86_64 and ARM64 that install a `fleetwarden` service, a plain archive for any
  Linux, and a Docker image. Each brings its own Python.
- Open-source project files: license, contributing guide, security policy and continuous integration.

### Fixed

- PostgreSQL: after a major upgrade (or when another cluster takes over the port), the first health check no longer
  reports the database as down because of a query meant for the old version.

### Security

- Files the portal stages on a managed server before a root-owned copy (configuration changes, repository files)
  are now created with `mktemp`. Before, they used a predictable `/tmp` name that another local user could plant
  in advance.

### Changed

- Custom roles from earlier versions are converted once to the new permissions and keep exactly what they could do.
- The built-in Parameter operator and Database operator roles now act on one server at a time. Use Fleet operator
  for fleet-wide actions.
- Instructions moved from screens, the installer and configuration files into the documentation.

[Unreleased]: https://github.com/destruction920/fleetwarden/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/destruction920/fleetwarden/releases/tag/v0.1.0
