#!/bin/bash
# A stand-in for systemctl in the disposable distribution containers (containers have no systemd) that REALLY
# starts and stops the database, so a test proves the database itself changed. What it runs comes from
# /etc/tb_env (written when the image was built): the unit name the distribution uses, the data folder, programs.
[ -f /etc/tb_env ] || exit 0          # while the packages are being installed: nothing to manage yet
. /etc/tb_env
mkdir -p /run/shim 2>/dev/null
cmd="$1"; shift
args=(); value=0; prop=
for a in "$@"; do case "$a" in --value) value=1;; -p) ;; --*) ;; MainPID|ActiveState|Id) prop="$a";; *) args+=("$a");; esac; done
unit="${args[0]%.service}"
case "$ENGINE:$unit" in mariadb:mysql|mariadb:mysqld|mysql:mysql|mysql:mysqld) unit=$UNIT;; esac
managed="/run/shim/${unit}.managed"
pidfile="/run/shim/${unit}.pid"
if [ "$ENGINE" = postgresql ]; then PIDF=$DATA/postmaster.pid; else PIDF=/run/mysqld/mysqld.pid; fi
alive() { [ -n "$1" ] && [ -d "/proc/$1" ] && ! grep -q '^State:.*Z' "/proc/$1/status" 2>/dev/null; }
db_pid() {   # the pid file where the package keeps it (SUSE's Oracle MySQL: /run/mysql/mysqld.pid)
  if [ "$ENGINE" = postgresql ]; then head -n 1 "$PIDF" 2>/dev/null; return; fi
  local f; for f in /run/mysqld/mysqld.pid /run/mysql/mysqld.pid /run/mariadb/mariadb.pid; do [ -s "$f" ] && { head -n 1 "$f"; return; }; done
}
running() { alive "$(db_pid)"; }
main_pid() { cat "$pidfile" 2>/dev/null; }
record() { db_pid > "$pidfile"; chmod 644 "$pidfile"; touch "$managed"; }
known() { [ "$unit" = "$UNIT" ]; }
active() { known && [ -f "$managed" ] && alive "$(main_pid)"; }
need_root() { [ "$(id -u)" = 0 ] || { echo "Failed to ${cmd} ${unit}.service: Interactive authentication required." >&2; exit 1; }; }
# what the service printed, kept like the system journal does (each line with the time it was kept)
journal() { [ -f "$1" ] && awk -v t="$(date +%s)" '{print t " " $0}' "$1" >> "/run/shim/journal-${UNIT}.log"; rm -f "$1"; }
start_db() {
  local out=/tmp/shim-start-output.$$ rc
  if [ "$ENGINE" = postgresql ]; then
    mkdir -p /run/postgresql && chown postgres:postgres /run/postgresql     # systemd's tmpfiles makes it on a real server
    rm -f "$out"
    deb=$(ls /var/log/postgresql/postgresql-*-main.log 2>/dev/null | head -n 1)
    if [ -n "$CONF" ] && [ -n "$deb" ]; then     # Debian / Ubuntu: pg_ctlcluster writes to /var/log/postgresql/postgresql-M-main.log
      su postgres -c "$PGBIN/pg_ctl -D $DATA -o '-c config_file=$CONF' -w -t 60 -l $deb start" >/dev/null 2>&1; return $?
    elif [ -n "$CONF" ]; then su postgres -c "$PGBIN/pg_ctl -D $DATA -o '-c config_file=$CONF' -w -t 60 -l $out start" >/dev/null 2>&1; rc=$?
    else su postgres -c "$PGBIN/pg_ctl -D $DATA -w -t 60 -l $out start" >/dev/null 2>&1; rc=$?; fi
    journal "$out"; return $rc
  fi
  mkdir -p /run/mysqld && chown mysql:mysql /run/mysqld
  rm -f "$out"; touch "$out"; chmod 666 "$out"
  # nothing left behind may hold the caller's output open (systemd detaches the service the same way)
  su mysql -s /bin/bash -c "cd / && setsid nohup $DAEMON </dev/null >>$out 2>&1 &" </dev/null >/dev/null 2>&1
  for i in $(seq 1 90); do
    # the socket where the package puts it: /run/mysqld/mysqld.sock, or /var/lib/mysql/mysql.sock (Oracle's RPMs)
    if running && { [ -S /run/mysqld/mysqld.sock ] || [ -S /var/lib/mysql/mysql.sock ]; }; then journal "$out"; return 0; fi
    if [ "$i" -ge 5 ] && ! pgrep -u mysql -x "$(basename "$DAEMON")" >/dev/null; then journal "$out"; return 1; fi
    sleep 1
  done
  journal "$out"; return 1
}
stop_db() {
  if [ "$ENGINE" = postgresql ]; then su postgres -c "$PGBIN/pg_ctl -D $DATA stop -m fast -w" >/dev/null 2>&1; return 0; fi
  local p; p=$(db_pid); [ -n "$p" ] || return 0
  kill -TERM "$p" 2>/dev/null
  for _ in $(seq 1 90); do alive "$p" || return 0; sleep 1; done
  return 1
}
case "$cmd" in
  cat)
    known || { echo "No files found for ${unit}." >&2; exit 1; }
    if [ "$ENGINE" = postgresql ]; then printf '[Unit]\nDescription=PostgreSQL database server\n[Service]\nUser=postgres\nEnvironment=PGDATA=%s/\nExecStart=%s/postgres -D ${PGDATA}\n' "$DATA" "$PGBIN"
    else printf '[Unit]\nDescription=%s database server\n[Service]\nUser=mysql\nExecStart=%s $MYSQLD_OPTS\n' "$ENGINE" "$DAEMON"; fi ;;
  is-enabled) known && { echo enabled; exit 0; }; echo not-found; exit 1 ;;
  is-active) if active; then echo active; exit 0; fi; echo inactive; exit 3 ;;
  show)
    pid=0; active && pid=$(main_pid)
    if [ "$prop" = Id ]; then known || exit 1; [ $value = 1 ] && echo "${unit}.service" || echo "Id=${unit}.service"
    elif [ "$prop" = ActiveState ]; then s=inactive; active && s=active; [ $value = 1 ] && echo "$s" || echo "ActiveState=$s";
    else [ $value = 1 ] && echo "$pid" || echo "MainPID=$pid"; fi ;;
  list-units)
    if unit=$UNIT managed=/run/shim/$UNIT.managed pidfile=/run/shim/$UNIT.pid active; then echo "$UNIT.service loaded active running $ENGINE database server"; else echo "$UNIT.service loaded inactive dead $ENGINE database server"; fi ;;
  daemon-reload) exit 0 ;;
  start|stop|restart|reload|try-restart|condrestart)
    need_root
    known || { echo "Failed to ${cmd} ${unit}.service: Unit ${unit}.service not found." >&2; exit 5; }
    echo "${cmd} ${unit}" >> /run/shim/calls.log
    case "$cmd" in
      stop) if [ -f "$managed" ]; then stop_db; rm -f "$managed" "$pidfile"; fi ;;
      start)
        if active; then exit 0; fi
        if running; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        start_db && record || { echo "Job for ${unit}.service failed because the control process exited with error code." >&2; exit 1; } ;;
      restart|try-restart|condrestart)
        if [ "$cmd" != restart ] && ! active; then exit 0; fi
        [ -f "$managed" ] && stop_db && rm -f "$managed" "$pidfile"
        start_db && record || { echo "Job for ${unit}.service failed because the control process exited with error code." >&2; exit 1; } ;;
      reload)
        if [ "$ENGINE" = postgresql ] && active; then su postgres -c "$PGBIN/pg_ctl -D $DATA reload" >/dev/null 2>&1; exit 0; fi
        echo "Failed to reload ${unit}.service: Job type reload is not applicable for unit ${unit}.service." >&2; exit 1 ;;
    esac ;;
  *) exit 0 ;;   # anything else (enable, mask, preset ... called by package scripts) changes nothing here
esac
