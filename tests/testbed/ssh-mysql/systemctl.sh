#!/bin/bash
# A stand-in for systemctl in the MySQL / MariaDB test containers (containers have no systemd) that REALLY starts
# and stops the database, so a test can prove the database itself stopped, not just that a unit said so.
# The engine comes from /etc/tb_engine: "mysql" (unit mysqld) or "mariadb" (unit mariadb, alias mysql).
# A server started by hand (TB_MODE=manual) is NOT managed by the unit, like a real server where someone ran
# mysqld themselves.
ENGINE=$(cat /etc/tb_engine 2>/dev/null || echo mysql)
if [ "$ENGINE" = mariadb ]; then UNIT=mariadb; DAEMON=/usr/sbin/mariadbd; else UNIT=mysqld; DAEMON=/usr/sbin/mysqld; fi
PIDF=/var/run/mysqld/mysqld.pid
mkdir -p /run/shim 2>/dev/null
cmd="$1"; shift
args=(); value=0
for a in "$@"; do case "$a" in --value) value=1;; -p) ;; --*) ;; MainPID|ActiveState|Id) prop="$a";; *) args+=("$a");; esac; done
unit="${args[0]%.service}"
[ "$ENGINE" = mariadb ] && [ "$unit" = mysql ] && unit=mariadb      # Debian/Ubuntu alias
managed="/run/shim/${unit}.managed"
pidfile="/run/shim/${unit}.pid"
alive() { [ -n "$1" ] && [ -d "/proc/$1" ] && ! grep -q '^State:.*Z' "/proc/$1/status" 2>/dev/null; }
db_pid() { cat "$PIDF" 2>/dev/null; }
running() { alive "$(db_pid)"; }
main_pid() { cat "$pidfile" 2>/dev/null; }
record() { db_pid > "$pidfile"; chmod 644 "$pidfile"; touch "$managed"; }
known() { [ "$unit" = "$UNIT" ] || [ "$unit" = mysqld_exporter ]; }
active() { [ "$unit" = "$UNIT" ] && [ -f "$managed" ] && alive "$(main_pid)"; }
need_root() { [ "$(id -u)" = 0 ] || { echo "Failed to ${cmd} ${unit}.service: Interactive authentication required." >&2; exit 1; }; }
start_db() {
  mkdir -p /var/run/mysqld && chown mysql:mysql /var/run/mysqld
  su mysql -s /bin/bash -c "setsid nohup $DAEMON </dev/null >/dev/null 2>&1 &"
  for _ in $(seq 1 60); do running && [ -S /var/run/mysqld/mysqld.sock ] && return 0; sleep 1; done
  return 1
}
stop_db() {
  local p; p=$(db_pid); [ -n "$p" ] || return 0
  kill -TERM "$p" 2>/dev/null
  for _ in $(seq 1 60); do alive "$p" || return 0; sleep 1; done
  return 1
}
case "$cmd" in
  cat)
    if [ "$unit" = "$UNIT" ]; then printf '[Unit]\nDescription=%s database server\n[Service]\nUser=mysql\nExecStart=%s\n' "$ENGINE" "$DAEMON"
    elif [ "$unit" = mysqld_exporter ]; then printf '[Unit]\nDescription=Prometheus exporter for MySQL\n[Service]\nExecStart=/usr/bin/mysqld_exporter\n'
    else echo "No files found for ${unit}." >&2; exit 1; fi ;;
  is-enabled) known && { echo enabled; exit 0; }; echo not-found; exit 1 ;;
  is-active) if [ "$unit" = mysqld_exporter ]; then echo active; exit 0; fi; if active; then echo active; exit 0; fi; echo inactive; exit 3 ;;
  show)
    pid=0; active && pid=$(main_pid)
    if [ "$prop" = Id ]; then known || exit 1; [ $value = 1 ] && echo "${unit}.service" || echo "Id=${unit}.service"
    elif [ "$prop" = ActiveState ]; then s=inactive; active && s=active; [ $value = 1 ] && echo "$s" || echo "ActiveState=$s";
    else [ $value = 1 ] && echo "$pid" || echo "MainPID=$pid"; fi ;;
  list-units)
    echo "mysqld_exporter.service loaded active running Prometheus exporter for MySQL"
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
        start_db && record ;;
      restart)
        [ -f "$managed" ] && stop_db && rm -f "$managed" "$pidfile"
        if running; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        start_db && record ;;
      reload) echo "Failed to reload ${unit}.service: Job type reload is not applicable for unit ${unit}.service." >&2; exit 1 ;;
    esac ;;
  *) echo "systemctl shim: unsupported command ${cmd}" >&2; exit 1 ;;
esac
