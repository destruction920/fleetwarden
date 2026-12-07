#!/bin/bash
# A stand-in for systemctl in the test container (containers have no systemd) that REALLY starts and stops
# PostgreSQL, so a test can prove the database itself stopped, not just that a unit said so.
#
# Unit files: postgresql-16 (the real service: it manages the cluster in $PGDATA) and postgresql (Debian-style
# umbrella unit that exists but manages nothing). A cluster started by hand with pg_ctl (TB_MODE=manual) is NOT
# managed by any unit, exactly like a real server where someone ran pg_ctl themselves.
DATA=/var/lib/postgresql/data
PGCTL=/usr/lib/postgresql/16/bin/pg_ctl
mkdir -p /run/shim 2>/dev/null
cmd="$1"; shift
args=(); value=0
for a in "$@"; do case "$a" in --value) value=1;; -p) ;; --*) ;; MainPID|ActiveState) prop="$a";; *) args+=("$a");; esac; done
unit="${args[0]%.service}"
managed="/run/shim/${unit}.managed"
# Like real systemd, anyone may ask about a unit: the main process is recorded in a file everyone can read.
pidfile="/run/shim/${unit}.pid"
alive() { [ -n "$1" ] && [ -d "/proc/$1" ] && ! grep -q '^State:.*Z' "/proc/$1/status" 2>/dev/null; }
pg_running() { alive "$(head -n 1 "$DATA/postmaster.pid" 2>/dev/null || cat /run/shim/*.pid 2>/dev/null | head -n 1)"; }
main_pid() { cat "$pidfile" 2>/dev/null; }
record() { head -n 1 "$DATA/postmaster.pid" > "$pidfile"; chmod 644 "$pidfile"; touch "$managed"; }
known() { case "$unit" in postgresql|postgresql-16|postgres_exporter) return 0;; *) return 1;; esac; }
active() { [ "$unit" = postgresql-16 ] && [ -f "$managed" ] && alive "$(main_pid)"; }
need_root() { [ "$(id -u)" = 0 ] || { echo "Failed to ${cmd} ${unit}.service: Interactive authentication required." >&2; exit 1; }; }
case "$cmd" in
  cat)
    case "$unit" in
      postgresql-16) printf '[Unit]
Description=PostgreSQL 16 database server
[Service]
Environment=PGDATA=%s/
ExecStart=/usr/lib/postgresql/16/bin/postgres -D ${PGDATA}
' "$DATA" ;;
      postgresql) printf '[Unit]
Description=PostgreSQL RDBMS (umbrella)
[Service]
ExecStart=/bin/true
' ;;
      postgres_exporter) printf '[Unit]
Description=Prometheus exporter for PostgreSQL
[Service]
ExecStart=/usr/bin/postgres_exporter --web.listen-address=:9187
' ;;
      *) echo "No files found for ${unit}." >&2; exit 1 ;;
    esac ;;
  is-enabled) case "$unit" in postgresql-16|postgres_exporter) echo enabled; exit 0;; esac; known && { echo static; exit 0; }; echo "not-found"; exit 1 ;;
  is-active) if [ "$unit" = postgres_exporter ]; then echo active; exit 0; fi; if known && active; then echo active; exit 0; fi; echo inactive; exit 3 ;;
  show)
    pid=0; active && pid=$(main_pid)
    if [ "$prop" = ActiveState ]; then s=inactive; active && s=active; [ $value = 1 ] && echo "$s" || echo "ActiveState=$s";
    else [ $value = 1 ] && echo "$pid" || echo "MainPID=$pid"; fi ;;
  list-units)
    echo "postgres_exporter.service loaded active running Prometheus exporter for PostgreSQL"
    echo "postgresql.service loaded inactive dead PostgreSQL RDBMS (umbrella)"
    if unit=postgresql-16 managed=/run/shim/postgresql-16.managed pidfile=/run/shim/postgresql-16.pid active; then echo "postgresql-16.service loaded active running PostgreSQL 16 database server"; else echo "postgresql-16.service loaded inactive dead PostgreSQL 16 database server"; fi ;;
  start|stop|restart|reload)
    need_root
    known || { echo "Failed to ${cmd} ${unit}.service: Unit ${unit}.service not found." >&2; exit 5; }
    echo "${cmd} ${unit}" >> /run/shim/calls.log
    [ "$unit" = postgresql ] && exit 0                       # the umbrella unit does nothing, like on Debian
    case "$cmd" in
      stop) if [ -f "$managed" ]; then su postgres -c "$PGCTL -D $DATA stop -m fast -w" >/dev/null 2>&1; rm -f "$managed" "$pidfile"; fi ;;
      start)
        if active; then exit 0; fi
        if su postgres -c "$PGCTL -D $DATA status" >/dev/null 2>&1; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        su postgres -c "$PGCTL -D $DATA -l /var/log/postgresql/unit.log -w start" >/dev/null 2>&1 && record ;;
      restart)
        [ -f "$managed" ] && su postgres -c "$PGCTL -D $DATA stop -m fast -w" >/dev/null 2>&1 && rm -f "$managed" "$pidfile"
        if su postgres -c "$PGCTL -D $DATA status" >/dev/null 2>&1; then echo "Job for ${unit}.service failed: the port is already in use by a server that was started by hand." >&2; exit 1; fi
        su postgres -c "$PGCTL -D $DATA -l /var/log/postgresql/unit.log -w start" >/dev/null 2>&1 && record ;;
      reload) active || { echo "Failed to reload ${unit}.service: Job type reload is not applicable for unit ${unit}.service." >&2; exit 1; }
              su postgres -c "$PGCTL -D $DATA reload" >/dev/null 2>&1 ;;
    esac ;;
  *) echo "systemctl shim: unsupported command ${cmd}" >&2; exit 1 ;;
esac
