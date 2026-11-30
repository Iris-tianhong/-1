# Sourced by the official entrypoint after init SQL (must remain non-executable).
# Citus base image leaves the postgres password in PGPASSWORD; libpq prioritizes
# it over .pgpass even when the connecting role is gowalla_app.
unset PGPASSWORD
