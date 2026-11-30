#!/usr/bin/env bash
set -e
printf '*:*:*:postgres:%s\n*:*:*:gowalla_app:%s\n' "$POSTGRES_PASSWORD" "$APP_DB_PASSWORD" > /var/lib/postgresql/.pgpass
chmod 600 /var/lib/postgresql/.pgpass
chown postgres:postgres /var/lib/postgresql/.pgpass
unset PGPASSWORD
exec /usr/local/bin/docker-entrypoint.sh "$@"
