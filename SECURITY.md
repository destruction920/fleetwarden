# Security policy

## Supported versions

Security fixes are made for the latest release.

## Reporting a vulnerability

Please **don't** report security issues in public issues, discussions or pull requests.

Report privately through the repository's **Security > Report a vulnerability** page (GitHub private vulnerability
reporting). Please include:

- the affected version
- the steps to reproduce, or a proof of concept
- the impact, as you understand it

You will get an acknowledgement within a few working days, followed by an assessment and a plan for the fix. Once a
fix is released, you will be credited in the release notes unless you prefer not to be.

## Scope

FleetWarden can run commands on the database servers it manages, so issues that matter most include:

- getting access without signing in, or doing more than your permissions allow
- reading saved passwords or keys
- making the read-only SQL reader change data
- cross-site scripting, request forgery, or session theft

For how the portal protects data and how to run it safely, see [docs/security.md](docs/security.md).
