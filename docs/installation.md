# Installation

Each copy of the portal is independent. It keeps its own accounts, servers and settings in its *data folder*.
Nothing is shared between copies, and nothing is sent anywhere.

## Supported systems

### Where the portal runs

| System | Versions | Package |
|---|---|---|
| Windows | 10 and 11 (64-bit), Windows Server 2016 and newer | `FleetWarden-Setup-<version>.exe` |
| Ubuntu | 22.04, 24.04 and newer | `.deb` |
| Debian | 11, 12 and newer | `.deb` |
| RHEL, Rocky Linux, AlmaLinux, Oracle Linux | 8, 9 and newer | `.rpm` |
| Amazon Linux | 2023 | `.rpm` |
| Fedora | current releases | `.rpm` (install with `dnf`) |
| openSUSE Leap, SLES | 15 SP6 and newer | `.rpm` |
| Any other Linux | glibc 2.17 or newer | `.tar.gz` archive |
| Docker | any Docker host | Docker image |

Linux packages and the Docker image exist for x86_64 (amd64) and ARM64 (aarch64). Each release is install-tested on
every system in this table except Windows Server; Windows is tested on Windows 11.

Older Linux systems with glibc 2.17 or newer (for example RHEL 7, Ubuntu 20.04, Debian 10) should also work, but are
not tested.

### What it needs

Nothing to install first. Every package brings its own Python runtime and libraries, so the system's Python version
does not matter.

- **Linux:** systemd to run it as a service (without systemd, start it with `fleetwarden` yourself). The packages
  depend only on the tools to create the `fleetwarden` user (`passwd` on Debian and Ubuntu, `useradd` on rpm
  systems), which every system has. `ca-certificates` is recommended for email over TLS.
- **Windows:** the .NET Framework 4, included in every supported version.
- **Disk and memory:** about 70 MB for the program on Windows and 125 MB on Linux. The portal uses about 100 MB of
  memory at rest, more as you add servers. The data folder grows
  with the metrics history you keep.
- **Browser:** any current Chrome, Edge, Firefox or Safari.

The packages are not signed yet. On Fedora, whose `rpm` refuses unsigned packages, install with `dnf` as shown
below.

### Servers it manages

PostgreSQL, MySQL and MariaDB on Linux, reached over SSH (or Docker, Podman and Kubernetes). Nothing is installed on
them. See [Getting started](getting-started.md).

## Windows installer

Run `FleetWarden-Setup-<version>.exe` and accept the administrator prompt. The installer asks two things:

- **Data folder:** where accounts, servers, saved passwords and history are kept.
- **Who can open the portal:** *Only this computer* (the default), or *This computer and other computers on the
  network*. The second option adds a Windows Firewall rule for the port.

It installs:

| What | Where |
|---|---|
| Program files | `C:\Program Files\FleetWarden` |
| Data | `C:\ProgramData\FleetWarden` (only SYSTEM and Administrators can open it) |
| Windows service | **FleetWarden**: starts with Windows and restarts itself after a failure |
| Start menu entry | **FleetWarden** opens the portal in your browser |

### Updating

Run the newer installer over the old one. Accounts, servers, settings and history are kept. The portal stops for
about a minute while it updates.

### Uninstalling

Use **Settings > Apps > FleetWarden > Uninstall**. The data folder is kept unless you tick **Also delete the
portal's data**. If you install again later, the portal picks the kept data up as it was.

### Unattended install

```text
FleetWarden-Setup-<version>.exe /S [/PORT=8080] [/NETWORK] [/DIR=<program folder>] [/DATA=<data folder>]
uninstall.exe /S [/PURGE]
```

`/NETWORK` opens the portal to other computers. `/PURGE` also deletes the data.

## Linux packages

Every package brings its own Python, so it works the same whatever Python the system has. Packages are built for
x86_64 (amd64) and ARM64 (aarch64).

| System | Package |
|---|---|
| Debian, Ubuntu, Linux Mint and other Debian-based systems | `fleetwarden_<version>-1_amd64.deb` or `_arm64.deb` |
| RHEL, Rocky Linux, AlmaLinux, Oracle Linux, CentOS Stream, Fedora, openSUSE, SLES | `fleetwarden-<version>-1.x86_64.rpm` or `.aarch64.rpm` |
| Any other Linux | `fleetwarden-<version>-linux-x86_64.tar.gz` or `-aarch64.tar.gz` |

### Debian and Ubuntu

```sh
sudo apt install ./fleetwarden_<version>-1_amd64.deb
```

### RHEL, Rocky, Alma, Oracle Linux and Fedora

```sh
sudo dnf install ./fleetwarden-<version>-1.x86_64.rpm
```

On openSUSE and SLES use `sudo zypper install --allow-unsigned-rpm ./fleetwarden-<version>-1.x86_64.rpm`.

### What the package sets up

| What | Where |
|---|---|
| Program files | `/opt/fleetwarden` |
| Command | `fleetwarden` (see [Command line](command-line.md)) |
| Settings | `/etc/fleetwarden/fleetwarden.conf` (kept when you update) |
| Data | `/var/lib/fleetwarden` (only the `fleetwarden` user can open it) |
| Service | `fleetwarden`: starts with the system and restarts itself after a failure |

The portal listens on `127.0.0.1:8080`. To change the address or port, edit `/etc/fleetwarden/fleetwarden.conf` (see
[Configuration](configuration.md)) and run `sudo systemctl restart fleetwarden`.

Run admin commands as root, for example `sudo fleetwarden list-users`. They act on the portal's data as the `fleetwarden`
user.

### Updating

Install the newer package the same way. The service restarts on the new version; data and settings are kept.

### Uninstalling

```sh
sudo apt remove fleetwarden        # Debian, Ubuntu
sudo dnf remove fleetwarden        # RHEL family, Fedora
```

The data folder `/var/lib/fleetwarden` and the `fleetwarden` user are kept. Delete them yourself if you no longer need them.

### Any other Linux (archive)

```sh
sudo tar -xzf fleetwarden-<version>-linux-x86_64.tar.gz -C /opt
/opt/fleetwarden/bin/fleetwarden --home /var/lib/fleetwarden
```

`/opt/fleetwarden/extras` has a systemd unit and a settings file you can copy to `/etc/systemd/system/` and
`/etc/fleetwarden/`. The unit runs the portal as a `fleetwarden` user, which you create first.

## Docker

The image is a file you load, one per architecture:

```sh
docker load -i fleetwarden-<version>-docker-amd64.tar.gz
docker run -d --name fleetwarden -p 127.0.0.1:8080:8080 -v fleetwarden-data:/var/lib/fleetwarden \
  --restart unless-stopped fleetwarden:<version>-amd64
```

The data lives in the `fleetwarden-data` volume. Inside the container the portal listens on every interface, so the
`-p` option decides who can reach it: `127.0.0.1:8080:8080` allows only this computer. Settings from
[Configuration](configuration.md) are passed with `-e`, for example `-e FLEETWARDEN_SECURE_COOKIES=1`.

Admin commands run inside the container:

```sh
docker exec -it fleetwarden fleetwarden list-users
```

To update, load the new image, then remove the container and start it again with the new tag. The volume keeps the
data.

## macOS and running from source

You need Python 3.10 or newer.

```sh
git clone https://github.com/destruction920/fleetwarden.git && cd fleetwarden
python3 -m venv .venv
. .venv/bin/activate
pip install .
python -m fleetwarden --home ./data --port 8080
```

On macOS, Docker Desktop with the image above is the other option.

The data folder holds saved passwords. Make it readable only by the account that runs the portal (`chmod 700`).

## Checking that it runs

```sh
curl http://127.0.0.1:8080/healthz
```

The portal's own logs are in `runtime/` inside the data folder. On Linux, `journalctl -u fleetwarden` shows the service's
output, and `docker logs fleetwarden` does for the container.
