# Users and roles

Each person gets one or more **roles**. Each role applies to a **scope**:

- **All servers**
- **Chosen servers**
- **Servers with a tag**, for example `env = test`. A server that gets the tag later is covered at once.

The portal checks every permission when a request arrives, not just in the page. Someone without access to a
server doesn't see it at all.

## Permissions

Permissions marked *all servers only* are about the portal or the fleet as a whole. They count only in a role
given on all servers.

### See

| Permission | Allows |
|---|---|
| View servers | Status, metrics, parameters, databases, networking, backups and upgrades. Every role includes it. |
| Read logs | The database logs and server logs, and downloading them. Logs can contain queries and data. |
| See queries | Query performance and what is running now, including the query text |
| Run read-only SQL | The SQL reader: read-only queries in read-only sessions, results and CSV download |

### Change a server

| Permission | Allows |
|---|---|
| Change parameters | Editing the database configuration and reloading it. A change that needs a restart also needs *Start and stop the database*. |
| Change who can connect | PostgreSQL access rules (`pg_hba.conf`), and the hosts MySQL and MariaDB accounts may connect from |
| Start and stop the database | Start, stop, restart and reload. Never the machine itself. |
| Take backups | Taking backups and checking them |
| Delete backups | Deleting backups the portal took |
| Upgrade the database | Installing updates and running minor and major upgrades |
| Edit server settings | Connection, tags, saved passwords, monitoring and log settings, and the read-only SQL account |
| Remove servers | Removing servers from the portal. The database itself is not touched. |

### Fleet

| Permission | Allows |
|---|---|
| Run fleet operations | In Fleet mode, starting, stopping, restarting, reloading or changing a parameter on many servers at once. Each server also needs the permission for the action itself. Checking health and comparing parameters do not need it. |
| Add servers *(all servers only)* | Registering new servers |
| Manage server groups *(all servers only)* | Server groups and shared views |
| Manage saved credentials *(all servers only)* | SSH keys and database passwords saved once and reused. Nobody can read a saved password back. |
| Change fleet settings *(all servers only)* | Check intervals, how long metrics and logs are kept, and the portal's own logs |

### Alerts

| Permission | Allows |
|---|---|
| Respond to alerts | Acknowledging alerts and silencing them for a while |
| Manage alert rules | Creating, changing and deleting alert rules |
| Manage notifications *(all servers only)* | Contact points, notification policies and the email account |

### Portal administration

| Permission | Allows |
|---|---|
| Manage users and roles *(all servers only)* | People, invitations, password resets, the sign-in policy and roles |
| Read everyone's activity *(all servers only)* | The full activity log and other people's SQL runs. Without it, people see only their own. |

## Built-in roles

| Role | For |
|---|---|
| Viewer | Looking only: status, metrics, logs and queries |
| SQL reader | Viewer plus read-only SQL |
| Parameter operator | Viewer plus changing parameters and who can connect. Cannot start or stop. |
| Database operator | Viewer plus start, stop, restart and backups. Cannot change parameters. |
| Fleet operator | Database operator plus parameters, and acting on many servers at once |
| Server manager | Adding, editing and removing servers, groups and saved credentials. Cannot start, stop or change databases. |
| On call | Viewer plus acknowledging and silencing alerts and restarting databases |
| Alert manager | Alert rules, notifications and email, and responding to alerts |
| Auditor | Viewer plus the full activity log |
| Administrator | Everything |

Built-in roles can't be changed. To get a different mix, create a **custom role** under **Users and roles > Roles**.
Changes to a role apply at once to everyone who has it.

## Upgrading from an earlier version

Earlier versions had fewer, broader permissions. When the portal starts, each custom role is converted once, so it
keeps exactly what it could do before. For example, *Manage servers* becomes add, edit and remove servers, groups,
credentials and fleet settings. After that you can remove each permission on its own.

Fleet operations are now a separate permission. The built-in *Parameter operator* and *Database operator* roles act
on one server at a time. Give *Fleet operator* to people who should act on many servers at once.

## Safeguards

- *Manage users and roles* can only be given on all servers.
- The portal refuses any change that would leave nobody able to manage users.
- With the sign-in policy's two-factor option set to *administrators*, two-factor sign-in is required for anyone who
  can manage users, credentials or fleet settings, or add servers.
