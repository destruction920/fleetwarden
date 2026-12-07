#!/bin/bash
# A stand-in for systemctl in the test container (containers have no systemd). Keeps a state per unit in /run/shim.
# Only root may change state, like the real thing. "restart"/"start" report "activating" for 3 seconds and
# then "active": derived from a timestamp (no background process), so callers must poll, as with the real one.
mkdir -p /run/shim
cmd="$1"; shift
args=()
for a in "$@"; do case "$a" in --*) ;; *) args+=("$a");; esac; done
unit="${args[0]}"
state_file="/run/shim/${unit}.state"
known() { case "$unit" in postgresql|postgresql-16) return 0;; *) return 1;; esac; }
current_state() {
  local raw word since now
  raw=$(cat "$state_file" 2>/dev/null || echo "active")
  word=${raw%% *}
  if [ "$word" = "activating" ]; then
    since=${raw#* }; now=$(date +%s)
    if [ $((now - since)) -ge 3 ]; then echo active; else echo activating; fi
  else
    echo "$word"
  fi
}
case "$cmd" in
  cat)
    if known; then echo "[Unit]"; exit 0; fi
    echo "No files found for ${unit}." >&2; exit 1 ;;
  is-active)
    known || { echo inactive; exit 3; }
    s=$(current_state)
    echo "$s"; [ "$s" = active ] ;;
  start|stop|restart|reload)
    if [ "$(id -u)" != "0" ]; then echo "Failed to ${cmd} ${unit}.service: Interactive authentication required." >&2; exit 1; fi
    known || { echo "Failed to ${cmd} ${unit}.service: Unit ${unit}.service not found." >&2; exit 5; }
    case "$cmd" in
      stop) echo inactive > "$state_file" ;;
      reload) echo active > "$state_file" ;;
      *) echo "activating $(date +%s)" > "$state_file" ;;
    esac
    echo "${cmd} ${unit}" >> /run/shim/calls.log ;;
  *) echo "systemctl shim: unsupported command ${cmd}" >&2; exit 1 ;;
esac
