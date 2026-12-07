#!/bin/bash
# Builds a disposable database "server" on any Linux distribution, the way that distribution ships the engine:
#   install.sh ENGINE SOURCE        ENGINE: postgresql | mysql | mariadb
#                                   SOURCE: distro (the distribution's own packages) | pgdg | mysql (Oracle's repo)
# Wherever the repository keeps more than one build, the SECOND NEWEST is installed, so a test can update to the
# newest, roll back, and go back down. Writes /etc/tb_env for the stand-in service manager. Test use only.
set -u
ENGINE=$1; SOURCE=${2:-distro}
. /etc/os-release
MAJ=${VERSION_ID%%.*}
if command -v apt-get >/dev/null; then PM=apt; elif command -v zypper >/dev/null; then PM=zypper;
elif command -v dnf >/dev/null; then PM=dnf; elif command -v yum >/dev/null; then PM=yum; else PM=microdnf; fi
log() { echo "[tb] $*"; }

# ---------------------------------------------------------------- base tools (sshd, sudo, su, ps)
if [ "$ID" = debian ] && [ "$MAJ" -le 11 ]; then   # its support ended: Debian keeps it at archive.debian.org
  printf 'deb http://archive.debian.org/debian %s main
deb http://archive.debian.org/debian %s-updates main
deb http://archive.debian.org/debian-security %s-security main
'     "$VERSION_CODENAME" "$VERSION_CODENAME" "$VERSION_CODENAME" > /etc/apt/sources.list
  rm -f /etc/apt/sources.list.d/debian.sources
  echo 'Acquire::Check-Valid-Until "false";' > /etc/apt/apt.conf.d/99archive
fi
case $PM in
  apt)
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod +x /usr/sbin/policy-rc.d   # packages must not start services
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    for _ in 1 2 3; do apt-get install -y -qq --no-install-recommends openssh-server sudo procps ca-certificates curl gnupg passwd login util-linux >/dev/null && break; sleep 5; apt-get update -qq; done ;;
  zypper)
    zypper -n -q --gpg-auto-import-keys refresh >/dev/null
    zypper -n -q install -y openssh-server sudo procps shadow util-linux tar gzip findutils curl gawk >/dev/null 2>&1 \
      || zypper -n -q install -y openssh sudo procps shadow util-linux tar gzip findutils curl gawk >/dev/null ;;
  *)
    $PM -y -q install openssh-server sudo procps-ng shadow-utils util-linux findutils tar gzip passwd >/dev/null
    command -v curl >/dev/null || $PM -y -q install curl-minimal >/dev/null 2>&1 || $PM -y -q install curl >/dev/null 2>&1 || true ;;
esac
mkdir -p /run/sshd

# ---------------------------------------------------------------- versions in the repositories
versions() {   # every version of a package, oldest first
  case $PM in
    apt) apt-cache madison "$1" 2>/dev/null | awk -F'|' '{gsub(/ /,"",$2); print $2}' | sort -uV ;;
    zypper) zypper -n -q se -s --match-exact "$1" 2>/dev/null | awk -F'|' 'NR>2 {gsub(/ /,"",$4); if ($4 ~ /^[0-9]/) print $4}' | sort -uV ;;
    *) $PM -q --showduplicates list available "$1" 2>/dev/null | awk -v p="$1" 'index($1, p".")==1 {print $2}' | sed 's/^[0-9]*://' | sort -uV ;;
  esac
}
second_newest() { local v; v=$(versions "$1"); if [ "$(echo "$v" | grep -c .)" -ge 2 ]; then echo "$v" | tail -n 2 | head -n 1; else echo "$v" | tail -n 1; fi; }
install_at() {   # install_at VERSION pkg...   (each package at VERSION where the repositories offer it)
  local ver=$1; shift; local list=()
  for p in "$@"; do
    if [ "$PM" = apt ] && ! apt-cache show "$p" >/dev/null 2>&1; then continue; fi
    if [ -n "$ver" ] && versions "$p" | grep -qx "$ver"; then
      case $PM in apt) list+=("$p=$ver");; zypper) list+=("$p=$ver");; *) list+=("$p-$ver");; esac
    else list+=("$p"); fi
  done
  log "installing: ${list[*]}"
  case $PM in
    apt) apt-get install -y -qq --no-install-recommends --allow-downgrades -o Dpkg::Options::=--force-confdef "${list[@]}" >/dev/null ;;
    zypper) zypper -n -q install -y --oldpackage "${list[@]}" >/dev/null ;;
    *) $PM -y -q install "${list[@]}" >/dev/null ;;
  esac
}
provider() {   # provider NAME GLOB REGEX: the real package behind NAME (Fedora provides it under another name;
               # Amazon Linux 2023 only has versioned ones: postgresql16-server, mariadb105-server) - the newest
  local p=
  case $PM in
    dnf|yum)
      p=$($PM -q repoquery --whatprovides "$1" --qf '%{name}\n' 2>/dev/null | grep -v '^$' | sort -V | tail -n 1)
      [ -n "$p" ] || p=$($PM -q list available "$2" 2>/dev/null | awk '{print $1}' | sed 's/\.[^.]*$//' | grep -E "$3" | sort -V | tail -n 1) ;;
    *) p=$1 ;;
  esac
  echo "$p"
}

# ---------------------------------------------------------------- repositories that are not the distribution's
add_pgdg() {
  if [ "$PM" = apt ]; then
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg
    echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] http://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" > /etc/apt/sources.list.d/pgdg.list
    apt-get update -qq
  else
    $PM -y -q install "https://download.postgresql.org/pub/repos/yum/reporpms/EL-${MAJ}-x86_64/pgdg-redhat-repo-latest.noarch.rpm" >/dev/null
    $PM -qy module disable postgresql >/dev/null 2>&1 || true
    # Oracle Linux gives dnf no minor release ($releasever_minor is empty: .../rhel-9.-x86_64 is not found); its
    # administrators write the release in, as done here
    if [ "$ID" = ol ]; then sed -i "s/\$releasever_major\.\$releasever_minor/${VERSION_ID}/g" /etc/yum.repos.d/pgdg-redhat-all.repo; fi
  fi
}
add_mysql_repo() {
  if [ "$PM" = apt ]; then
    (curl -fsSL https://repo.mysql.com/RPM-GPG-KEY-mysql-2025; curl -fsSL https://repo.mysql.com/RPM-GPG-KEY-mysql-2023) | gpg --dearmor -o /usr/share/keyrings/mysql.gpg
    echo "deb [signed-by=/usr/share/keyrings/mysql.gpg] http://repo.mysql.com/apt/${ID} ${VERSION_CODENAME} mysql-8.4-lts" > /etc/apt/sources.list.d/mysql.list
    apt-get update -qq
  elif [ "$PM" = zypper ]; then
    rpm --import https://repo.mysql.com/RPM-GPG-KEY-mysql-2025 https://repo.mysql.com/RPM-GPG-KEY-mysql-2023
    rpm -i --nodeps https://repo.mysql.com/mysql84-community-release-sl15.rpm     # Oracle's repository definition for SUSE
    zypper -n -q --gpg-auto-import-keys refresh >/dev/null
  else
    el=9; case "$ID" in rocky|almalinux|rhel|ol|centos) el=$MAJ;; esac
    printf '[mysql84]\nname=MySQL 8.4 LTS\nbaseurl=http://repo.mysql.com/yum/mysql-8.4-community/el/%s/$basearch/\nenabled=1\ngpgcheck=1\ngpgkey=https://repo.mysql.com/RPM-GPG-KEY-mysql-2025\n       https://repo.mysql.com/RPM-GPG-KEY-mysql-2023\n' "$el" > /etc/yum.repos.d/mysql84.repo
    $PM -qy module disable mysql >/dev/null 2>&1 || true
  fi
}

add_mariadb_repo() {   # MariaDB's own repository (mariadb.org), the 11.4 long-term series
  if [ "$PM" = apt ]; then
    curl -fsSL https://mariadb.org/mariadb_release_signing_key.pgp | gpg --dearmor -o /usr/share/keyrings/mariadb.gpg
    echo "deb [signed-by=/usr/share/keyrings/mariadb.gpg] https://dlm.mariadb.com/repo/mariadb-server/11.4/repo/${ID} ${VERSION_CODENAME} main" > /etc/apt/sources.list.d/mariadb.list
    apt-get update -qq
  else
    printf '[mariadb-main]
name=MariaDB Server 11.4
baseurl=https://dlm.mariadb.com/repo/mariadb-server/11.4/yum/rhel/%s/$basearch
enabled=1
gpgcheck=1
gpgkey=https://rpm.mariadb.org/RPM-GPG-KEY-MariaDB
module_hotfixes=1
' "$MAJ" > /etc/yum.repos.d/mariadb.repo
  fi
}

# ---------------------------------------------------------------- the engine
TB_UNIT=; TB_DATA=; TB_CONF=; TB_PGBIN=; TB_DAEMON=; TB_SVC=
case $ENGINE in
  postgresql)
    TB_SVC=postgres
    [ "$SOURCE" = pgdg ] && add_pgdg
    if [ "$PM" = apt ]; then
      M=$(apt-cache search --names-only '^postgresql-[0-9]+$' | awk '{print $1}' | sed 's/postgresql-//' | sort -n | tail -n 1)
      [ "$SOURCE" = pgdg ] && M=16
      V=$(second_newest "postgresql-$M")
      install_at "$V" "postgresql-$M" "postgresql-client-$M"
      TB_PGBIN=/usr/lib/postgresql/$M/bin; TB_DATA=/var/lib/postgresql/$M/main; TB_CONF=/etc/postgresql/$M/main/postgresql.conf; TB_UNIT="postgresql@$M-main"
      [ -s "$TB_DATA/PG_VERSION" ] || su postgres -c "pg_createcluster $M main" >/dev/null
    else
      if [ "$SOURCE" = pgdg ]; then SP=postgresql16-server; elif [ "$PM" = zypper ]; then
        SP=$(zypper -n -q se 'postgresql*-server' | awk -F'|' '{gsub(/ /,"",$2); print $2}' | grep -E '^postgresql[0-9]+-server$' | sort -V | tail -n 1)
      else SP=$(provider postgresql-server 'postgresql*-server' '^postgresql[0-9]*-server$'); fi
      V=$(second_newest "$SP")
      base=${SP%-server}
      install_at "$V" "$SP" "$base"
      TB_PGBIN=$(dirname "$(rpm -ql "$SP" | grep -E '/bin/postgres$' | head -n 1)")
      case "$TB_PGBIN" in /usr/pgsql-*) TB_DATA=/var/lib/pgsql/${TB_PGBIN#/usr/pgsql-}; TB_DATA=${TB_DATA%/bin}/data; TB_UNIT=postgresql-${TB_PGBIN#/usr/pgsql-}; TB_UNIT=${TB_UNIT%/bin};;
                          *) TB_DATA=/var/lib/pgsql/data; TB_UNIT=postgresql;; esac
      mkdir -p "$TB_DATA"; chown -R postgres:postgres "$(dirname "$TB_DATA")"; chmod 700 "$TB_DATA"
      [ -s "$TB_DATA/PG_VERSION" ] || su postgres -c "$TB_PGBIN/initdb -D $TB_DATA --auth-local=peer --auth-host=scram-sha-256" >/dev/null
    fi ;;
  mysql|mariadb)
    TB_SVC=mysql
    if [ "$ENGINE" = mariadb ] && [ "$SOURCE" = mariadb ]; then
      add_mariadb_repo
      # only the vendor's builds (the distribution offers mariadb-server too, in another series)
      if [ "$PM" = apt ]; then V=$(versions mariadb-server | grep -- 'maria~' | tail -n 2 | head -n 1); install_at "$V" mariadb-server mariadb-server-core mariadb-client mariadb-client-core mariadb-common
      else V=$(second_newest MariaDB-server); install_at "$V" MariaDB-server MariaDB-client MariaDB-common MariaDB-shared; fi
    elif [ "$ENGINE" = mysql ] && [ "$SOURCE" = mysql ]; then
      add_mysql_repo
      if [ "$PM" = apt ]; then V=$(second_newest mysql-community-server); install_at "$V" mysql-community-server mysql-community-server-core mysql-community-client mysql-community-client-core mysql-client mysql-common mysql-server
      else V=$(second_newest mysql-community-server); install_at "$V" mysql-community-server mysql-community-client mysql-community-libs mysql-community-common mysql-community-client-plugins mysql-community-icu-data-files; fi
    elif [ "$PM" = apt ]; then
      if [ "$ENGINE" = mysql ]; then
        S=$(apt-cache search --names-only '^mysql-server-[0-9.]+$' | awk '{print $1}' | sort -V | tail -n 1); M=${S#mysql-server-}
        V=$(second_newest "$S"); install_at "$V" "$S" "mysql-server-core-$M" "mysql-client-$M" "mysql-client-core-$M" mysql-server
      else
        # Ubuntu 22.04 / Debian 11: the real packages carry the series in their names (mariadb-server-core-10.6)
        V=$(second_newest mariadb-server); install_at "$V" mariadb-server mariadb-common $(apt-cache pkgnames mariadb-server-core) $(apt-cache pkgnames mariadb-client) $(apt-cache pkgnames mariadb-server-10)
      fi
    else
      if [ "$ENGINE" = mysql ]; then SP=$(provider mysql-server 'mysql*-server' '^(mysql[0-9.]*|community-mysql)-server$')
      else SP=$( [ "$PM" = zypper ] && echo mariadb || provider mariadb-server 'mariadb*-server' '^mariadb[0-9.]*-server$' ); fi
      V=$(second_newest "$SP")
      if [ "$PM" = zypper ]; then install_at "$V" "$SP" "$SP-client"; else install_at "$V" "$SP"; fi
    fi
    TB_DAEMON=$( (command -v mariadbd || ls /usr/libexec/mariadbd /usr/sbin/mariadbd /usr/libexec/mysqld /usr/sbin/mysqld 2>/dev/null) | head -n 1)
    [ "$ENGINE" = mysql ] && TB_DAEMON=$(ls /usr/sbin/mysqld /usr/libexec/mysqld 2>/dev/null | head -n 1)
    for u in mariadb mysqld mysql; do
      if ls /usr/lib/systemd/system/$u.service /lib/systemd/system/$u.service >/dev/null 2>&1; then TB_UNIT=$u; break; fi
    done
    TB_UNIT=${TB_UNIT:-$( [ "$ENGINE" = mariadb ] && echo mariadb || echo mysqld )}
    # known paths for the pid file, socket and error log (the client finds the socket the same way)
    for d in /etc/mysql/conf.d /etc/mysql/mariadb.conf.d /etc/my.cnf.d; do [ -d "$d" ] && CNFD=$d && break; done
    if [ -z "${CNFD:-}" ]; then mkdir -p /etc/my.cnf.d; grep -q '^!includedir /etc/my.cnf.d' /etc/my.cnf 2>/dev/null || echo '!includedir /etc/my.cnf.d' >> /etc/my.cnf; CNFD=/etc/my.cnf.d; fi
    printf '[mysqld]\npid-file=/run/mysqld/mysqld.pid\nsocket=/run/mysqld/mysqld.sock\nlog-error=/var/log/mysql/error.log\nbind-address=127.0.0.1\n[client]\nsocket=/run/mysqld/mysqld.sock\n' > "$CNFD/zz-testbed.cnf"
    mkdir -p /run/mysqld /var/log/mysql /var/lib/mysql; chown mysql:mysql /run/mysqld /var/log/mysql /var/lib/mysql
    if [ ! -d /var/lib/mysql/mysql ]; then
      if [ "$ENGINE" = mariadb ]; then (mariadb-install-db --user=mysql --datadir=/var/lib/mysql || mysql_install_db --user=mysql --datadir=/var/lib/mysql) >/dev/null 2>&1
      else "$TB_DAEMON" --initialize-insecure --user=mysql --datadir=/var/lib/mysql >/dev/null 2>&1 || true; fi
    fi
    TB_DATA=/var/lib/mysql
    # mixed: the distribution's MariaDB installed, then MariaDB's own repository added (offers another series)
    [ "$SOURCE" = mixed ] && add_mariadb_repo ;;
esac

# ---------------------------------------------------------------- accounts
useradd -m -s /bin/bash dbfleet_t_login 2>/dev/null || true; echo 'dbfleet_t_login:Login-pass-1' | chpasswd
useradd -m -s /bin/bash dbfleet_t_nopw 2>/dev/null || true;  echo 'dbfleet_t_nopw:Nopw-pass-1' | chpasswd
usermod -s /bin/bash "$TB_SVC"; echo "$TB_SVC:Svc-pass-1" | chpasswd; echo 'root:Root-pass-1' | chpasswd
mkdir -p /etc/sudoers.d; echo 'dbfleet_t_nopw ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/nopw; chmod 440 /etc/sudoers.d/nopw
printf '%s\n' 'PasswordAuthentication yes' 'PubkeyAuthentication yes' 'PermitRootLogin no' 'AllowUsers dbfleet_t_login dbfleet_t_nopw' >> /etc/ssh/sshd_config

cat > /etc/tb_env <<EOF
ENGINE=$ENGINE
UNIT=$TB_UNIT
DATA=$TB_DATA
CONF=$TB_CONF
PGBIN=$TB_PGBIN
DAEMON=$TB_DAEMON
SVC=$TB_SVC
EOF
log "ready to build: $(cat /etc/tb_env | tr '\n' ' ')"
case $PM in apt) apt-get clean;; zypper) zypper -n clean -a >/dev/null;; *) $PM clean all >/dev/null 2>&1 || true;; esac
# the build must have produced a usable server
[ -x /usr/sbin/sshd ] || { echo "[tb] sshd was not installed"; exit 1; }
if [ "$ENGINE" = postgresql ]; then [ -x "$TB_PGBIN/pg_ctl" ] && [ -s "$TB_DATA/PG_VERSION" ] || { echo "[tb] PostgreSQL was not installed"; exit 1; }
else [ -x "$TB_DAEMON" ] || { echo "[tb] $ENGINE was not installed (daemon: $TB_DAEMON)"; exit 1; }; fi
