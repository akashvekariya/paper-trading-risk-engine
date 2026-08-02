#!/bin/sh
# Creates a read-only role for Grafana. Runs once, when the data volume is first initialised.
# Tables are created later by Alembic (as POSTGRES_USER), so default privileges grant SELECT
# on every table that user creates from now on.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE grafana_reader LOGIN PASSWORD '${GRAFANA_DB_PASSWORD}';
GRANT CONNECT ON DATABASE "${POSTGRES_DB}" TO grafana_reader;
GRANT USAGE ON SCHEMA public TO grafana_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE "${POSTGRES_USER}" IN SCHEMA public
  GRANT SELECT ON TABLES TO grafana_reader;
SQL
