# Command line

## Starting the portal

```text
python -m fleetwarden [--host ADDRESS] [--port PORT] [--home DATA_FOLDER]
python -m fleetwarden --version
```

The installed Windows service starts the portal for you. There, use **Services** (`services.msc`) to stop, start or
restart it.

## Administration commands

These commands work on the computer that runs the portal. They need access to its data folder.

| Command | What it does |
|---|---|
| `set-password <user>` | Asks for a new password and sets it. Also ends a lockout and signs the person out everywhere. |
| `reset-password <user>` | Prints a one-time link for choosing a new password |
| `unlock <user>` | Ends a lockout after too many failed sign-ins |
| `mfa-reset <user>` | Turns off two-factor sign-in for a person who lost their phone and recovery codes |
| `list-users` | Lists the accounts |

Every command accepts `--home <data folder>`. Each one is recorded in the activity log.

### Windows

Open a command prompt **as administrator** and run `fleetwarden.cmd` from the program folder:

```text
"C:\Program Files\FleetWarden\fleetwarden.cmd" set-password admin
```

`fleetwarden.cmd` reads `service.conf`, so it always works on the installed portal's data.

### Other systems

```sh
sudo -u fleetwarden /opt/fleetwarden/.venv/bin/python -m fleetwarden set-password admin --home /var/lib/fleetwarden
```
