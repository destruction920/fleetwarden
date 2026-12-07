#!/bin/sh
# After install or upgrade (deb: "configure" [old version]; rpm: 1 = install, 2 = upgrade).
set -e

upgrade=no
case "$1" in
    configure) [ -n "$2" ] && upgrade=yes ;;
    [2-9]) upgrade=yes ;;
esac

nologin=/usr/sbin/nologin
[ -x "$nologin" ] || nologin=/sbin/nologin
getent group fleetwarden >/dev/null || groupadd --system fleetwarden
getent passwd fleetwarden >/dev/null || useradd --system --gid fleetwarden --home-dir /var/lib/fleetwarden --no-create-home \
    --shell "$nologin" --comment "FleetWarden" fleetwarden

# the data folder holds saved passwords and keys: the service account only
install -d -m 0700 -o fleetwarden -g fleetwarden /var/lib/fleetwarden
# the settings may hold the email password
chown root:fleetwarden /etc/fleetwarden/fleetwarden.conf
chmod 0640 /etc/fleetwarden/fleetwarden.conf

if [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
    if [ "$upgrade" = yes ]; then
        systemctl try-restart fleetwarden.service >/dev/null 2>&1 || true
    else
        systemctl enable --now fleetwarden.service >/dev/null 2>&1 || true
        port=$(sed -n 's/^FLEETWARDEN_PORT=//p' /etc/fleetwarden/fleetwarden.conf | tail -n 1)
        echo "FleetWarden is running: http://localhost:${port:-8080}"
    fi
fi
exit 0
