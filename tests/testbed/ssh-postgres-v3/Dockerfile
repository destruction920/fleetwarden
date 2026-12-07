# Disposable "server" for the portal's SSH tests: a real sshd, real accounts for every login style,
# and a real PostgreSQL. Never used outside the test suite.
FROM postgres:16

RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends openssh-server sudo python3 cron >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /run/sshd

# accounts: login (key or password), the database service account (postgres) with a known su password,
# one sudoer without a password, one whose sudo asks for the user's own password
RUN useradd -m -s /bin/bash dbfleet_t_login   && echo 'dbfleet_t_login:Login-pass-1' | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_nopw    && echo 'dbfleet_t_nopw:Nopw-pass-1'   | chpasswd \
 && useradd -m -s /bin/bash dbfleet_t_sudopw  && echo 'dbfleet_t_sudopw:Sudo-pass-1' | chpasswd \
 && echo 'postgres:Svc-pass-1' | chpasswd \
 && echo 'dbfleet_t_nopw ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/nopw \
 && echo 'dbfleet_t_sudopw ALL=(ALL) ALL' > /etc/sudoers.d/sudopw \
 && chmod 440 /etc/sudoers.d/nopw /etc/sudoers.d/sudopw

RUN printf '%s\n' \
  'PasswordAuthentication yes' 'PubkeyAuthentication yes' 'PermitRootLogin no' \
  'AllowUsers dbfleet_t_login dbfleet_t_nopw dbfleet_t_sudopw' 'AllowTcpForwarding yes' \
  >> /etc/ssh/sshd_config

COPY systemctl.sh /usr/local/bin/systemctl
COPY ps-hidepid.sh /usr/local/bin/ps
COPY entrypoint.sh /usr/local/bin/tb-entrypoint.sh
RUN chmod +x /usr/local/bin/tb-entrypoint.sh /usr/local/bin/systemctl /usr/local/bin/ps && echo 'root:Root-pass-1' | chpasswd
ENTRYPOINT ["tb-entrypoint.sh"]
CMD []
