#!/bin/sh
# Sourced by the official postgres image only for a new data volume.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv password CRM_DB_PASSWORD
CREATE ROLE crm_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'password';
GRANT CONNECT, CREATE ON DATABASE almaly TO crm_app;
GRANT USAGE, CREATE ON SCHEMA public TO crm_app;
SQL
