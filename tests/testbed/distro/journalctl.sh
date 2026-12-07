#!/bin/bash
# A stand-in for journalctl in the RHEL test containers: what a service printed (kept by the systemctl stand-in),
# for `journalctl -u UNIT [--since @EPOCH] [-o cat] [--no-pager] [-n N]`.
unit=""; since=0; n=100000
while [ $# -gt 0 ]; do
  case "$1" in
    -u) unit="${2%.service}"; shift ;;
    --since) since="${2#@}"; shift ;;
    -n) n="$2"; shift ;;
    -o) shift ;;
  esac
  shift
done
f="/run/shim/journal-${unit}.log"
[ -f "$f" ] || { echo "-- No entries --"; exit 0; }
awk -v s="$since" '$1 >= s { sub(/^[0-9]+ /, ""); print }' "$f" | tail -n "$n"
