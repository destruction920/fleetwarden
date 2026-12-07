# Contributing

Thank you for helping improve FleetWarden.

## Before you start

- **Bugs:** open an issue with the steps to reproduce, what you expected, and what happened. Include the portal
  version and the database engine and version.
- **Features:** open an issue first to discuss the idea, so your time isn't spent on something that won't be merged.
- **Security issues:** don't open a public issue. See [SECURITY.md](SECURITY.md).

## Making a change

1. Fork the repository and create a branch.
2. Set up the development environment: [docs/development.md](docs/development.md).
3. Make the change, with tests.
4. Run `pytest` and `ruff check .`.
5. Open a pull request that describes what changed and why.

## Guidelines

- **Every engine:** a feature works on PostgreSQL, MySQL and MariaDB, and is tested on each.
- **Permissions are enforced on the server.** Every route checks them. Hiding a button is not enough.
- **Plain language:** the interface speaks to someone who runs databases, not to the code. Use short sentences, no
  internal names, and no jargon where a plain word works.
- **Keep screens short.** Explanations belong in `docs/`, and a screen links to them. Don't put command lines or file
  paths on screens.
- **No real servers in tests.** Use the disposable containers in `tests/testbed/`.
- **Few dependencies.** Prefer the standard library. A new dependency needs a reason in the pull request.
- **Style:** `ruff` for Python, lines up to 120 characters. Front-end code is plain ES modules without a build step.

## License

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE).

Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
