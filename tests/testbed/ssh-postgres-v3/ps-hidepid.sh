#!/bin/sh
# Stand-in for a server mounted with hidepid=2: a user sees only its own processes (root sees all).
# Active only when the container was started with TB_HIDEPID=1.
if [ -f /etc/tb_hidepid ] && [ "$(id -u)" != 0 ]; then
  me=$(id -un)
  /bin/ps -eo user:32=,pid=,ppid=,stat=,comm=,args= | awk -v me="$me" '$1==me {sub(/^[^ ]+ +/, ""); print}'
  exit 0
fi
exec /bin/ps "$@"
