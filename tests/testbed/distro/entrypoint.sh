#!/bin/bash
# sshd, then the database through the stand-in service manager; the first time: the administrator the portal signs
# in with (dbadmin / Db-pass-1 over 127.0.0.1) and a small "shop" database.
. /etc/tb_env
ssh-keygen -A >/dev/null 2>&1
rm -f /run/nologin /var/run/nologin /etc/nologin      # a booting server removes it; a container image may ship it
/usr/sbin/sshd
if [ "$ENGINE" != postgresql ] && [ ! -d /var/lib/mysql/mysql ]; then     # not possible while the image was built
  rm -rf /var/lib/mysql/* 2>/dev/null
  "$DAEMON" --initialize-insecure --user=mysql --datadir=/var/lib/mysql >/dev/null 2>&1 || echo "initialise failed"
fi
systemctl start "$UNIT"
if [ ! -f /var/lib/tb_seeded ]; then
  if [ "$ENGINE" = postgresql ]; then
    su postgres -c "$PGBIN/psql -q -c \"CREATE ROLE dbadmin LOGIN SUPERUSER PASSWORD 'Db-pass-1'\" -c 'CREATE DATABASE shop OWNER dbadmin'" >/dev/null 2>&1
    PGPASSWORD=Db-pass-1 "$PGBIN/psql" -q -h 127.0.0.1 -U dbadmin -d shop \
      -c "CREATE TABLE IF NOT EXISTS orders (id int PRIMARY KEY, note text); INSERT INTO orders VALUES (1,'a'),(2,'b'),(3,'c') ON CONFLICT DO NOTHING" >/dev/null 2>&1
  else
    CLI=$(command -v mariadb || command -v mysql)
    for _ in $(seq 1 30); do $CLI -uroot -e 'SELECT 1' >/dev/null 2>&1 && break; sleep 1; done
    $CLI -uroot -e "CREATE USER IF NOT EXISTS 'dbadmin'@'127.0.0.1' IDENTIFIED BY 'Db-pass-1';
CREATE USER IF NOT EXISTS 'dbadmin'@'localhost' IDENTIFIED BY 'Db-pass-1';
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'127.0.0.1' WITH GRANT OPTION;
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'localhost' WITH GRANT OPTION;
CREATE DATABASE IF NOT EXISTS shop;
CREATE TABLE IF NOT EXISTS shop.orders (id INT PRIMARY KEY, note VARCHAR(40)) ENGINE=InnoDB;
INSERT IGNORE INTO shop.orders VALUES (1,'a'),(2,'b'),(3,'c');" 2>/dev/null
  fi
  touch /var/lib/tb_seeded
fi
echo "$ENGINE ready for start up."
exec sleep infinity
