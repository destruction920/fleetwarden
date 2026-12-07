# Disposable MySQL or MariaDB "server" for the portal's SSH tests: a real sshd, real accounts for every login
# style, and a real database. Build with --build-arg BASE=mysql:8.4 ENGINE=mysql, or BASE=mariadb:11 ENGINE=mariadb.
# Never used outside the test suite.
ARG BASE=mysql:8.4
FROM ${BASE}
ARG ENGINE=mysql
# PIN: install this older build of the MySQL server instead (to test minor updates and their rollback)
ARG PIN=

RUN if command -v microdnf >/dev/null; then \
      microdnf install -y openssh-server sudo procps-ng shadow-utils tar gzip findutils >/dev/null && microdnf clean all; \
    else \
      apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends openssh-server sudo procps >/dev/null \
      && rm -rf /var/lib/apt/lists/*; \
    fi \
 && if [ -n "${PIN}" ]; then microdnf -y install "mysql-community-server-minimal-${PIN}" >/dev/null && microdnf clean all; fi \
 && mkdir -p /run/sshd && echo "${ENGINE}" > /etc/tb_engine

# accounts: login (key or password), the database service account (mysql) with a known su password,
# one sudoer without a password, one whose sudo asks for the user's own password
RUN useradd -m -s /bin/bash dbfleet_t_login   && echo 'dbfleet_t_login:Login-pass-1' | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_nopw    && echo 'dbfleet_t_nopw:Nopw-pass-1'   | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_sudopw  && echo 'dbfleet_t_sudopw:Sudo-pass-1' | chpasswd \
 && usermod -s /bin/bash mysql && echo 'mysql:Svc-pass-1' | chpasswd \
 && mkdir -p /etc/sudoers.d \
 && echo 'dbfleet_t_nopw ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/nopw \
 && echo 'dbfleet_t_sudopw ALL=(ALL) ALL' > /etc/sudoers.d/sudopw \
 && chmod 440 /etc/sudoers.d/nopw /etc/sudoers.d/sudopw \
 && echo 'root:Root-pass-1' | chpasswd

RUN printf '%s\n' \
  'PasswordAuthentication yes' 'PubkeyAuthentication yes' 'PermitRootLogin no' \
  'AllowUsers dbfleet_t_login dbfleet_t_nopw dbfleet_t_sudopw' 'AllowTcpForwarding yes' \
  >> /etc/ssh/sshd_config

# the error log in a file, like a real server
RUN if [ "${ENGINE}" = mariadb ]; then f=/etc/mysql/mariadb.conf.d/99-testbed.cnf; mkdir -p /etc/mysql/mariadb.conf.d; \
    else f=/etc/mysql/conf.d/99-testbed.cnf; mkdir -p /etc/mysql/conf.d; fi; \
    printf '[mysqld]\nlog-error=/var/log/mysql/error.log\npid-file=/var/run/mysqld/mysqld.pid\nsocket=/var/run/mysqld/mysqld.sock\nbind-address=0.0.0.0\n' > "$f"

COPY systemctl.sh /usr/local/bin/systemctl
COPY entrypoint.sh /usr/local/bin/tb-entrypoint.sh
RUN chmod +x /usr/local/bin/tb-entrypoint.sh /usr/local/bin/systemctl
ENTRYPOINT ["tb-entrypoint.sh"]
CMD []
