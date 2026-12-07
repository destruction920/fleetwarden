#!/bin/bash
# sshd, then the real database (engine from /etc/tb_engine), started through the stand-in service manager.
# PostgreSQL: initdb like postgresql-16-setup does (logging_collector on, logs in data/log); the portal signs in
# as "dbadmin" (password Db-pass-1) over 127.0.0.1. MySQL / MariaDB: the same administrator, and a "shop" database.
ssh-keygen -A >/dev/null 2>&1
/usr/sbin/sshd
ENGINE=$(cat /etc/tb_engine)
if [ "$ENGINE" = postgresql ]; then
  DATA=/var/lib/pgsql/16/data
  if [ ! -s "$DATA/PG_VERSION" ]; then
    mkdir -p "$DATA" && chown -R postgres:postgres /var/lib/pgsql && chmod 700 "$DATA"
    su postgres -c "/usr/pgsql-16/bin/initdb -D $DATA --auth-local=peer --auth-host=scram-sha-256" >/dev/null
    echo "listen_addresses = '*'" >> "$DATA/postgresql.conf"
  fi
  systemctl start postgresql-16
  su postgres -c "/usr/pgsql-16/bin/psql -q -c \"CREATE ROLE dbadmin LOGIN SUPERUSER PASSWORD 'Db-pass-1'\" -c 'CREATE DATABASE shop OWNER dbadmin'" >/dev/null 2>&1
  PGPASSWORD=Db-pass-1 /usr/pgsql-16/bin/psql -q -h 127.0.0.1 -U dbadmin -d shop \
    -c "CREATE TABLE IF NOT EXISTS orders (id int PRIMARY KEY, note text); INSERT INTO orders VALUES (1,'a'),(2,'b'),(3,'c') ON CONFLICT DO NOTHING" >/dev/null 2>&1
else
  mkdir -p /var/log/mysql /var/log/mariadb /run/mysqld /run/mariadb && chown mysql:mysql /var/log/mysql /var/log/mariadb /run/mysqld /run/mariadb
  if [ ! -d /var/lib/mysql/mysql ]; then
    mkdir -p /var/lib/mysql && chown mysql:mysql /var/lib/mysql
    if [ "$ENGINE" = mariadb ]; then mariadb-install-db --user=mysql --datadir=/var/lib/mysql --skip-test-db >/dev/null 2>&1
    else /usr/libexec/mysqld --initialize-insecure --user=mysql --datadir=/var/lib/mysql >/dev/null 2>&1; fi
  fi
  if [ "$ENGINE" = mariadb ]; then systemctl start mariadb; CLI=mariadb; else systemctl start mysqld; CLI=mysql; fi
  for _ in $(seq 1 30); do $CLI -uroot -e 'SELECT 1' >/dev/null 2>&1 && break; sleep 1; done
  $CLI -uroot -e "CREATE USER IF NOT EXISTS 'dbadmin'@'127.0.0.1' IDENTIFIED BY 'Db-pass-1';
CREATE USER IF NOT EXISTS 'dbadmin'@'localhost' IDENTIFIED BY 'Db-pass-1';
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'127.0.0.1' WITH GRANT OPTION;
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'localhost' WITH GRANT OPTION;
CREATE DATABASE IF NOT EXISTS shop;
CREATE TABLE IF NOT EXISTS shop.orders (id INT PRIMARY KEY, note VARCHAR(40)) ENGINE=InnoDB;
INSERT IGNORE INTO shop.orders VALUES (1,'a'),(2,'b'),(3,'c');" 2>/dev/null
fi
echo "$ENGINE ready for start up."
exec sleep infinity
