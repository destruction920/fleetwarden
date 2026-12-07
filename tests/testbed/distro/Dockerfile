# A disposable database "server" on any Linux distribution, built the way that distribution ships the engine
# (see install.sh). Test use only.
#   docker build --build-arg BASE=debian:12 --build-arg ENGINE=postgresql --build-arg SOURCE=pgdg .
ARG BASE=debian:12
FROM ${BASE}
ARG ENGINE=postgresql
ARG SOURCE=distro
# the packages first (the slow part), so changing the scripts below does not install everything again
COPY install-systemctl.sh /usr/local/bin/systemctl
COPY install.sh /usr/local/sbin/tb-install.sh
RUN chmod +x /usr/local/bin/systemctl /usr/local/sbin/tb-install.sh && /usr/local/sbin/tb-install.sh "${ENGINE}" "${SOURCE}"
COPY systemctl.sh /usr/local/bin/systemctl
COPY journalctl.sh /usr/local/bin/journalctl
COPY entrypoint.sh /usr/local/bin/tb-entrypoint.sh
RUN chmod +x /usr/local/bin/systemctl /usr/local/bin/journalctl /usr/local/bin/tb-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/tb-entrypoint.sh"]
