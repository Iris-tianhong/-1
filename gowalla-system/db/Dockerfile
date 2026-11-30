FROM citusdata/citus:14.2.0-pg17
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-17 postgresql-client-17 postgresql-17-postgis-3 && rm -rf /var/lib/apt/lists/*
COPY db/extensions.sql /docker-entrypoint-initdb.d/010-postgis.sql
COPY --chmod=0644 db/clear-password.sh /docker-entrypoint-initdb.d/999-clear-password.sh
COPY db/pgpass.sh /usr/local/bin/gowalla-entrypoint.sh
RUN chmod +x /usr/local/bin/gowalla-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/gowalla-entrypoint.sh"]
CMD ["postgres"]
