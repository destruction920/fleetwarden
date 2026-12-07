#!/bin/bash
# A stand-in for systemctl in the RHEL-family test containers (containers have no systemd) that REALLY starts and
# stops the database, so a test can prove the database itself stopped, not just that a unit said so.
# Units as RHEL has them: postgresql-16 (PGDG), mysqld (AppStream MySQL), mariadb (AppStream MariaDB, aliases
# mysql and mysqld). The engine comes from /etc/tb_engine.
ENGINE=$(cat /etc/tb_engine 2>/dev/null || echo postgresql)
case "$ENGINE" in
  postgresql) UNIT=postgresql-16; DATA=/var/lib/pgsql/16/data; PIDF=$DATA/postmaster.pid; SVC=postgres ;;
  mysql)      UNIT=mysqld;  DAEMON=/usr/libexec/mysqld;  RUND=/run/mysqld;  PIDF=/run/mysqld/mysqld.pid;   SVC=mysql ;;
  mariadb)    UNIT=mariadb; DAEMON=/usr/libexec/mariadbd; RUND=/run/mariadb; PIDF=/run/mariadb/mariadb.pid; SVC=mysql ;;
esac
PGCTL=/usr/pgsql-16/bin/pg_ctl
mkdir -p /run/shim 2>/dev/null
cmd="$1"; shift
args=(); value=0
for a in "$@"; do case "$a" in --value) value=1;; -p) ;; --*) ;; MainPID|ActiveState|Id) prop="$a";; *) args+=("$a");; esac; done
unit="${args[0]%.service}"
[ "$ENGINE" = mariadb ] && { [ "$unit" = mysql ] || [ "$unit" = mysqld ]; } && unit=mariadb
managed="/run/shim/${unit}.managed"
pidfile="/run/shim/${unit}.pid"
alive() { [ -n "$1" ] && [ -d "/proc/$1" ] && ! grep -q '^State:.*Z' "/proc/$1/status" 2>/dev/null; }
db_pid() { head -n 1 "$PIDF" 2>/dev/null; }
running() { alive "$(db_pid)"; }
main_pid() { cat "$pidfile" 2>/dev/null; }
record() { db_pid > "$pidfile"; chmod 644 "$pidfile"; touch "$managed"; }
known() { [ "$unit" = "$UNIT" ]; }
active() { known && [ -f "$managed" ] && alive "$(main_pid)"; }
need_root() { [ "$(id -u)" = 0 ] || { echo "Failed to ${cmd} ${unit}.service: Interactive authentication required." >&2; exit 1; }; }
start_db() {
  local out=/tmp/shim-start-output.$$ rc
  if [ "$ENGINE" = postgresql ]; then
    rm -f "$out"; su postgres -c "$PGCTL -D $DATA -w -t 60 -l $out start" >/dev/null 2>&1; rc=$?
    journal "$out"; return $rc
  fi
  mkdir -p "$RUND" && chown mysql:mysql "$RUND"
  rm -f "$out"; touch "$out"; chmod 666 "$out"
  su mysql -s /bin/bash -c "cd / && setsid nohup $DAEMON --basedir=/usr </dev/null >>$out 2>&1 &"
  for i in $(seq 1 60); do
    if running && [ -S /var/lib/mysql/mysql.sock ]; then journal "$out"; return 0; fi
    if [ "$i" -ge 5 ] && ! pgrep -u mysql -x "$(basename $DAEMON)" >/dev/null; then journal "$out"; return 1; fi
    sleep 1
  done
  journal "$out"; return 1
}
# what the service printed, kept like the system journal does (each line with the time it was kept)
journal() { [ -f "$1" ] && awk -v t="$(date +%s)" '{print t " " $0}' "$1" >> "/run/shim/journal-${UNIT}.log"; rm -f "$1"; }
stop_db() {
  if [ "$ENGINE" = postgresql ]; then su postgres -c "$PGCTL -D $DATA stop -m fast -w" >/dev/null 2>&1; return 0; fi
  local p; p=$(db_pid); [ -n "$p" ] || return 0
  kill -TERM "$p" 2>/dev/null
  for _ in $(seq 1 60); do alive "$p" || return 0; sleep 1; done
  return 1
}
case "$cmd" in
  cat)
    known || { echo "No files found for ${unit}." >&2; exit 1; }
    if [ "$ENGINE" = postgresql ]; then printf '[Unit]\nDescription=PostgreSQL 16 database server\n[Service]\nUser=postgres\nEnvironment=PGDATA=%s/\nExecStart=/usr/pgsql-16/bin/postmaster -D ${PGDATA}\n' "$DATA"
    else printf '[Unit]\nDescription=%s database server\n[Service]\nUser=mysql\nExecStart=%s --basedir=/usr $MYSQLD_OPTS\n' "$ENGINE" "$DAEMON"; fi ;;
  is-enabled) known && { echo enabled; exit 0; }; echo not-found; exit 1 ;;
  is-active) if active; then echo active; exit 0; fi; echo inactive; exit 3 ;;
  show)
    pid=0; active && pid=$(main_pid)
    if [ "$prop" = Id ]; then known || exit 1; [ $value = 1 ] && echo "${unit}.service" || echo "Id=${unit}.service"
    elif [ "$prop" = ActiveState ]; then s=inactive; active && s=active; [ $value = 1 ] && echo "$s" || echo "ActiveState=$s";
    else [ $value = 1 ] && echo "$pid" || echo "MainPID=$pid"; fi ;;
  list-units)
    if unit=$UNIT managed=/run/shim/$UNIT.managed pidfile=/run/shim/$UNIT.pid active; then echo "$UNIT.service loaded active running $ENGINE database server"; else echo "$UNIT.service loaded inactive dead $ENGINE database server"; fi ;;
  start|stop|restart|reload)
    need_root
    known || { echo "Failed to ${cmd} ${unit}.service: Unit ${unit}.service not found." >&2; exit 5; }
    echo "${cmd} ${unit}" >> /run/shim/calls.log
    case "$cmd" in
      stop) if [ -f "$managed" ]; then stop_db; rm -f "$managed" "$pidfile"; fi ;;
      start)
        if active; then exit 0; fi
        if running; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        start_db && record || { echo "Job for ${unit}.service failed because the control process exited with error code." >&2; exit 1; } ;;
      restart)
        [ -f "$managed" ] && stop_db && rm -f "$managed" "$pidfile"
        if running; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        start_db && record || { echo "Job for ${unit}.service failed because the control process exited with error code." >&2; exit 1; } ;;
      reload)
        if [ "$ENGINE" = postgresql ] && active; then su postgres -c "$PGCTL -D $DATA reload" >/dev/null 2>&1; exit 0; fi
        echo "Failed to reload ${unit}.service: Job type reload is not applicable for unit ${unit}.service." >&2; exit 1 ;;
    esac ;;
  *) echo "systemctl shim: unsupported command ${cmd}" >&2; exit 1 ;;
esac
