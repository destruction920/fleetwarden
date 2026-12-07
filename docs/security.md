# Security

The portal can run commands on every database server you add. Treat it like the keys to those servers.

## What the portal does

- **It listens only on the local computer by default.** Opening it to a network is a choice you make
  ([Configuration](configuration.md)).
- **Saved passwords and keys are encrypted** with a master key. The key is kept in a separate file in the data folder,
  or in the `FLEETWARDEN_MASTER_KEY` environment variable. Nobody can read a saved password back through the portal.
- **The data folder is locked down.** The Windows installer allows only SYSTEM and Administrators to open it.
- **Every permission is checked on the server, per request and per server** ([Users and roles](users-and-roles.md)).
- **Accounts** use salted password hashes, lockouts, a per-address limit on attempts, idle and maximum session
  times, optional two-factor sign-in, one-time recovery keys, and invitation and reset links that work once and
  expire.
- **The SQL reader is read-only.** Queries run in read-only sessions, and statements that could change data are
  refused before they are sent.
- **The activity log** records who did what, when and from where. It is kept indefinitely.
- **Nothing is installed on your servers**, and nothing is sent anywhere except to the servers you add and the mail
  server you configure.

## Running it safely

1. Keep the portal on `127.0.0.1` and put an HTTPS reverse proxy in front of it. Set `FLEETWARDEN_SECURE_COOKIES=1`.
2. Require two-factor sign-in, at least for administrators.
3. Give each person the narrowest role that works, on the narrowest scope.
4. Use SSH keys with limited rights for server logins where you can.
5. Include the data folder in your regular backups. It holds the saved passwords and their key, so protect those
   backups like the server itself.
6. Keep the portal up to date.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md). Please report privately rather than in a public issue.
