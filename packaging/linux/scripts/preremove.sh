#!/bin/sh
# Before removal (deb: "remove"; rpm: 0 = removal). An upgrade keeps the service running until the new files are in.
set -e
case "$1" in
    remove|0)
        if [ -d /run/systemd/system ]; then
            systemctl disable --now fleetwarden.service >/dev/null 2>&1 || true
        fi
        ;;
esac
exit 0
