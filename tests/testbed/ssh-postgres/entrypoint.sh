#!/bin/bash
# start sshd (own host keys per container), then hand over to the stock PostgreSQL entrypoint
ssh-keygen -A >/dev/null 2>&1
/usr/sbin/sshd
exec docker-entrypoint.sh "$@"
