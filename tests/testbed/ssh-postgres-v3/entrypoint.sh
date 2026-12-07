#!/bin/bash
# sshd, then a real PostgreSQL cluster. TB_MODE=unit (default): started through the stand-in service manager.
# TB_MODE=manual: started by hand with pg_ctl, so the postgresql-16 unit exists but does not manage it.
ssh-keygen -A >/dev/null 2>&1
[ "${TB_HIDEPID:-0}" = 1 ] && touch /etc/tb_hidepid
/usr/sbin/sshd
DATA=/var/lib/postgresql/data
mkdir -p /var/log/postgresql && chown postgres:postgres /var/log/postgresql
if [ ! -s "$DATA/PG_VERSION" ]; then
  mkdir -p "$DATA" && chown postgres:postgres "$DATA" && chmod 700 "$DATA"
  su postgres -c "/usr/lib/postgresql/16/bin/initdb -D $DATA --auth-local=trust --auth-host=scram-sha-256" >/dev/null
  echo "listen_addresses = '*'" >> "$DATA/postgresql.conf"
fi
if [ "${TB_MODE:-unit}" = manual ]; then
  su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D $DATA -l /var/log/postgresql/manual.log -w start" >/dev/null
else
  systemctl start postgresql-16
fi
echo "PostgreSQL init process complete; ready for start up."
exec sleep infinity
