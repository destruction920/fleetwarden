#!/bin/bash
# sshd, then a real MySQL or MariaDB server (engine from /etc/tb_engine).
# TB_MODE=unit (default): started through the stand-in service manager. TB_MODE=manual: started by hand.
# An administrator "dbadmin" (password Db-pass-1) may sign in over 127.0.0.1, like the portal does.
ssh-keygen -A >/dev/null 2>&1
/usr/sbin/sshd
ENGINE=$(cat /etc/tb_engine)
DATA=/var/lib/mysql
mkdir -p /var/run/mysqld /var/log/mysql && chown mysql:mysql /var/run/mysqld /var/log/mysql
if [ ! -d "$DATA/mysql" ]; then
  mkdir -p "$DATA" && chown mysql:mysql "$DATA"
  if [ "$ENGINE" = mariadb ]; then
    mariadb-install-db --user=mysql --datadir="$DATA" --skip-test-db >/dev/null 2>&1
  else
    mysqld --initialize-insecure --user=mysql --datadir="$DATA" >/dev/null 2>&1
  fi
fi
if [ "${TB_MODE:-unit}" = manual ]; then
  if [ "$ENGINE" = mariadb ]; then D=/usr/sbin/mariadbd; else D=/usr/sbin/mysqld; fi
  su mysql -s /bin/bash -c "setsid nohup $D </dev/null >/dev/null 2>&1 &"
  for _ in $(seq 1 60); do [ -S /var/run/mysqld/mysqld.sock ] && break; sleep 1; done
else
  [ "$ENGINE" = mariadb ] && systemctl start mariadb || systemctl start mysqld
fi
if [ "$ENGINE" = mariadb ]; then CLI=mariadb; else CLI=mysql; fi
for _ in $(seq 1 30); do $CLI -uroot -e 'SELECT 1' >/dev/null 2>&1 && break; sleep 1; done
$CLI -uroot -e "CREATE USER IF NOT EXISTS 'dbadmin'@'127.0.0.1' IDENTIFIED BY 'Db-pass-1';
CREATE USER IF NOT EXISTS 'dbadmin'@'localhost' IDENTIFIED BY 'Db-pass-1';
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'127.0.0.1' WITH GRANT OPTION;
GRANT ALL PRIVILEGES ON *.* TO 'dbadmin'@'localhost' WITH GRANT OPTION;
CREATE DATABASE IF NOT EXISTS shop;
CREATE TABLE IF NOT EXISTS shop.orders (id INT PRIMARY KEY, note VARCHAR(40)) ENGINE=InnoDB;
INSERT IGNORE INTO shop.orders VALUES (1,'a'),(2,'b'),(3,'c');" 2>/dev/null
echo "$ENGINE ready for start up."
exec sleep infinity
