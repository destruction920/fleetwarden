# Disposable RHEL-family "server" (Rocky Linux 9, dnf) for the portal's SSH tests: a real sshd, real accounts for
# every login style, and a real database installed the way RHEL servers have it:
#   ENGINE=postgresql - PostgreSQL 16 from the PGDG repository (/usr/pgsql-16, data in /var/lib/pgsql/16/data,
#                       service postgresql-16, configuration inside the data folder, logs in data/log)
#   ENGINE=mysql      - MySQL 8.0 from AppStream (/usr/libexec/mysqld, service mysqld, /etc/my.cnf.d)
#   ENGINE=mariadb    - MariaDB from AppStream (/usr/libexec/mariadbd, service mariadb, /etc/my.cnf.d)
# Never used outside the test suite.
FROM rockylinux/rockylinux:9
ARG ENGINE=postgresql

RUN dnf -y -q install openssh-server sudo procps-ng shadow-utils util-linux findutils tar gzip >/dev/null \
 && if [ "${ENGINE}" = postgresql ]; then \
      dnf -y -q install https://download.postgresql.org/pub/repos/yum/reporpms/EL-9-x86_64/pgdg-redhat-repo-latest.noarch.rpm >/dev/null \
      && (dnf -qy module disable postgresql >/dev/null 2>&1 || true) \
      && old=$(dnf -q --showduplicates list available postgresql16-server 2>/dev/null | awk '/postgresql16-server/ {print $2}' | sort -V | head -n 1) \
      && (dnf -y -q install "postgresql16-server-${old}" "postgresql16-${old}" "postgresql16-libs-${old}" >/dev/null 2>&1 || dnf -y -q install postgresql16-server >/dev/null); \
    elif [ "${ENGINE}" = mysql ]; then dnf -y -q install mysql-server >/dev/null; \
    else dnf -y -q install mariadb-server mariadb-backup >/dev/null; fi \
 && dnf clean all >/dev/null \
 && echo "${ENGINE}" > /etc/tb_engine

# accounts: login (key or password), the database service account with a known su password,
# one sudoer without a password, one whose sudo asks for the user's own password
RUN useradd -m -s /bin/bash dbfleet_t_login   && echo 'dbfleet_t_login:Login-pass-1' | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_nopw    && echo 'dbfleet_t_nopw:Nopw-pass-1'   | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_sudopw  && echo 'dbfleet_t_sudopw:Sudo-pass-1' | chpasswd \
 && svc=$([ "${ENGINE}" = postgresql ] && echo postgres || echo mysql) \
 && usermod -s /bin/bash "$svc" && echo "$svc:Svc-pass-1" | chpasswd \
 && echo 'dbfleet_t_nopw ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/nopw \
 && echo 'dbfleet_t_sudopw ALL=(ALL) ALL' > /etc/sudoers.d/sudopw \
 && chmod 440 /etc/sudoers.d/nopw /etc/sudoers.d/sudopw \
 && echo 'root:Root-pass-1' | chpasswd

RUN printf '%s\n' \
  'PasswordAuthentication yes' 'PubkeyAuthentication yes' 'PermitRootLogin no' \
  'AllowUsers dbfleet_t_login dbfleet_t_nopw dbfleet_t_sudopw' 'AllowTcpForwarding yes' \
  >> /etc/ssh/sshd_config

COPY systemctl.sh /usr/local/bin/systemctl
COPY journalctl.sh /usr/local/bin/journalctl
COPY entrypoint.sh /usr/local/bin/tb-entrypoint.sh
RUN chmod +x /usr/local/bin/tb-entrypoint.sh /usr/local/bin/systemctl /usr/local/bin/journalctl
ENTRYPOINT ["tb-entrypoint.sh"]
CMD []
