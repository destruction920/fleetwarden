#!/bin/sh
# After removal. The data in /var/lib/fleetwarden and the fleetwarden account are kept: installing again picks them up.
set -e
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
exit 0
