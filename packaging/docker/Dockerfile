# FleetWarden image. Built by packaging/linux/build_linux.py from the Linux archive, which brings its own Python.
#   docker run -d --name fleetwarden -p 8080:8080 -v fleetwarden-data:/var/lib/fleetwarden --restart unless-stopped fleetwarden:<version>
FROM debian:12-slim

ARG VERSION=dev
LABEL org.opencontainers.image.title="FleetWarden" \
      org.opencontainers.image.description="Web portal for PostgreSQL, MySQL and MariaDB servers" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="Apache-2.0"

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 fleetwarden \
 && useradd --system --uid 10001 --gid fleetwarden --home-dir /var/lib/fleetwarden --shell /usr/sbin/nologin fleetwarden \
 && install -d -m 0700 -o fleetwarden -g fleetwarden /var/lib/fleetwarden

ADD fleetwarden-linux.tar.gz /opt/
RUN ln -s /opt/fleetwarden/bin/fleetwarden /usr/local/bin/fleetwarden

# in a container the portal listens on every interface; publish the port only where it should be reachable
ENV FLEETWARDEN_HOME=/var/lib/fleetwarden \
    FLEETWARDEN_HOST=0.0.0.0 \
    FLEETWARDEN_PORT=8080 \
    FLEETWARDEN_SERVICE=1

USER fleetwarden
VOLUME /var/lib/fleetwarden
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["/opt/fleetwarden/runtime/bin/python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]
ENTRYPOINT ["/opt/fleetwarden/runtime/bin/python3", "-I", "-m", "fleetwarden"]
