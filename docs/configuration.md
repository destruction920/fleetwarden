# Configuration

Most settings are changed in the portal itself: the sign-in policy under **Users and roles**, check intervals and
retention under **Fleet settings**, and email under **Email**. A few settings are needed before the portal starts.
These are set with environment variables or command-line options.

## Where to set them

| Install | Place |
|---|---|
| Windows installer | `service.conf` in the program folder: one `NAME=value` per line, `#` starts a comment. Restart the **FleetWarden** service after a change. Only administrators can read this file. |
| systemd | `Environment=` lines or an `EnvironmentFile=` |
| Command line | Environment variables, or the options below |

## Settings

| Variable | Option | Default | Meaning |
|---|---|---|---|
| `FLEETWARDEN_HOME` | `--home` | `/var/lib/fleetwarden` (Linux), `C:\ProgramData\FleetWarden` (Windows; the installer uses `C:\ProgramData\FleetWarden`), `data/` in a source checkout | The data folder |
| `FLEETWARDEN_HOST` | `--host` | `127.0.0.1` | The address to listen on. `0.0.0.0` means every network interface. |
| `FLEETWARDEN_PORT` | `--port` | `8080` | The port to listen on |
| `FLEETWARDEN_SECURE_COOKIES` | | off | Set to `1` behind HTTPS, so the sign-in cookie is only ever sent over HTTPS |
| `FLEETWARDEN_MASTER_KEY` | | a key file | The key that encrypts saved passwords. When it is not set, the key is kept in `secrets/master.key` in the data folder. |
| `FLEETWARDEN_INVENTORY` | | `inventory/servers.json` | The path of the server list |
| `FLEETWARDEN_PATH_PREFIX` | | | Extra folders (separated by `:`) searched first for `docker`, `podman` and `kubectl` |
| `FLEETWARDEN_NO_BACKGROUND_CHECKS` | | off | Set to `1` to stop the background checks and metric collection |

### Email

The email account can be set in the portal ([Email](email.md)) or here. When it is set here, the portal shows these
values but cannot change them. This is useful when you install many portals the same way.

| Variable | Example |
|---|---|
| `FLEETWARDEN_SMTP_HOST` | `smtp.gmail.com` |
| `FLEETWARDEN_SMTP_PORT` | `587` |
| `FLEETWARDEN_SMTP_SECURITY` | `starttls`, `ssl` or `none` |
| `FLEETWARDEN_SMTP_USER` | `portal@example.com` |
| `FLEETWARDEN_SMTP_PASSWORD` | an app password |
| `FLEETWARDEN_SMTP_FROM` | the sender address (defaults to the user) |

## Opening the portal to a network

By default the portal only answers on the computer it runs on. This is deliberate: the portal can act on every
database server you add. Before you open it to others:

1. Put a reverse proxy with HTTPS in front of it (nginx, Caddy, IIS or a load balancer), and keep the portal itself on
   `127.0.0.1`.
2. Set `FLEETWARDEN_SECURE_COOKIES=1`.
3. Set the **Portal address** under **Users and roles > Sign-in policy**. Emailed links use this address.

If you must expose the port directly, set `FLEETWARDEN_HOST=0.0.0.0` (the installer's *network* option does this) and
allow the port in the firewall. See [Security](security.md).
