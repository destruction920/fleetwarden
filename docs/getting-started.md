# Getting started

FleetWarden is a web portal for running self-hosted PostgreSQL, MySQL and MariaDB servers. It reaches your
servers over SSH and the database port. Nothing is installed on them.

## 1. Install

**Windows:** run `FleetWarden-Setup-<version>.exe`. It installs the portal as a Windows service and opens it in your
browser when it finishes.

**Linux, macOS or from source:**

```sh
python -m venv .venv
. .venv/bin/activate
pip install .
python -m fleetwarden --home /var/lib/fleetwarden
```

Then open <http://localhost:8080>. For details see [Installation](installation.md).

## 2. Create the administrator account

The first visit asks for an administrator account.

- **On the same computer:** you choose a username and password, and that's it.
- **From another computer:** the page also asks for a *setup code*. This stops a stranger on the network from
  claiming the portal first. The code is printed in the portal's log when it starts, and is saved in
  `runtime/setup_code.txt` in the data folder.

The portal then shows a **recovery key**. Save it in a password manager. If you forget your password, the key lets
you choose a new one without email or another administrator. See [Sign-in and account recovery](sign-in-and-recovery.md).

## 3. Add a server

1. Open **Servers** and choose **Create server**.
2. Pick the engine (PostgreSQL, MySQL or MariaDB) and how the portal reaches the machine: SSH, Docker, Podman or
   Kubernetes.
3. Enter the address and a login. The portal tests the connection and finds the database by itself.

The server's overview then shows its status, metrics, parameters, databases, logs and backups.

## 4. Next steps

- Invite your team and give each person a role: [Users and roles](users-and-roles.md).
- Set up email so the portal can send invitations, reset links and alerts: [Email](email.md).
- Before opening the portal to a network, read [Security](security.md).

The **Home** page in the portal tracks these steps for you.
